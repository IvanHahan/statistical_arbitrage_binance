"""Universal simulation runner for strategy backtesting and paper trading.

This script provides a configurable simulation framework that supports:
1. Multiple strategy types (pairs trading, multivariate)
2. Paper trading (real-time prices, simulated execution)
3. Configurable via YAML

Usage:
    python scripts/run_simulation.py --config config/simulation.yaml
    python scripts/run_simulation.py --config config/simulation_pairs.yaml
    python scripts/run_simulation.py --config config/simulation_basket.yaml
    python scripts/run_simulation.py --config config/simulation.yaml --log-level DEBUG
"""

import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

# Suppress pycares DNS resolution warnings after event loop closes
os.environ["ARES_NO_ADDR"] = "1"

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.execution import BaseExecutionEngine, create_execution_engine
from src.infra.db import DatabasePool
from src.infra.exchange import BinanceClient, BinanceWebSocketClient
from src.infra.redis_client import RedisClient
from src.services.event_bus import EventType, RedisEventBusService
from src.services.market_collector_service import MarketCollectorService
from src.services.postgres_service import PostgresService
from src.services.redis_service import RedisService
from src.streams.listeners import parse_tick_data
from src.position_manager import BasePositionManager, create_position_manager
from src.services.position_watcher_service import PositionWatcherService
from src.services.position_monitor_service import PositionMonitorConfig, PositionMonitorService
from src.strategies import get_strategy_class
from src.strategies.base_strategy import BaseStrategy
from src.streams.consumer import RedisStreamConsumer
from src.streams.publisher import RedisPublisher
from src.utils.config import Settings
from src.utils.logging import configure_logging, logger


