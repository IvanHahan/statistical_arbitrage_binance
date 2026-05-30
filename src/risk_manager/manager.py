"""Risk Manager implementation with stop-loss monitoring."""

import asyncio
import json
from datetime import datetime, timezone
from typing import Dict, List, Literal, Optional, Set

from pydantic import BaseModel

from src.domain import Position, PositionLeg, Signal, TickData, TradeLeg
from src.monitoring.metrics import risk_force_close_signals
from src.position_manager.base import BasePositionManager
from src.strategies.price_tracker import PriceTracker, PriceTrackerConfig
from src.streams.consumer import BaseConsumer
from src.streams.publisher import BasePublisher
from src.utils.logging import logger


class RiskManagerConfig(BaseModel):

    stop_loss_pct: float = 0.02
    trailing_stop_pct: float = 0.01
    trailing_stop_activation_pct: float = 0.005
    take_profit_pct: Optional[float] = None
    max_position_loss_usd: Optional[float] = None
    sync_interval_ms: int = 1000
    max_holding_period: Optional[int] = 86400
    enabled: bool = True
    stop_loss_mode: Literal["fixed", "trailing"] = "trailing"
    stream_prefix: str = "market_data"
    symbols: List[str] = ["BTCUSDT"]
    lookback_period: int = 100
    ema_period: int = 1
    price_tracker: PriceTrackerConfig = PriceTrackerConfig()


