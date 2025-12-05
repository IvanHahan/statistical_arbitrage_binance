"""FastAPI application entry point with health check endpoint."""

import asyncio
from typing import Dict, Optional

from src.execution import create_execution_engine
from src.infra.db import init_db
from src.infra.exchange import BinanceClient, BinanceWebSocketClientOff
from src.infra.redis_client import init_redis
from src.market_collector import MarketDataCollector
from src.portfolio_manager import PortfolioManager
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

        # Core resources
        self.db = init_db(config.database)
        self.redis = init_redis(config.redis)
        self.exchange_client = BinanceClient(config.binance_rest)
        self.exchange_ws_client = BinanceWebSocketClientOff(config.binance)

        # Managers
        self.position_manager = init_position_manager(
            config.position_manager, db_pool=self.db, redis_client=self.redis
        )
        self.market_collector = self._create_market_collector()
        self.strategies = self._create_strategies()
        self.trade_manager = self._create_trade_manager()
        self.risk_manager = self._create_risk_manager()
        self.portfolio_manager = self._create_portfolio_manager()

    # ------------------------------------------------------------------
    # Initialization
    # ------------------------------------------------------------------

    async def initialize(self):
        await self.db.initialize()
        await self.redis.connect()

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------

    def _create_portfolio_manager(self) -> PortfolioManager:
        return PortfolioManager(
            client=self.exchange_client,
            position_manager=self.position_manager,
        )

    def _create_market_collector(self):
        return MarketDataCollector(
            self.config.market_collector,
            self.exchange_ws_client,
            RedisPublisher(self.redis),
        )

    def _create_strategies(self) -> Dict[str, BaseStrategy]:
        """Do NOT start them here — only construct instances."""
        return {
            name: get_strategy_class(name)(
                config=str_cfg,
                consumer=RedisStreamConsumer(self.redis),
                publisher=RedisPublisher(self.redis),
                position_manager=self.position_manager,
            )
            for name, str_cfg in self.config.strategies.items()
        }

    def _create_trade_manager(self):
        engine = create_execution_engine(
            config=self.config.execution,
            client=self.exchange_client,
        )

        tm = init_trade_manager(
            config=self.config.trade_manager,
            consumer=RedisStreamConsumer(self.redis, process_latest_only=False),
            publisher=RedisPublisher(self.redis),
            position_manager=self.position_manager,
            execution_engine=engine,
        )

        tm.register_strategies(list(self.strategies.keys()))
        return tm

    def _create_risk_manager(self):
        self.config.risk_manager.symbols = self.config.market_collector.symbols
        return RiskManager(
            config=self.config.risk_manager,
            position_manager=self.position_manager,
            consumer=RedisStreamConsumer(self.redis),
            publisher=RedisPublisher(self.redis),
        )

    # ------------------------------------------------------------------
    # Services (without strategies)
    # ------------------------------------------------------------------

    async def start(self):
        """
        Start everything EXCEPT strategies.
        Runner startup should NOT auto-start strategies.
        """
        await self.initialize()
        self.market_collector.start()
        self.trade_manager.start_listening()
        self.risk_manager.start_listening()
        logger.info("Core services started (no strategies).")

    async def stop_services(self):
        """Stop the non-strategy parts of the system."""
        self.market_collector.stop()
        self.risk_manager.stop_listening()
        self.trade_manager.stop_listening()
        logger.info("Core services stopped.")

    # ------------------------------------------------------------------
    # Strategy lifecycle
    # ------------------------------------------------------------------

    async def _preload_ohlcv(
        self, tick_accumulation_sec: float = 60, lookback: int = 50
    ) -> Dict[str, list]:
        timeframe = "1m"
        if tick_accumulation_sec >= 60 * 60:
            timeframe = "1h"
        elif tick_accumulation_sec >= 60 * 30:
            timeframe = "30m"
        elif tick_accumulation_sec >= 15 * 60:
            timeframe = "15m"
        elif tick_accumulation_sec >= 5 * 60:
            timeframe = "5m"
        else:
            timeframe = "1m"

        ticks = {}
        for symbol in self.config.market_collector.symbols:
            ticks[symbol] = await self.exchange_client.fetch_ohlcv(
                symbol, timeframe=timeframe, limit=lookback
            )
            await asyncio.sleep(0.1)
        return ticks

    async def start_strategy(self, name: str):
        strategy = self.strategies.get(name)
        if not strategy:
            logger.error(f"Strategy '{name}' not found.")
            return

        ticks = await self._preload_ohlcv(
            self.config.strategies[name].price_tracker.tick_accumulation_sec,
            self.config.strategies[name].price_tracker.lookback_period,
        )
        strategy.load_historical_data(ticks)
        strategy.start_listening()

        if isinstance(strategy, MultivariantStrategy):
            await strategy.load_pca_statistics()

        logger.info(f"Strategy '{name}' started.")

    async def start_all_strategies(self):
        for name, strategy in self.strategies.items():
            if strategy.is_listening:
                continue
            ticks = await self._preload_ohlcv(
                self.config.strategies[name].price_tracker.tick_accumulation_sec,
                self.config.strategies[name].price_tracker.lookback_period,
            )
            strategy.load_historical_data(ticks)
            strategy.start_listening()

            if isinstance(strategy, MultivariantStrategy):
                await strategy.load_pca_statistics()

            logger.info(f"Strategy '{name}' started.")

    async def pause_strategy(self, name: str):
        strategy = self.strategies.get(name)
        if strategy:
            strategy.stop_listening()

    async def pause_all_strategies(self):
        for s in self.strategies.values():
            s.stop_listening()

    # ------------------------------------------------------------------
    # Full system control
    # ------------------------------------------------------------------

    async def stop(self):
        await self.pause_all_strategies()
        await self.stop_services()

        self.db.close()
        await self.redis.disconnect()
        logger.info("Runner fully stopped.")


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
