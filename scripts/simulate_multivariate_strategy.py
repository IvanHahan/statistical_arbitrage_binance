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
import os

# Suppress pycares DNS resolution warnings after event loop closes
os.environ["ARES_NO_ADDR"] = "1"

from src.execution import create_execution_engine
from src.infra.exchange import BinanceWebSocketClientUnoff
from src.infra.redis_client import RedisClient
from src.market_collector import MarketDataCollector
from src.monitoring import metrics
from src.position_manager import InMemoryPositionManager
from src.strategies.multivariant_strategy import MultivariantStrategy
from src.streams.consumer import RedisStreamConsumer
from src.streams.publisher import RedisPublisher
from src.utils.config import Settings
from src.utils.logging import configure_logging, logger

__all__ = ["metrics"]

settings = Settings.from_yaml("config/config.yaml")
configure_logging(**settings.logging.model_dump())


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
        self.position_manager = InMemoryPositionManager()

        # Create strategy
        self.strategy = MultivariantStrategy(
            config=config.strategies["multivariant_strategy"],
            position_manager=self.position_manager,
            consumer=RedisStreamConsumer(self.redis, process_latest_only=True),
            publisher=RedisPublisher(self.redis),
        )

        # Create execution engine
        self.engine = create_execution_engine(
            config=self.config.execution,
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


async def main():
    """Main entry point for backtesting."""
    config = Settings.from_yaml("config/config.yaml")
    runner = MultivariantBacktestRunner(config)

    try:
        await runner.start()

        # Run periodically to update and print stats
        # stats_task = asyncio.create_task(runner.run_periodically())

        await asyncio.Event().wait()

    except KeyboardInterrupt:
        logger.info("Received interrupt signal, generating final report...")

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