class RiskManager:

    def __init__(
        self,
        config: RiskManagerConfig,
        position_manager: BasePositionManager,
        consumer: BaseConsumer,
        publisher: BasePublisher,
    ):
        self.config = config
        self.position_manager = position_manager
        self.consumer = consumer
        self.publisher = publisher

        # Register market data callbacks — each callback parses its own data
        for symbol in config.symbols:
            self.consumer.register_callback(
                f"{config.stream_prefix}:{symbol}", self._on_tick_raw
            )

        # Price trackers for each symbol
        self.price_trackers: Dict[str, PriceTracker] = {
            symbol: PriceTracker(config.price_tracker)
            for symbol in config.symbols
        }

        self._current_prices: Dict[str, float] = {}
        self._subscribed_symbols: Set[str] = set()
        self._position_risk_state: Dict[str, Dict] = {}
        self._leg_risk_state: Dict[str, Dict] = {}
        self._last_tick_per_symbol: Dict[str, datetime] = {}
        self.is_listening = False
        self._sync_task: Optional[asyncio.Task] = None

        logger.info(
            f"RiskManager initialized: stop_loss={config.stop_loss_pct}%, "
            f"mode={config.stop_loss_mode}, enabled={config.enabled}"
        )

    def start_listening(self) -> None:
        """Start listening for market data and monitoring positions."""
        if not self.config.enabled:
            logger.info("RiskManager disabled in config, not starting")
            return
        if self.is_listening:
            logger.warning("RiskManager already listening")
            return

        self.is_listening = True
        self.consumer.start()
        logger.info("RiskManager started listening")

    def add_symbols(self, symbols: List[str]) -> None:
        """Add symbols to risk manager subscriptions."""
        new_symbols = [s for s in symbols if s not in self.config.symbols]
        if not new_symbols:
            return

        for symbol in new_symbols:
            self.consumer.register_callback(
                f"{self.config.stream_prefix}:{symbol}", self._on_tick_raw
            )
            if symbol not in self.price_trackers:
                self.price_trackers[symbol] = PriceTracker(self.config.price_tracker)
            self._subscribed_symbols.add(symbol)
            logger.info(f"RiskManager added symbol subscription: {symbol}")

        self.config.symbols = list(set(self.config.symbols) | set(new_symbols))

    def remove_symbols(self, symbols: List[str]) -> None:
        """Remove symbols from risk manager subscriptions."""
        obsolete = [s for s in symbols if s in self.config.symbols]
        if not obsolete:
            return

        for symbol in obsolete:
            stream_key = f"{self.config.stream_prefix}:{symbol}"
            if self.consumer:
                self.consumer.unregister_callback(stream_key, self._on_tick_raw)
            self._subscribed_symbols.discard(symbol)
            self.price_trackers.pop(symbol, None)
            self._current_prices.pop(symbol, None)
            legs_to_remove = [
                leg_id for leg_id, state in self._leg_risk_state.items()
                if state.get("symbol") == symbol
            ]
            for leg_id in legs_to_remove:
                self._leg_risk_state.pop(leg_id, None)
            logger.info(f"RiskManager removed symbol subscription: {symbol}")

        self.config.symbols = [s for s in self.config.symbols if s not in obsolete]

    def stop_listening(self) -> None:
        """Stop listening for market data."""
        logger.info("Stopping RiskManager")
        self.is_listening = False
        self.consumer.stop()
        logger.info("RiskManager stopped")

    # ------------------------------------------------------------------
    # SymbolRegistry handlers
    # ------------------------------------------------------------------

    async def on_symbols_added(self, event: dict) -> None:
        """Handle symbols entering the canonical set."""
        self.add_symbols(list(event.get("symbols", set())))

    async def on_symbols_removed(self, event: dict) -> None:
        """Handle symbols leaving the canonical set."""
        self.remove_symbols(list(event.get("symbols", set())))

    # ------------------------------------------------------------------
    # Market data handlers
    # ------------------------------------------------------------------

    async def _on_tick_raw(self, data: dict) -> None:
        """Parse raw stream data into TickData and delegate to on_tick."""
        tick = TickData(**json.loads(data["data"]))
        await self.on_tick(tick)

    async def on_tick(self, tick: TickData) -> None:
        """Handle incoming tick data."""
        if not self.config.enabled or not self.is_listening:
            return

        self._last_tick_per_symbol[tick.symbol] = datetime.now(timezone.utc)
        self._current_prices[tick.symbol] = tick.price

        await self.position_manager.update_active_positions_by_symbol(
            symbol=tick.symbol,
            current_price=tick.price,
        )

        tracker = self.price_trackers.get(tick.symbol)
        if not tracker:
            logger.warning(f"No price tracker for {tick.symbol}, skipping")
            return

        candle = tracker.add_tick(tick)
        if candle:
            await self._check_positions_for_symbol(tick.symbol, tick.price)

    def _initialize_position_risk_state(self, position: Position) -> None:
        if position.id not in self._position_risk_state:
            self._position_risk_state[position.id] = {
                "best_combined_pnl_pct": 0.0,
                "is_closing": False,
                "initial_unrealized_pnl": 0.0,
            }
            logger.info(
                f"Initialized position-level risk tracking for {position.id}: "
                f"strategy={position.strategy_type}, legs={len(position.legs)}"
            )

    def _initialize_leg_risk_state(self, leg: PositionLeg) -> None:
        if leg.id not in self._leg_risk_state:
            self._leg_risk_state[leg.id] = {
                "best_price": leg.entry_price,
                "is_closing": False,
            }
            logger.debug(
                f"Initialized leg-level tracking for {leg.symbol}: "
                f"entry={leg.entry_price:.4f}, side={leg.side}"
            )

    async def _check_positions_for_symbol(
        self, symbol: str, current_price: float
    ) -> None:
        active_positions = await self.position_manager.get_active_positions(
            symbol=symbol
        )

        for position in active_positions:
            self._initialize_position_risk_state(position)
            if self._position_risk_state[position.id].get("is_closing"):
                continue

            has_symbol = any(leg.symbol == symbol for leg in position.legs)
            if not has_symbol:
                continue

            for leg in position.legs:
                self._initialize_leg_risk_state(leg)

            combined_pnl_pct = position.unrealized_pnl_pct
            combined_pnl_usd = position.total_unrealized_pnl
            risk_state = self._position_risk_state[position.id]

            if combined_pnl_pct > risk_state["best_combined_pnl_pct"]:
                risk_state["best_combined_pnl_pct"] = combined_pnl_pct
                logger.debug(
                    f"Position {position.id} best PnL updated: {combined_pnl_pct:.2f}%"
                )

            if (
                self.config.stop_loss_mode == "trailing"
                and self._is_trailing_stop_hit(position, combined_pnl_pct)
                and combined_pnl_usd > 2
            ):
                await self._trigger_close(position, reason="TRAILING_STOP_HIT")
                continue

            holding_period = (
                datetime.now(timezone.utc) - position.entry_time
            ).total_seconds()
            if holding_period > self.config.max_holding_period:
                await self._trigger_close(position, reason="HOLDING_PERIOD_EXCEEDED")
                continue

            stop_loss_hit = self._is_combined_stop_loss_hit(
                combined_pnl_pct=combined_pnl_pct,
                combined_pnl_usd=combined_pnl_usd,
                stop_loss_pct=self.config.stop_loss_pct,
                max_position_loss_usd=self.config.max_position_loss_usd,
            )
            if stop_loss_hit:
                await self._trigger_close(position, reason="STOP_LOSS_HIT")
                continue

            if self.config.take_profit_pct:
                take_profit_hit = self._is_combined_take_profit_hit(
                    combined_pnl_pct=combined_pnl_pct,
                    take_profit_pct=self.config.take_profit_pct,
                )
                if take_profit_hit:
                    await self._trigger_close(position, reason="TAKE_PROFIT_HIT")

    def _is_trailing_stop_hit(
        self,
        position: Position,
        current_combined_pnl_pct: float,
    ) -> bool:
        risk_state = self._position_risk_state[position.id]
        best_combined_pnl = risk_state["best_combined_pnl_pct"]

        if best_combined_pnl < self.config.trailing_stop_activation_pct:
            return False

        drawdown_pct = best_combined_pnl - current_combined_pnl_pct
        if drawdown_pct > 0:
            effective_stop_loss_pct = (
                self.config.trailing_stop_pct or self.config.stop_loss_pct
            )
            if drawdown_pct >= effective_stop_loss_pct:
                logger.info(
                    f"Position {position.id} trailing stop hit: "
                    f"best_pnl={best_combined_pnl:.4f}%, current={current_combined_pnl_pct:.4f}%, "
                    f"drawdown={drawdown_pct:.4f}% >= threshold={effective_stop_loss_pct:.4f}%"
                )
                return True
        return False

    def _calculate_combined_pnl(self, position: Position) -> tuple[float, float]:
        total_entry_value = sum(
            leg.entry_price * leg.quantity for leg in position.legs
        )
        pnl_usd = position.total_unrealized_pnl
        pnl_pct = pnl_usd / total_entry_value if total_entry_value > 0 else 0.0
        return pnl_pct, pnl_usd

    def _is_combined_stop_loss_hit(
        self,
        combined_pnl_pct: float,
        combined_pnl_usd: float,
        stop_loss_pct: float,
        max_position_loss_usd: Optional[float] = None,
    ) -> bool:
        if combined_pnl_pct <= -stop_loss_pct:
            return True
        if max_position_loss_usd and combined_pnl_usd <= -max_position_loss_usd:
            return True
        return False

    def _is_combined_take_profit_hit(
        self,
        combined_pnl_pct: float,
        take_profit_pct: float,
    ) -> bool:
        return combined_pnl_pct >= take_profit_pct

    async def _trigger_close(
        self,
        position: Position,
        reason: str,
    ) -> None:
        logger.info(
            f"FORCE CLOSE TRIGGERED for position {position.id}: reason={reason}, "
            f"legs={len(position.legs)}"
        )
        legs = []
        for leg in position.legs:
            current_price = self._current_prices.get(leg.symbol, leg.entry_price)
            close_side = "SELL" if leg.side == "LONG" else "BUY"
            close_leg = TradeLeg(
                id=leg.id,
                symbol=leg.symbol,
                side=close_side,
                quantity=leg.quantity,
                price=current_price,
            )
            legs.append(close_leg)

        signal = Signal(
            id=position.id,
            strategy=position.strategy_type,
            signal_type="FORCE_CLOSE",
            legs=legs,
            confidence=1.0,
            metadata={
                "reason": reason,
                "triggered_by": "risk_manager",
            },
        )
        await self._publish_signal(signal)

    def get_metrics(self) -> dict:
        last_tick_per_symbol = {
            sym: self._last_tick_per_symbol[sym].isoformat()
            if sym in self._last_tick_per_symbol
            else None
            for sym in self.config.symbols
        }
        return {
            "is_listening": self.is_listening,
            "enabled": self.config.enabled,
            "symbols": self.config.symbols,
            "total_symbols": len(self.config.symbols),
            "stop_loss_mode": self.config.stop_loss_mode,
            "stop_loss_pct": self.config.stop_loss_pct,
            "trailing_stop_pct": self.config.trailing_stop_pct,
            "last_tick_per_symbol": last_tick_per_symbol,
            "price_tracker_buffer_sizes": {
                sym: tracker.get_buffer_size()
                for sym, tracker in self.price_trackers.items()
            },
        }

    async def _publish_signal(self, signal: Signal) -> None:
        stream_name = f"signals:{signal.strategy}"
        entry_id = await self.publisher.publish(stream_name, {"data": signal.model_dump_json()})
        if entry_id:
            try:
                risk_force_close_signals.labels(
                    reason=signal.metadata.get("reason", "unknown")
                ).inc()
            except Exception:
                pass
        else:
            logger.error(
                f"Failed to publish FORCE_CLOSE signal {signal.id} to {stream_name}"
            )
