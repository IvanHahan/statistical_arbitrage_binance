"""FastAPI application entry point with health check endpoint."""

import asyncio
from typing import Dict, Optional

from src.execution import create_execution_engine
from src.infra.db import init_db
from src.infra.exchange import BinanceClient, BinanceWebSocketClientUnoff
from src.infra.redis_client import init_redis
from src.market_collector import MarketDataCollector
from src.position_manager import init_position_manager
from src.risk_manager import RiskManager
from src.strategies import get_strategy_class
from src.strategies.base_strategy import BaseStrategy
from src.strategies.multivariant_strategy import MultivariantStrategy
from src.streams.consumer import RedisStreamConsumer
from src.streams.publisher import RedisPublisher
from src.trade_manager import init_trade_manager
from src.utils.config import Settings
from src.utils.logging import logger


class Runner:

    def __init__(self, config: Settings):
        self.config = config

        self.db = init_db(config.database)
        self.redis = init_redis(config.redis)
        self.exchange_client = BinanceClient(config.binance_rest)
        self.exchange_ws_client = BinanceWebSocketClientUnoff(config.binance)
        position_manager = init_position_manager(
            config.position_manager, db_pool=self.db
        )
        self.market_collector = MarketDataCollector(
            config.market_collector, self.exchange_ws_client, RedisPublisher(self.redis)
        )
        self.strategies: Dict[str, BaseStrategy] = {
            strategy_name: get_strategy_class(strategy_name)(
                config=strategy_config,
                consumer=RedisStreamConsumer(self.redis),
                publisher=RedisPublisher(self.redis),
                position_manager=position_manager,
            )
            for strategy_name, strategy_config in config.strategies.items()
        }
        engine = create_execution_engine(
            config=config.execution,
            client=self.exchange_client,
        )
        self.trade_manager = init_trade_manager(
            config=config.trade_manager,
            consumer=RedisStreamConsumer(self.redis),
            publisher=RedisPublisher(self.redis),
            position_manager=position_manager,
            execution_engine=engine,
        )
        self.trade_manager.register_strategies(
            [strategy_name for strategy_name in self.strategies.keys()]
        )

        # Risk Manager: monitors positions and emits FORCE_CLOSE on stop-loss
        self.config.risk_manager.symbols = self.config.market_collector.symbols
        self.risk_manager = RiskManager(
            config=config.risk_manager,
            position_manager=position_manager,
            consumer=RedisStreamConsumer(self.redis),
            publisher=RedisPublisher(self.redis),
        )

    async def initialize(self):
        await self.db.initialize()
        await self.redis.connect()

    async def start(self):

        ticks_histories = dict()
        for symbol in self.config.market_collector.symbols:
            tick_history = await self.exchange_client.fetch_ohlcv(
                symbol, timeframe="1m", limit=50
            )
            ticks_histories[symbol] = tick_history
            await asyncio.sleep(0.1)  # Avoid rate limits

        self.market_collector.start()
        for strategy in self.strategies.values():
            strategy.load_historical_data(ticks_histories)
            strategy.start_listening()
            if isinstance(strategy, MultivariantStrategy):
                await strategy.load_pca_statistics()
                logger.info("PCA statistics loaded for multivariate strategy")
        self.trade_manager.start_listening()
        self.risk_manager.start_listening()

    async def start_strategy_only(self, strategy_name: str):
        strategy = self.strategies.get(strategy_name)
        if not strategy:
            logger.error(f"Strategy {strategy_name} not found.")
            return

        ticks_histories = dict()
        for symbol in self.config.market_collector.symbols:
            tick_history = await self.exchange_client.fetch_ohlcv(
                symbol, timeframe="1m", limit=50
            )
            ticks_histories[symbol] = tick_history
            await asyncio.sleep(0.1)  # Avoid rate limits

        self.market_collector.start()
        strategy.load_historical_data(ticks_histories)
        strategy.start_listening()
        if isinstance(strategy, MultivariantStrategy):
            await strategy.load_pca_statistics()
            logger.info("PCA statistics loaded for multivariate strategy")

    async def pause_strategy_only(self, strategy_name: str):
        strategy = self.strategies.get(strategy_name)
        if not strategy:
            logger.error(f"Strategy {strategy_name} not found.")
            return

        strategy.stop_listening()

    async def stop(self):
        self.risk_manager.stop_listening()
        self.market_collector.stop()
        for strategy in self.strategies.values():
            strategy.stop_listening()
        self.trade_manager.stop_listening()
        self.db.close()
        await self.redis.disconnect()

    async def pause(self):
        self.market_collector.stop()
        self.risk_manager.stop_listening()
        for strategy in self.strategies.values():
            strategy.stop_listening()
        self.trade_manager.stop_listening()


_runner: Optional[Runner] = None


def get_runner() -> Optional[Runner]:
    """Get the global Runner instance.

    Returns:
        Runner instance if initialized, None otherwise
    """
    return _runner


def init_runner(config: Settings) -> None:
    """Initialize the global Runner instance.

    Args:
        config: Application settings
    """
    global _runner
    if _runner is None:
        _runner = Runner(config)
