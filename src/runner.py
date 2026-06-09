"""FastAPI application entry point with health check endpoint."""

import asyncio
from concurrent.futures import ProcessPoolExecutor
from typing import Any, Dict, List, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from src.data_operations.discovered_pairs import DiscoveredPairCRUD
from src.execution import create_execution_engine
from src.infra.db import init_db
from src.infra.exchange import BinanceClient, BinanceWebSocketClientOff
from src.infra.redis_client import init_redis
from src.market_collector import MarketDataCollector
from src.pair_discovery.engine import PairDiscoveryEngine
from src.pair_discovery.scheduler import DiscoveryScheduler
from src.pair_discovery.models import DiscoveredPair
from src.portfolio_manager import PortfolioManager
from src.position_manager import init_position_manager
from src.risk_manager import RiskManager
from src.strategies import get_strategy_class
from src.strategies.base_strategy import BaseStrategy
from src.strategies.multivariant_strategy import MultivariantStrategy
from src.streams.consumer import RedisStreamConsumer
from src.streams.listeners import (
    PairDeletionListener,
    PairDiscoveryListener,
    PositionCloseListener,
    StreamKey,
    SymbolUntradeableListener,
    parse_discovered_pairs_event,
    parse_json_data,
    parse_pairs_deleted,
    parse_position,
    parse_signal,
    parse_symbol_event,
    parse_tick_data,
)
from src.streams.publisher import RedisPublisher
from src.symbol_registry import SymbolRegistry
from src.trade_manager import init_trade_manager
from src.utils.config import Settings
from src.utils.logging import logger


