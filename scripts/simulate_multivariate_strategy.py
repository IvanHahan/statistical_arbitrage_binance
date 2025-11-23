"""Backtest multivariate strategy without actual trades, using real market prices.

This simulator:
1. Loads pre-computed PCA statistics
2. Streams real market prices from Redis (or historical data)
3. Evaluates entry/exit signals based on PCA projections
4. Tracks simulated P&L based on actual price changes
5. Reports results without executing any trades

Key differences from simulate_pair_strategy.py:
- Uses MultivariantStrategy instead of PairsStrategy
- Handles 3-10 asset baskets instead of 2-asset pairs
- Calculates P&L using eigenvector-based hedge ratios
- No trade execution; purely analytical
"""

import asyncio
import json
import os
from collections import deque
from datetime import datetime, timezone
from typing import Dict, List, Optional

# Suppress pycares DNS resolution warnings after event loop closes
os.environ["ARES_NO_ADDR"] = "1"

from src.domain import Position, PositionLeg, Signal
from src.infra.exchange import BinanceWebSocketClientUnoff
from src.infra.redis_client import RedisClient
from src.market_collector import MarketDataCollector
from src.monitoring import metrics
from src.position_manager import PositionManager
from src.strategies.multivariant_strategy import MultivariantStrategy
from src.streams.consumer import RedisStreamConsumer
from src.streams.publisher import RedisPublisher
from src.utils.config import Settings
from src.utils.logging import configure_logging, logger

__all__ = ["metrics"]

settings = Settings.from_yaml("config/config.yaml")
configure_logging(**settings.logging.model_dump())


class SimulatedTradeRecord:
    """Record of a simulated trade for backtesting analysis."""

    def __init__(self, position: Position):
        self.position = position
        self.entry_time = position.entry_time
        self.close_time: Optional[datetime] = None
        self.exit_reason: Optional[str] = None
        self.total_realized_pnl: float = 0.0
        self.total_unrealized_pnl: float = 0.0
        self.entry_prices: Dict[str, float] = {}
        self.exit_prices: Dict[str, float] = {}
        self.leg_ratios: Dict[str, float] = {}

        # Extract entry prices and ratios from position
        for leg in position.legs:
            self.entry_prices[leg.symbol] = leg.entry_price
            self.leg_ratios[leg.symbol] = 1.0  # Will be set from signal metadata

    def calculate_pnl(self, current_prices: Dict[str, float]) -> float:
        """Calculate current unrealized P&L based on price changes.

        Uses leg_ratios (from eigenvector weights) to scale P&L contributions.
        """
        total_pnl = 0.0

        for symbol, entry_price in self.entry_prices.items():
            if symbol not in current_prices:
                continue

            current_price = current_prices[symbol]
            ratio = self.leg_ratios[symbol]

            # Find the leg to get side (LONG or SHORT)
            leg_side = None
            for leg in self.position.legs:
                if leg.symbol == symbol:
                    leg_side = leg.side
                    break

            if leg_side is None:
                continue

            # Calculate price change
            price_change = current_price - entry_price

            # P&L calculation:
            # LONG position: profit if price goes up
            # SHORT position: profit if price goes down
            if leg_side == "LONG":
                leg_pnl = price_change * ratio
            else:  # SHORT
                leg_pnl = -price_change * ratio

            total_pnl += leg_pnl

        self.total_unrealized_pnl = total_pnl
        return total_pnl

    def close(
        self,
        exit_prices: Dict[str, float],
        exit_reason: str,
    ) -> float:
        """Close position and realize P&L."""
        self.close_time = datetime.now(timezone.utc)
        self.exit_reason = exit_reason
        self.exit_prices = exit_prices

        # Calculate realized P&L
        total_realized = 0.0

        for symbol, entry_price in self.entry_prices.items():
            if symbol not in exit_prices:
                continue

            exit_price = exit_prices[symbol]
            ratio = self.leg_ratios[symbol]

            # Find leg side
            leg_side = None
            for leg in self.position.legs:
                if leg.symbol == symbol:
                    leg_side = leg.side
                    break

            if leg_side is None:
                continue

            price_change = exit_price - entry_price

            if leg_side == "LONG":
                leg_pnl = price_change * ratio
            else:  # SHORT
                leg_pnl = -price_change * ratio

            total_realized += leg_pnl

        self.total_realized_pnl = total_realized
        return total_realized


