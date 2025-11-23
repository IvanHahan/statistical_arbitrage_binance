"""FastAPI application entry point with health check endpoint."""

import asyncio
import json
import os
from typing import List

# Suppress pycares DNS resolution warnings after event loop closes
os.environ["ARES_NO_ADDR"] = "1"

from collections import deque

from src.domain import Signal
from src.infra.exchange import BinanceWebSocketClient
from src.infra.redis_client import RedisClient
from src.market_collector import MarketDataCollector
from src.monitoring import metrics
from src.position_manager import PositionManager
from src.strategies import get_strategy_class
from src.strategies.base_strategy import BaseStrategy
from src.streams.consumer import RedisStreamConsumer
from src.streams.publisher import RedisPublisher
from src.utils.config import Settings
from src.utils.logging import configure_logging, logger

__all__ = ["metrics"]

settings = Settings.from_yaml("config/config.yaml")
# settings.logging.verbosity = "DEBUG"  # Override for tests
configure_logging(**settings.logging.model_dump())


class ExecutionEngineStub:
    """Stub execution engine for testing without actual API calls."""

    def __init__(
        self, consumer: RedisStreamConsumer, position_manager: PositionManager
    ):
        self.position_manager = position_manager
        self.consumer = consumer
        self.consumer.parser = lambda data: Signal(**json.loads(data["data"]))
        self.consumer.register_callback(f"signals:pairs_strategy", self._on_signal)
        self.executed_positions = deque(maxlen=10)

    def start_listening(self):
        """Start listening to signals from Redis stream."""
        self.consumer.start()
        self.is_listening = True
        self.consumer.start()

    def stop_listening(self):
        """Stop listening to signals."""
        self.consumer.stop()
        self.is_listening = False

    async def _on_signal(self, signal: Signal) -> None:
        """Handle incoming signal by creating or closing positions in cache.

        Args:
            signal: Trading signal to process
        """
        try:
            if signal.signal_type == "OPEN":
                # Create a mock execution result for OPEN signals
                from src.domain import ExecutionResult, Order

                orders = []
                for leg in signal.legs:
                    # Mock filled order at signal price
                    order = Order(
                        symbol=leg.symbol,
                        side=leg.side,
                        order_type="market",
                        filled_qty=1000 / leg.price,
                        avg_price=leg.price,
                        qty=leg.quantity,
                        status="FILLED",
                    )
                    orders.append(order)

                execution_result = ExecutionResult(
                    signal_id=signal.id,
                    success=True,
                    orders=orders,
                    total_latency_ms=0,
                )

                position = await self.position_manager.create_position(
                    signal=signal,
                    execution_result=execution_result,
                )
                logger.info(
                    f"Created position from signal {signal.id} with entry prices {[leg.entry_price for leg in position.legs]}"
                )

            elif signal.signal_type == "CLOSE":
                # Find and close the position matching this signal
                active_positions = await self.position_manager.get_active_positions(
                    signal.strategy
                )

                for position in active_positions:
                    # Match by strategy and close first open position
                    exit_prices = {leg.id: leg.price for leg in signal.legs}
                    position = await self.position_manager.close_position(
                        position_id=position.id,
                        exit_prices=exit_prices,
                        expected_exit_prices=exit_prices,
                        status="CLOSED",
                    )
                    self.executed_positions.append(position)
                    logger.info(
                        f"Closed position {position.id}. Reason: {signal.metadata.get('reason', 'N/A')} Realized PnL: ${position.total_realized_pnl:.2f}, Exit prices: {[leg.exit_price for leg in position.legs]}"
                    )
                    break

            elif signal.signal_type == "REBALANCE":
                # Update P&L for all positions with current prices
                current_prices = {leg.symbol: leg.price for leg in signal.legs}
                active_positions = (
                    await self.position_manager.get_all_active_positions()
                )

                for position in active_positions:
                    await self.position_manager.update_position_pnl(
                        position_id=position.id,
                        current_prices=current_prices,
                    )
                logger.info(f"Updated P&L for {len(active_positions)} positions")

        except Exception as e:
            logger.error(f"Error processing signal {signal.id}: {e}")


class Runner:

    def __init__(self, config: Settings):
        self.config = config
        self.redis = RedisClient(config.redis)
        self.exchange_ws_client = BinanceWebSocketClient(config.binance)
        assets = config.market_collector.symbols
        # Partition assets into groups of at most 4
        asset_groups = [assets[i : i + 4] for i in range(0, len(assets), 4)]

        # Create a collector for each group
        self.market_collectors = [
            MarketDataCollector(
                config.market_collector,
                self.exchange_ws_client,
                RedisPublisher(self.redis),
                symbols=group,
            )
            for group in asset_groups
        ]
        self.position_manager = PositionManager()
        self.strategies: List[BaseStrategy] = [
            get_strategy_class(strategy_name)(
                config=strategy_config,
                consumer=RedisStreamConsumer(self.redis, process_latest_only=True),
                publisher=RedisPublisher(self.redis),
                position_manager=self.position_manager,
            )
            for strategy_name, strategy_config in config.strategies.items()
        ]
        self.engine = ExecutionEngineStub(
            consumer=RedisStreamConsumer(self.redis, process_latest_only=False),
            position_manager=self.position_manager,
        )

    async def start(self):
        await self.redis.connect()
        for market_collector in self.market_collectors:
            market_collector.start()
        for strategy in self.strategies:
            strategy.start_listening()
        self.engine.start_listening()

    async def stop(self):
        """Stop all running tasks and cleanup resources."""
        for market_collector in self.market_collectors:
            market_collector.stop()
        for strategy in self.strategies:
            strategy.stop_listening()
        self.engine.stop_listening()
        await self.redis.disconnect()


async def main():
    config = Settings.from_yaml("config/config.yaml")
    runner = Runner(config)
    try:
        await runner.start()
        # Wait indefinitely (in practice, would be interrupted by signal)
        await asyncio.Event().wait()
    except KeyboardInterrupt:
        logger.info("Received interrupt signal, shutting down...")
    except asyncio.CancelledError:
        logger.info("Tasks cancelled, shutting down...")
    finally:
        await runner.stop()
        logger.info("Shutdown complete")


if __name__ == "__main__":
    import asyncio
    import signal

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Program interrupted by user")

    asyncio.run(main())