class SimulationRunner:
    """Universal simulation runner supporting multiple strategies."""

    def __init__(self, config: Settings):
        """Initialize the simulation runner.

        Args:
            config: Settings loaded from YAML configuration
        """
        self.config = config
        self.redis: Optional[RedisClient] = None
        self.db_pool: Optional[DatabasePool] = None
        self.binance_client: Optional[BinanceClient] = None
        self.market_collector: Optional[MarketCollectorService] = None
        self.position_manager: Optional[BasePositionManager] = None
        self.execution_engine: Optional[BaseExecutionEngine] = None
        self.position_monitor: Optional[PositionMonitorService] = None
        self.position_watcher: Optional[PositionWatcherService] = None
        self.event_bus_service: Optional[RedisEventBusService] = None
        self.publisher: Optional[RedisPublisher] = None
        self._market_tick_listeners: list = []
        self.strategies: List[BaseStrategy] = []
        self.start_time: datetime = datetime.now(timezone.utc)

    async def start(self):
        """Start all simulation components."""
        logger.info("=" * 60)
        logger.info("SIMULATION RUNNER STARTING")
        logger.info("=" * 60)

        active_strategies = list(self.config.strategies.keys())
        logger.info(f"Active strategies: {active_strategies}")

        # Initialize Redis
        self.redis = RedisClient(self.config.redis)
        await self.redis.connect()
        logger.info("Redis connected")

        # Initialize database pool if position manager uses persistent storage
        if self.config.position_manager.mode == "persistent":
            self.db_pool = DatabasePool(
                config=self.config.database,
                min_size=self.config.database.min_pool_size,
                max_size=self.config.database.max_pool_size,
                timeout=self.config.database.pool_timeout,
            )
            await self.db_pool.initialize()
            logger.info("Database pool initialized for persistent position manager")

        # Initialize Binance client if execution engine requires real exchange interaction
        if self.config.execution.execution_mode == "exchange":
            self.binance_client = BinanceClient(self.config.binance)
            logger.info("Binance REST client initialized for exchange execution")

        # Initialize position manager using factory function
        self.position_manager = create_position_manager(
            self.config.position_manager, self.db_pool
        )
        logger.info(
            f"Position manager initialized: {self.config.position_manager.mode}"
        )

        ticks_histories = dict()
        for symbol in self.config.market_collector.symbols:
            tick_history = await self.binance_client.fetch_ohlcv(
                symbol, timeframe="1m", limit=100
            )
            ticks_histories[symbol] = tick_history
            await asyncio.sleep(0.1)  # Avoid rate limits

        # Initialize market data collector
        self.exchange_ws_client = BinanceWebSocketClient(self.config.binance)
        if self.db_pool is None:
            self.db_pool = DatabasePool(
                config=self.config.database,
                min_size=self.config.database.min_pool_size,
                max_size=self.config.database.max_pool_size,
                timeout=self.config.database.pool_timeout,
            )
            await self.db_pool.initialize()

        redis_service = RedisService(self.redis)
        await redis_service.start()
        self.event_bus_service = RedisEventBusService(redis_service)
        await self.event_bus_service.start()
        self.publisher = RedisPublisher(self.redis)
        self.market_collector = MarketCollectorService(
            self.config.market_collector,
            event_bus_service=self.event_bus_service,
            exchange_ws_client=self.exchange_ws_client,
            exchange_client=self.binance_client or BinanceClient(self.config.binance),
            postgres_service=PostgresService(self.db_pool),
        )

        self.config.position_monitor.symbols = self.config.market_collector.symbols
        self.position_monitor = PositionMonitorService(
            config=self.config.position_monitor,
            position_manager=self.position_manager,
            event_bus_service=self.event_bus_service,
        )
        self.position_watcher = PositionWatcherService(
            position_manager=self.position_manager,
            position_monitor_service=self.position_monitor,
            event_bus_service=self.event_bus_service,
        )

        # Initialize strategies
        strategy_map = {}
        for strategy_name, strategy_config in self.config.strategies.items():
            strategy_class = get_strategy_class(strategy_name)

            if strategy_class is None:
                logger.warning(
                    f"No implementation for strategy '{strategy_name}', skipping"
                )
                continue

            strategy = strategy_class(
                config=strategy_config,
                consumer=RedisStreamConsumer(self.redis, process_latest_only=True),
                publisher=RedisPublisher(self.redis),
                position_manager=self.position_manager,
            )
            strategy.load_historical_data(ticks_histories)
            strategy_map[strategy_name] = strategy
            self.strategies.append(strategy)
            logger.info(f"Strategy initialized: {strategy_name}")

        symbols = getattr(self.config.market_collector, "symbols", None)
        if symbols:
            self.market_collector.symbols = list(symbols)

        self._register_market_tick_listeners()

        # Initialize execution engine using factory function
        self.execution_engine = create_execution_engine(
            config=self.config.execution,
            client=self.binance_client or BinanceClient(self.config.binance),
            position_manager=self.position_manager,
            consumer=RedisStreamConsumer(self.redis, process_latest_only=False),
            publisher=RedisPublisher(self.redis),
        )
        self.execution_engine.register_strategies(active_strategies)

        # Start components
        await self.market_collector.start_collection()
        logger.info("Market data collector started")

        for strategy in self.strategies:
            strategy.start_listening()
        logger.info(f"Started {len(self.strategies)} strategies")
        await self.position_watcher.start()
        logger.info("Position watcher started")

        self.execution_engine.start_listening()
        logger.info("Execution engine started")

        logger.info("=" * 60)
        logger.info("SIMULATION RUNNING - Press Ctrl+C to stop")
        logger.info("=" * 60)

    def _register_market_tick_listeners(self) -> None:
        """Wire legacy per-symbol market-data stream relay from MARKET_TICK."""
        if self.event_bus_service is None:
            return
        if self.publisher is None:
            return

        prefix = self.config.market_collector.stream_prefix
        publish_unified = self.config.market_collector.publish_unified_stream

        async def relay_to_legacy_streams(payload: dict) -> None:
            tick = parse_tick_data(payload)
            data = {"data": tick.model_dump_json()}
            await self.publisher.publish(f"{prefix}:{tick.symbol}", data)
            if publish_unified:
                await self.publisher.publish(f"{prefix}:all", data)

        self._market_tick_listeners.append(
            self.event_bus_service.add_listener(
                "Market Data Relay",
                EventType.MARKET_TICK,
                relay_to_legacy_streams,
            )
        )

    def _unregister_market_tick_listeners(self) -> None:
        if self.event_bus_service is None:
            self._market_tick_listeners.clear()
            return
        for listener in list(self._market_tick_listeners):
            self.event_bus_service.remove_listener(listener)
        self._market_tick_listeners.clear()

    async def stop(self):
        """Stop all components and generate final report."""
        logger.info("Stopping simulation runner...")

        # Stop components
        self._unregister_market_tick_listeners()

        if self.market_collector:
            await self.market_collector.stop_collection()

        for strategy in self.strategies:
            strategy.stop_listening()

        if self.position_watcher is not None:
            await self.position_watcher.stop()

        if self.position_monitor is not None and self.position_monitor.is_running:
            await self.position_monitor.stop()

        if self.execution_engine:
            self.execution_engine.stop_listening()

        # Print final report
        await self._print_final_report()

        # Close database pool if initialized
        if self.db_pool:
            await self.db_pool.close()
            logger.info("Database pool closed")

        if self.redis:
            await self.redis.disconnect()

        logger.info("Simulation runner stopped")

    async def _print_final_report(self):
        """Print final simulation report."""
        runtime = datetime.now(timezone.utc) - self.start_time
        runtime_str = str(runtime).split(".")[0]

        active_positions = await self.position_manager.get_all_active_positions()
        total_trades = (
            self.execution_engine.total_trades if self.execution_engine else 0
        )

        logger.info("=" * 60)
        logger.info("FINAL SIMULATION REPORT")
        logger.info("=" * 60)
        logger.info(f"Total runtime: {runtime_str}")
        logger.info(f"Trades completed: {total_trades}")
        logger.info(f"Active positions remaining: {len(active_positions)}")

        if active_positions:
            total_unrealized = sum(p.total_unrealized_pnl for p in active_positions)
            logger.info(f"Total unrealized P&L: ${total_unrealized:.2f}")

        logger.info("=" * 60)


def parse_args():
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Universal simulation runner for trading strategies",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scripts/run_simulation.py --config config/simulation.yaml
  python scripts/run_simulation.py --config config/simulation_pairs.yaml
  python scripts/run_simulation.py --config config/simulation_basket.yaml
  python scripts/run_simulation.py --config config/simulation.yaml --log-level DEBUG
        """,
    )

    parser.add_argument(
        "--config",
        "-c",
        type=str,
        default="config/simulation_trend.yaml",
        help="Path to YAML configuration file",
    )

    parser.add_argument(
        "--log-level",
        "-l",
        type=str,
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default=None,
        help="Override log level from config",
    )

    return parser.parse_args()


async def main():
    """Main entry point for simulation."""
    args = parse_args()

    # Load config from YAML
    config = Settings.from_yaml(args.config)

    # Override log level if specified
    if args.log_level:
        config.logging.verbosity = args.log_level

    # Configure logging
    configure_logging(**config.logging.model_dump())

    runner = SimulationRunner(config)

    try:
        await runner.start()
        await asyncio.Event().wait()

    except KeyboardInterrupt:
        logger.info("Received interrupt signal...")
    except asyncio.CancelledError:
        logger.info("Tasks cancelled...")
    finally:
        await runner.stop()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