class BacktestExecutionEngine:
    """Backtesting engine that simulates trades without actual execution."""

    def __init__(
        self,
        consumer: RedisStreamConsumer,
        position_manager: PositionManager,
    ):
        self.position_manager = position_manager
        self.consumer = consumer
        self.consumer.parser = lambda data: Signal(**json.loads(data["data"]))
        self.consumer.register_callback(
            f"signals:multivariant_strategy", self._on_signal
        )

        # Track simulated trades
        self.trade_records: Dict[str, SimulatedTradeRecord] = {}
        self.closed_trades: deque = deque(maxlen=100)

        # Track current prices for P&L updates
        self.current_prices: Dict[str, float] = {}
        self.is_listening = False

    def start_listening(self):
        """Start listening to signals from Redis stream."""
        self.consumer.start()
        self.is_listening = True
        logger.info("BacktestExecutionEngine started listening to signals")

    def stop_listening(self):
        """Stop listening to signals."""
        self.consumer.stop()
        self.is_listening = False
        logger.info("BacktestExecutionEngine stopped listening")

    def update_prices(self, prices: Dict[str, float]) -> None:
        """Update current market prices for P&L calculation."""
        self.current_prices.update(prices)

        # Update unrealized P&L for all open trades
        for position_id, record in self.trade_records.items():
            pnl = record.calculate_pnl(self.current_prices)
            if pnl != 0:
                logger.debug(f"Position {position_id}: unrealized PnL = ${pnl:.2f}")

    async def _on_signal(self, signal: Signal) -> None:
        """Handle incoming signal by creating or closing simulated positions."""
        try:
            if signal.signal_type == "OPEN":
                await self._handle_open_signal(signal)

            elif signal.signal_type == "CLOSE":
                await self._handle_close_signal(signal)

            elif signal.signal_type == "REBALANCE":
                await self._handle_rebalance_signal(signal)

        except Exception as e:
            logger.error(f"Error processing signal {signal.id}: {e}", exc_info=True)

    async def _handle_open_signal(self, signal: Signal) -> None:
        """Open a simulated position."""
        # Extract metadata for context
        metadata = signal.metadata
        dominant_component = metadata.get("dominant_component", -1)
        z_scores = metadata.get("z_scores", [])
        eigenvector_weights = metadata.get("eigenvector_weights", [])
        n_legs = metadata.get("n_legs", len(signal.legs))

        # Create position legs
        legs: List[PositionLeg] = []
        for i, trade_leg in enumerate(signal.legs):
            leg = PositionLeg(
                symbol=trade_leg.symbol,
                side="LONG" if trade_leg.side == "BUY" else "SHORT",
                entry_price=float(trade_leg.price),
                expected_entry_price=float(trade_leg.price),
                quantity=1.0,  # Normalized to 1 for ratio tracking
            )
            legs.append(leg)

        # Create position
        position = Position(
            strategy_type="multivariant_strategy",
            legs=legs,
            status="OPEN",
            metadata={
                "dominant_component": dominant_component,
                "z_scores": z_scores,
                "eigenvector_weights": eigenvector_weights,
                "confidence": signal.confidence,
                "n_legs": n_legs,
            },
        )

        # Create trade record
        record = SimulatedTradeRecord(position)

        # Set leg ratios from eigenvector weights
        for i, leg in enumerate(legs):
            if i < len(eigenvector_weights):
                record.leg_ratios[leg.symbol] = abs(eigenvector_weights[i])

        self.trade_records[position.id] = record

        logger.info(
            f"[BACKTEST] Opened simulated position {position.id}: "
            f"{n_legs} legs, dominant_pc={dominant_component}, "
            f"z_scores={[f'{z:.4f}' for z in z_scores[:3]]}..., "
            f"confidence={signal.confidence:.2f}"
        )

    async def _handle_close_signal(self, signal: Signal) -> None:
        """Close a simulated position."""
        position_id = signal.metadata.get("position_id")
        close_reason = signal.metadata.get("close_reason", "UNKNOWN")

        if position_id not in self.trade_records:
            logger.warning(f"Close signal for unknown position {position_id}")
            return

        record = self.trade_records[position_id]

        # Use current prices as exit prices
        exit_prices = {
            leg.symbol: self.current_prices.get(leg.symbol, leg.entry_price)
            for leg in record.position.legs
        }

        # Close position
        realized_pnl = record.close(exit_prices, close_reason)

        # Move to closed trades
        del self.trade_records[position_id]
        self.closed_trades.append(record)

        # Calculate metrics
        holding_time_seconds = (record.close_time - record.entry_time).total_seconds()
        holding_time_minutes = holding_time_seconds / 60.0

        logger.info(
            f"[BACKTEST] Closed position {position_id}: "
            f"reason={close_reason}, "
            f"holding_time={holding_time_minutes:.1f}min, "
            f"realized_pnl=${realized_pnl:.2f}"
        )

    async def _handle_rebalance_signal(self, signal: Signal) -> None:
        """Update prices from rebalance signal."""
        current_prices = {leg.symbol: leg.price for leg in signal.legs}
        self.update_prices(current_prices)

    def get_backtest_report(self) -> Dict:
        """Generate backtest report with statistics."""
        all_trades = list(self.closed_trades) + list(self.trade_records.values())

        if not all_trades:
            return {
                "total_trades": 0,
                "closed_trades": 0,
                "open_trades": 0,
                "total_realized_pnl": 0.0,
                "total_unrealized_pnl": 0.0,
                "winning_trades": 0,
                "losing_trades": 0,
                "win_rate": 0.0,
            }

        closed_trades = list(self.closed_trades)
        realized_pnls = [t.total_realized_pnl for t in closed_trades]
        unrealized_pnls = [t.total_unrealized_pnl for t in self.trade_records.values()]

        winning_trades = sum(1 for pnl in realized_pnls if pnl > 0)
        losing_trades = sum(1 for pnl in realized_pnls if pnl < 0)
        win_rate = winning_trades / len(realized_pnls) if realized_pnls else 0.0

        return {
            "total_trades": len(all_trades),
            "closed_trades": len(closed_trades),
            "open_trades": len(self.trade_records),
            "total_realized_pnl": sum(realized_pnls),
            "total_unrealized_pnl": sum(unrealized_pnls),
            "winning_trades": winning_trades,
            "losing_trades": losing_trades,
            "win_rate": win_rate,
            "avg_realized_pnl": (
                sum(realized_pnls) / len(realized_pnls) if realized_pnls else 0.0
            ),
        }


