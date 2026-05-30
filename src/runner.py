"""FastAPI application entry point with health check endpoint."""

import asyncio
import json
from typing import Any, Dict, Optional

from src.data_operations.discovered_pairs import DiscoveredPairCRUD
from src.execution import create_execution_engine
from src.infra.db import init_db
from src.infra.exchange import BinanceClient, BinanceWebSocketClientOff
from src.infra.redis_client import init_redis
from src.market_collector import MarketDataCollector
from src.pair_discovery import DiscoveryConfig, PairDiscoveryEngine
from src.pair_discovery.auto_scheduler import AutoDiscoveryScheduler
from src.pair_discovery.models import DiscoveredPair
from src.portfolio_manager import PortfolioManager
from src.position_manager import init_position_manager
from src.risk_manager import RiskManager
from src.strategies import get_strategy_class
from src.strategies.base_strategy import BaseStrategy
from src.strategies.multivariant_strategy import MultivariantStrategy
from src.streams.consumer import RedisStreamConsumer
from src.streams.publisher import RedisPublisher
from src.symbol_registry import SymbolRegistry
from src.trade_manager import TRADE_MANAGER_STREAM, init_trade_manager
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
        self.auto_scheduler: Optional[AutoDiscoveryScheduler] = None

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

        # Market data collection
        self.market_collector = MarketDataCollector(
            self.config.market_collector,
            self.exchange_ws_client,
            RedisPublisher(self.redis),
        )

        # Strategies
        self.strategies = {
            name: get_strategy_class(name)(
                config=str_cfg,
                consumer=RedisStreamConsumer(self.redis),
                publisher=RedisPublisher(self.redis),
                position_manager=self.position_manager,
            )
            for name, str_cfg in self.config.strategies.items()
        }

        # Risk manager
        self.risk_manager = RiskManager(
            config=self.config.risk_manager,
            position_manager=self.position_manager,
            consumer=RedisStreamConsumer(self.redis),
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

        # Discovered pairs CRUD
        self.discovered_pair_crud = DiscoveredPairCRUD(self.db)

        # --- ALL callback registrations happen HERE at the end ---
        self._register_all_callbacks()

    def _register_all_callbacks(self):
        """Register ALL callbacks on each component's consumer.

        Centralizes callback wiring so component __init__ methods stay
        decoupled from stream registration. Each callback parses raw dicts.
        """

        # Shared parser for symbol registry events (symbols:added / symbols:removed)
        def _parse_symbol_event(data: dict) -> dict:
            payload = json.loads(data["data"])
            return {"symbols": set(payload["symbols"])}

        # TradeManager — on-demand trades
        self.trade_manager.consumer.register_callback(
            TRADE_MANAGER_STREAM, self.trade_manager._on_signal
        )

        # SymbolRegistry — position updates from executed_trades
        sr_consumer = self.symbol_registry._consumer
        if sr_consumer:
            from src.domain import Position

            sr_consumer.register_callback(
                "executed_trades",
                self.symbol_registry._on_position_update,
                parser=lambda data: Position(**json.loads(data["data"])),
            )

        # RiskManager — market data ticks + symbol registry events
        rm_consumer = self.risk_manager.consumer
        for symbol in self.risk_manager.config.symbols:
            rm_consumer.register_callback(
                f"{self.risk_manager.config.stream_prefix}:{symbol}",
                self.risk_manager._on_tick_raw,
            )
        rm_consumer.register_callback(
            "symbols:added",
            self.risk_manager.on_symbols_added,
            parser=_parse_symbol_event,
        )
        rm_consumer.register_callback(
            "symbols:removed",
            self.risk_manager.on_symbols_removed,
            parser=_parse_symbol_event,
        )

        # MarketCollector — symbol registry events
        mc_consumer = self.market_collector.symbol_consumer
        if mc_consumer:
            mc_consumer.register_callback(
                "symbols:added",
                self.market_collector.on_symbols_added,
                parser=_parse_symbol_event,
            )
            mc_consumer.register_callback(
                "symbols:removed",
                self.market_collector.on_symbols_removed,
                parser=_parse_symbol_event,
            )

        # Strategies — market data ticks + symbol registry events
        for name, strategy in self.strategies.items():
            sc = getattr(strategy, "symbol_consumer", None) or getattr(
                strategy, "consumer", None
            )
            if not sc:
                continue

            # Symbol registry events
            sc.register_callback(
                "symbols:added",
                strategy.on_symbols_added,
                parser=_parse_symbol_event,
            )
            sc.register_callback(
                "symbols:removed",
                strategy.on_symbols_removed,
                parser=_parse_symbol_event,
            )

            # Market data ticks (strategy-specific)
            if hasattr(strategy, "symbols"):
                # TrendStrategy
                for symbol in strategy.symbols:
                    sc.register_callback(
                        f"{strategy.config.stream_prefix}:{symbol}",
                        strategy._on_tick_raw,
                    )
            elif hasattr(strategy, "pairs"):
                # PairsStrategy
                all_symbols = set()
                for pair in strategy.pairs:
                    all_symbols.add(pair[0])
                    all_symbols.add(pair[1])
                for symbol in all_symbols:
                    sc.register_callback(
                        f"{strategy.config.stream_prefix}:{symbol}",
                        strategy._on_tick_raw,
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
            event = {"symbols": initial_symbols}
            await self.market_collector.on_symbols_added(event)
            await self.risk_manager.on_symbols_added(event)
            for strategy in self.strategies.values():
                await strategy.on_symbols_added(event)

        # Start market data collection
        await self.market_collector.start()
        self.trade_manager.start_listening()
        self.risk_manager.start_listening()
        self.symbol_registry.start_listening()

    # ------------------------------------------------------------------
    # _schedule: start listeners, schedulers
    # ------------------------------------------------------------------

    async def _schedule(self):
        """Start trade manager, risk manager, symbol registry, and auto-discovery scheduler."""

        # Start auto-discovery scheduler if needed
        for name, strategy in self.strategies.items():
            if (
                hasattr(strategy, "config")
                and hasattr(strategy.config, "pair_source")
                and strategy.config.pair_source.auto_select
            ):
                if self.auto_scheduler is None:
                    self.auto_scheduler = AutoDiscoveryScheduler(self)
                logger.info(f"Auto-discovery enabled for strategy '{name}'")

        if self.auto_scheduler:
            self.auto_scheduler.start()

        logger.info("Core services started (no strategies).")

    # ------------------------------------------------------------------
    # Services stop
    # ------------------------------------------------------------------

    async def stop_services(self):
        """Stop the non-strategy parts of the system."""
        self.market_collector.stop()
        self.risk_manager.stop_listening()
        self.trade_manager.stop_listening()
        self.symbol_registry.stop_listening()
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
    # Pair discovery
    # ------------------------------------------------------------------

    async def discover_pairs(
        self,
        universe: list[str],
        lookback_days: int,
        **filters: Any,
    ) -> list[DiscoveredPair]:
        """Run pair discovery on a universe of symbols."""
        config = DiscoveryConfig()
        engine = PairDiscoveryEngine(client=self.exchange_client, config=config)
        results = await engine.discover(
            universe=universe,
            lookback_days=lookback_days,
            **filters,
        )
        return results

    async def update_strategy_pairs(
        self,
        strategy_name: str,
        discovered_pairs: list[DiscoveredPair],
        notify: bool = False,
    ) -> None:
        """Update a strategy with discovered pairs."""
        strategy = self.strategies.get(strategy_name)
        if not strategy:
            logger.error(f"Strategy '{strategy_name}' not found")
            return

        if not hasattr(strategy, "update_pairs"):
            logger.error(f"Strategy '{strategy_name}' does not support pair updates")
            return

        all_symbols = set()
        for dp in discovered_pairs:
            all_symbols.add(dp.pair[0])
            all_symbols.add(dp.pair[1])

        ticks = await self._preload_ohlcv(
            self.config.strategies[strategy_name].price_tracker.tick_accumulation_sec,
            self.config.strategies[strategy_name].price_tracker.lookback_period,
        )

        await strategy.update_pairs(discovered_pairs)
        strategy.load_historical_data(ticks)

        try:
            await self.discovered_pair_crud.save_pairs(strategy_name, discovered_pairs)
        except Exception as e:
            logger.warning(f"Failed to persist discovered pairs: {e}")

        await self.symbol_registry.on_discovery_run()

        pairs_str = ", ".join([f"{dp.pair[0]}/{dp.pair[1]}" for dp in discovered_pairs])
        logger.info(f"Strategy '{strategy_name}' updated with pairs: {pairs_str}")

        if notify and hasattr(self, "_telegram_bot"):
            from src.telegram_bot.bot import trading_bot

            msg = f"Strategy '{strategy_name}' updated with {len(discovered_pairs)} pairs: {pairs_str}"
            await trading_bot.bot.send_message(
                chat_id=trading_bot.config.chat_id,
                text=msg,
            )

    # ------------------------------------------------------------------
    # Full system control
    # ------------------------------------------------------------------

    async def stop(self):
        if self.auto_scheduler:
            self.auto_scheduler.stop()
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
        self.auto_scheduler = None

        # Re-init core resources
        self.db = init_db(self.config.database)
        self.redis = init_redis(self.config.redis)
        self.exchange_client = BinanceClient(self.config.binance_rest)
        self.exchange_ws_client = BinanceWebSocketClientOff(self.config.binance)

        await self.start()

        for name in running:
            await self.start_strategy(name)

        logger.info(
            f"Switched to {env} mode (DB={self.config.database.name}, Redis DB={self.config.redis.db})"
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