class Runner:
    def __init__(self, config: Settings):
        self.config = config
        self._base_db_name = config.database.name

        # Core resources (external dependencies)
        self.db = init_db(config.database)
        self.redis = init_redis(config.redis)
        self.exchange_client = BinanceClient(config.binance_rest)
        self.exchange_ws_client = BinanceWebSocketClientOff(config.binance)

        # Components (created in _setup)
        self.position_manager = None
        self.market_collector = None
        self.strategies: Dict[str, BaseStrategy] = {}
        self.risk_manager = None
        self.symbol_registry = None
        self.trade_manager = None
        self.portfolio_manager = None
        self.discovered_pair_crud = None
        self.publisher = None

        # Scheduler and process pool
        self.scheduler = AsyncIOScheduler()
        self.process_pool = ProcessPoolExecutor(max_workers=2)

        # Discovery scheduler (created in _setup)
        self.discovery_scheduler = None

    # ------------------------------------------------------------------
    # Public lifecycle
    # ------------------------------------------------------------------

    async def start(self):
        """Start everything EXCEPT strategies."""
        await self.db.initialize()
        await self.redis.connect()
        await self._setup()
        await self._bootstrap()
        await self._schedule()

    # ------------------------------------------------------------------
    # _setup: construct components, wire ALL callbacks
    # ------------------------------------------------------------------

    async def _setup(self):
        """Instantiate all components and register callbacks."""
        # Position manager
        self.position_manager = init_position_manager(
            self.config.position_manager, db_pool=self.db, redis_client=self.redis
        )

        # Strategies (created before collector so collector can reference them)
        self.strategies = {
            name: get_strategy_class(name)(
                config=str_cfg,
                consumer=RedisStreamConsumer(self.redis),
                publisher=RedisPublisher(self.redis),
                position_manager=self.position_manager,
                db_pool=self.db,
            )
            for name, str_cfg in self.config.strategies.items()
        }

        # Market data collection
        self.market_collector = MarketDataCollector(
            self.config.market_collector,
            self.exchange_ws_client,
            RedisPublisher(self.redis),
            symbol_consumer=RedisStreamConsumer(self.redis),
            position_manager=self.position_manager,
            strategies=self.strategies,
        )

        # Risk manager
        self.risk_manager = RiskManager(
            config=self.config.risk_manager,
            position_manager=self.position_manager,
            consumer=RedisStreamConsumer(self.redis, process_latest_only=False),
            publisher=RedisPublisher(self.redis),
        )

        # Symbol registry
        self.symbol_registry = SymbolRegistry(
            db_pool=self.db,
            publisher=RedisPublisher(self.redis),
            consumer=RedisStreamConsumer(self.redis, process_latest_only=False),
        )

        # Trade manager
        engine = create_execution_engine(
            config=self.config.execution,
            client=self.exchange_client,
        )
        self.trade_manager = init_trade_manager(
            config=self.config.trade_manager,
            consumer=RedisStreamConsumer(self.redis, process_latest_only=False),
            publisher=RedisPublisher(self.redis),
            position_manager=self.position_manager,
            execution_engine=engine,
        )
        self.trade_manager.register_strategies(list(self.strategies.keys()))

        # Portfolio manager
        self.portfolio_manager = PortfolioManager(
            client=self.exchange_client,
            position_manager=self.position_manager,
        )

        # Publisher (shared)
        self.publisher = RedisPublisher(self.redis)

        # Discovered pairs CRUD
        self.discovered_pair_crud = DiscoveredPairCRUD(self.db)

        # Discovery scheduler
        self.discovery_scheduler = DiscoveryScheduler(
            scheduler=self.scheduler,
            db_pool=self.db,
            publisher=self.publisher,
            exchange_client=self.exchange_client,
            process_pool=self.process_pool,
            fallback_symbols=[
                "BTCUSDT",
                "ETHUSDT",
                "BNBUSDT",
                "SOLUSDT",
                "XRPUSDT",
                "ADAUSDT",
                "DOGEUSDT",
                "DOTUSDT",
            ],
            discovery_config=self.config.discovery_engine,
        )

        # --- ALL callback registrations happen HERE at the end ---
        self._register_all_callbacks()

    def _register_all_callbacks(self):
        """Register ALL callbacks on each component's consumer.

        Every stream subscription is a direct ``register_callback`` call with
        a shared parser.  No wrapper abstractions.
        """

        # --- TradeManager — trade_on_demand signals ---
        self.trade_manager.consumer.register_callback(
            StreamKey.TRADE_ON_DEMAND,
            self.trade_manager.on_trade_signal,
            parser=parse_signal,
        )

        # --- SymbolRegistry — positions:opened / positions:closed
        #     + discovery:completed ---
        sr_consumer = self.symbol_registry._consumer
        if sr_consumer:
            sr_consumer.register_callback(
                StreamKey.POSITIONS_OPENED,
                self.symbol_registry.on_position_opened,
                parser=parse_position,
            )
            sr_consumer.register_callback(
                StreamKey.POSITIONS_CLOSED,
                self.symbol_registry.on_position_closed,
                parser=parse_position,
            )
            sr_consumer.register_callback(
                StreamKey.DISCOVERY_COMPLETED,
                self.symbol_registry.on_discovery_completed,
                parser=parse_json_data,
            )
            if isinstance(self.symbol_registry, PairDeletionListener):
                sr_consumer.register_callback(
                    StreamKey.PAIRS_DELETED,
                    self.symbol_registry.on_pairs_deleted,
                    parser=parse_pairs_deleted,
                )

        # --- RiskManager — unified market data stream + symbol events ---
        rm_consumer = self.risk_manager.consumer
        rm_consumer.register_callback(
            StreamKey.MARKET_DATA_ALL,
            self.risk_manager.on_tick,
            parser=parse_tick_data,
        )
        rm_consumer.register_callback(
            StreamKey.SYMBOLS_ADDED,
            self.risk_manager.on_symbols_added,
            parser=parse_symbol_event,
        )
        rm_consumer.register_callback(
            StreamKey.SYMBOLS_REMOVED,
            self.risk_manager.on_symbols_removed,
            parser=parse_symbol_event,
        )

        # --- MarketCollector — symbol registry events ---
        mc_consumer = self.market_collector.symbol_consumer
        if mc_consumer:
            mc_consumer.register_callback(
                StreamKey.SYMBOLS_ADDED,
                self.market_collector.on_symbols_added,
                parser=parse_symbol_event,
            )
            mc_consumer.register_callback(
                StreamKey.SYMBOLS_REMOVED,
                self.market_collector.on_symbols_removed,
                parser=parse_symbol_event,
            )

        # --- Strategies — symbol events + extra streams ---
        for name, strategy in self.strategies.items():
            sc = getattr(strategy, "symbol_consumer", None) or getattr(
                strategy, "consumer", None
            )
            if not sc:
                continue

            # Symbol events
            sc.register_callback(
                StreamKey.SYMBOLS_ADDED,
                strategy.on_symbols_added,
                parser=parse_symbol_event,
            )
            sc.register_callback(
                StreamKey.SYMBOLS_REMOVED,
                strategy.on_symbols_removed,
                parser=parse_symbol_event,
            )

            # Pair discovery updates (PairsStrategy only)
            if isinstance(strategy, PairDiscoveryListener):
                sc.register_callback(
                    StreamKey.PAIRS_UPDATED,
                    strategy.on_discovered_pairs,
                    parser=parse_discovered_pairs_event,
                )

            # Position close events (PairsStrategy only)
            if isinstance(strategy, PositionCloseListener):
                sc.register_callback(
                    StreamKey.positions_closed(strategy.strategy_name),
                    strategy.on_position_closed,
                    parser=parse_position,
                )

            # Symbol untradeable events (PairsStrategy only)
            if isinstance(strategy, SymbolUntradeableListener):
                sc.register_callback(
                    StreamKey.SYMBOLS_UNTRADEABLE,
                    strategy.on_symbols_untradeable,
                    parser=parse_symbol_event,
                )

    # ------------------------------------------------------------------
    # _bootstrap: build registry, init symbols, start collector
    # ------------------------------------------------------------------

    async def _bootstrap(self):
        """Build symbol registry, call initial handlers, start market collector."""
        await self.symbol_registry.build()

        # Bootstrap: call handlers directly with initial set
        initial_symbols = self.symbol_registry.get_symbols()
        if initial_symbols:
            await self.market_collector.on_symbols_added(initial_symbols)
            await self.risk_manager.on_symbols_added(initial_symbols)
            for strategy in self.strategies.values():
                await strategy.on_symbols_added(initial_symbols)

        # Start market data collection
        await self.market_collector.start()
        await self.market_collector.restart()
        self.market_collector.start_listening()
        self.trade_manager.start_listening()
        self.risk_manager.start_listening()
        self.symbol_registry.start_listening()

    # ------------------------------------------------------------------
    # _schedule: start listeners, schedulers
    # ------------------------------------------------------------------

    async def _schedule(self):
        """Start trade manager, risk manager, symbol registry, and scheduled jobs."""
        self.scheduler.start()
        self.scheduler.add_job(
            self.market_collector.restart,
            "interval",
            seconds=self.config.market_collector.rediscover_interval_sec,
            id="market_collector_restart",
            replace_existing=True,
        )
        logger.info("Core services started (no strategies).")

    # ------------------------------------------------------------------
    # Services stop
    # ------------------------------------------------------------------

    async def stop_services(self):
        """Stop the non-strategy parts of the system."""
        self.market_collector.stop()
        self.market_collector.stop_listening()
        self.risk_manager.stop_listening()
        self.trade_manager.stop_listening()
        self.symbol_registry.stop_listening()
        logger.info("Core services stopped.")

    # ------------------------------------------------------------------
    # Strategy lifecycle
    # ------------------------------------------------------------------

    async def _preload_ohlcv(
        self,
        symbols: List[str],
        tick_accumulation_sec: float = 60,
        lookback: int = 50,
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
        for symbol in symbols:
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
            list(strategy.subscribed_symbols),
            self.config.strategies[name].price_tracker.tick_accumulation_sec,
            self.config.strategies[name].price_tracker.lookback_period,
        )
        strategy.load_historical_data(ticks)
        strategy.start_listening()

        if isinstance(strategy, MultivariantStrategy):
            await strategy.load_pca_statistics()

        await self.discovery_scheduler.start(name, strategy)
        logger.info(f"Strategy '{name}' started.")

    async def start_all_strategies(self):
        for name, strategy in self.strategies.items():
            if strategy.is_listening:
                continue
            ticks = await self._preload_ohlcv(
                list(strategy.subscribed_symbols),
                self.config.strategies[name].price_tracker.tick_accumulation_sec,
                self.config.strategies[name].price_tracker.lookback_period,
            )
            strategy.load_historical_data(ticks)
            strategy.start_listening()

            if isinstance(strategy, MultivariantStrategy):
                await strategy.load_pca_statistics()

            await self.discovery_scheduler.start(name, strategy)
            logger.info(f"Strategy '{name}' started.")

    async def pause_strategy(self, name: str):
        strategy = self.strategies.get(name)
        if strategy:
            strategy.stop_listening()

        self.discovery_scheduler.stop(name)

    async def pause_all_strategies(self):
        for s in self.strategies.values():
            s.stop_listening()

        self.discovery_scheduler.stop_all()

    # ------------------------------------------------------------------
    # Manual pair discovery
    # ------------------------------------------------------------------

    async def discover_pairs(
        self,
        universe: List[str],
        lookback_days: int,
        **filters: Any,
    ) -> List[DiscoveredPair]:
        """Run pair discovery on a universe of symbols.

        Creates a PairDiscoveryEngine with the runner's exchange_client,
        runs discovery, and returns ranked DiscoveredPair list.
        """
        config = self.config.discovery_engine
        engine = PairDiscoveryEngine(client=self.exchange_client, config=config)
        results = await engine.discover(
            universe=universe,
            lookback_days=lookback_days,
            **filters,
        )
        return results

    # ------------------------------------------------------------------
    # Full system control
    # ------------------------------------------------------------------

    async def stop(self):
        self.scheduler.shutdown(wait=False)
        self.process_pool.shutdown(wait=True)
        await self.pause_all_strategies()
        await self.stop_services()

        await self.db.close()
        await self.redis.disconnect()
        logger.info("Runner fully stopped.")

    async def switch_mode(self, testnet: bool) -> bool:
        """Switch between testnet and live trading modes."""
        if self.config.binance.testnet == testnet:
            return True

        active = await self.position_manager.get_all_active_positions()
        if active:
            logger.warning(
                f"Refusing mode switch: {len(active)} active position(s) open"
            )
            return False

        running = [name for name, s in self.strategies.items() if s.is_listening]

        await self.stop()

        env = "testnet" if testnet else "live"
        self.config.database.name = f"{self._base_db_name}_{env}"
        self.config.redis.db = 0 if testnet else 1
        self.config.binance.testnet = testnet
        self.config.binance_rest.testnet = testnet

        # Reset component references so _setup() recreates them
        self.position_manager = None
        self.market_collector = None
        self.strategies = {}
        self.risk_manager = None
        self.symbol_registry = None
        self.trade_manager = None
        self.portfolio_manager = None
        self.discovered_pair_crud = None
        self.discovery_scheduler = None
        self.scheduler = AsyncIOScheduler()
        self.process_pool = ProcessPoolExecutor(max_workers=2)

        # Re-init core resources
        self.db = init_db(self.config.database)
        self.redis = init_redis(self.config.redis)
        self.exchange_client = BinanceClient(self.config.binance_rest)
        self.exchange_ws_client = BinanceWebSocketClientOff(self.config.binance)

        await self.start()

        for name in running:
            await self.start_strategy(name)

        logger.info(
            f"Switched to {env} mode "
            f"(DB={self.config.database.name}, Redis DB={self.config.redis.db})"
        )
        return True


_runner: Optional[Runner] = None


def get_runner() -> Optional[Runner]:
    """Get the global Runner instance."""
    return _runner


def init_runner(config: Settings) -> None:
    """Initialize the global Runner instance."""
    global _runner
    if _runner is None:
        _runner = Runner(config)