class MultivariantBacktestRunner:
    """Runner for multivariate strategy backtesting."""

    def __init__(self, config: Settings):
        self.config = config
        self.redis = RedisClient(config.redis)
        self.exchange_ws_client = BinanceWebSocketClientUnoff(config.binance)
        self.market_collector = MarketDataCollector(
            config.market_collector,
            self.exchange_ws_client,
            RedisPublisher(self.redis),
        )
        self.position_manager = PositionManager()

        # Create strategy
        self.strategy = MultivariantStrategy(
            config=config.strategies["multivariant_strategy"],
            position_manager=self.position_manager,
            consumer=RedisStreamConsumer(self.redis, process_latest_only=True),
            publisher=RedisPublisher(self.redis),
        )

        # Create execution engine
        self.engine = BacktestExecutionEngine(
            consumer=RedisStreamConsumer(self.redis, process_latest_only=False),
            position_manager=self.position_manager,
        )

        self.stats_update_interval = 10.0  # Print stats every 10 seconds

    async def start(self):
        """Start the backtest runner."""
        await self.redis.connect()

        # Load PCA statistics
        logger.info("Loading PCA statistics...")
        await self.strategy.load_pca_statistics()

        logger.info("Starting market data collection...")
        self.market_collector.start()

        logger.info("Starting multivariate strategy...")
        self.strategy.start_listening()

        logger.info("Starting backtest execution engine...")
        self.engine.start_listening()

    async def stop(self):
        """Stop all components and cleanup."""
        logger.info("Stopping backtest runner...")
        self.market_collector.stop()
        self.strategy.stop_listening()
        self.engine.stop_listening()
        await self.redis.disconnect()
        logger.info("Cleanup complete")

    async def run_periodically(self):
        """Periodically update prices and print backtest statistics."""
        while self.engine.is_listening:
            try:
                # Get current prices from all price trackers in strategy
                if self.strategy.assets:
                    current_prices = {}
                    for asset in self.strategy.assets:
                        if asset in self.strategy.price_trackers:
                            price = self.strategy.price_trackers[
                                asset
                            ].get_current_price()
                            if price and price > 0:
                                current_prices[asset] = price

                    if current_prices:
                        self.engine.update_prices(current_prices)

                # Print backtest report
                report = self.engine.get_backtest_report()
                logger.info(
                    f"[BACKTEST REPORT] "
                    f"Closed: {report['closed_trades']}, "
                    f"Open: {report['open_trades']}, "
                    f"Realized PnL: ${report['total_realized_pnl']:.2f}, "
                    f"Unrealized PnL: ${report['total_unrealized_pnl']:.2f}, "
                    f"Win Rate: {report['win_rate']*100:.1f}%"
                )

                await asyncio.sleep(self.stats_update_interval)
            except Exception as e:
                logger.error(f"Error in periodic update: {e}")
                await asyncio.sleep(self.stats_update_interval)


async def main():
    """Main entry point for backtesting."""
    config = Settings.from_yaml("config/config.yaml")
    runner = MultivariantBacktestRunner(config)

    try:
        await runner.start()

        # Run periodically to update and print stats
        stats_task = asyncio.create_task(runner.run_periodically())

        # Wait indefinitely (interrupted by signal)
        await asyncio.Event().wait()

    except KeyboardInterrupt:
        logger.info("Received interrupt signal, generating final report...")

        # Print final backtest report
        final_report = runner.engine.get_backtest_report()
        logger.info("=" * 80)
        logger.info("FINAL BACKTEST REPORT")
        logger.info("=" * 80)
        logger.info(f"Total Trades: {final_report['total_trades']}")
        logger.info(f"Closed Trades: {final_report['closed_trades']}")
        logger.info(f"Open Trades: {final_report['open_trades']}")
        logger.info(f"Winning Trades: {final_report['winning_trades']}")
        logger.info(f"Losing Trades: {final_report['losing_trades']}")
        logger.info(f"Win Rate: {final_report['win_rate']*100:.2f}%")
        logger.info(f"Total Realized PnL: ${final_report['total_realized_pnl']:.2f}")
        logger.info(
            f"Total Unrealized PnL: ${final_report['total_unrealized_pnl']:.2f}"
        )
        logger.info(
            f"Average Realized PnL per Trade: ${final_report['avg_realized_pnl']:.2f}"
        )
        logger.info("=" * 80)

    except asyncio.CancelledError:
        logger.info("Tasks cancelled, shutting down...")
    finally:
        await runner.stop()
        logger.info("Backtest session complete")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Program interrupted by user")
