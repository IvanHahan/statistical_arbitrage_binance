"""FastAPI application entry point with health check endpoint."""

import asyncio
import json
from concurrent.futures import ProcessPoolExecutor
from enum import Enum
from typing import Any, Dict, List, Optional, Set

from src.data_operations.discovered_pairs import DiscoveredPairCRUD
from src.execution import create_execution_engine
from src.infra.db import init_db
from src.infra.exchange import BinanceClient, BinanceWebSocketClient
from src.infra.redis_client import init_redis
from src.market_collector import MarketDataCollector
from src.market_collector.jobs import MarketCollectorRestartJob
from src.pair_discovery.engine import PairDiscoveryEngine
from src.pair_discovery.job import PairDiscoveryJob
from src.pair_discovery.models import DiscoveredPair
from src.portfolio_manager import PortfolioManager
from src.position_manager import init_position_manager
from src.position_reconciler.job import PositionReconcilerJob
from src.risk_manager import RiskManager
from src.scheduler.scheduler import Scheduler
from src.strategies import get_strategy_class
from src.strategies.base_strategy import BaseStrategy
from src.strategies.multivariant_strategy import MultivariantStrategy
from src.streams.consumer import RedisStreamConsumer
from src.streams.listeners import (
    PairDiscoveryListener,
    PositionCloseListener,
    StreamKey,
    SymbolUntradeableListener,
    parse_discovered_pairs_event,
    parse_position,
    parse_signal,
    parse_tick_data,
)
from src.streams.publisher import RedisPublisher
from src.trade_manager import init_trade_manager
from src.utils.config import Settings
from src.utils.logging import logger


class Mode(Enum):
    """Runner operating mode.

    Mirrors the active testnet flag on ``Settings.binance`` and is the
    single read-site for mode-aware UI (Telegram keyboards, status
    commands). See ADR-005 § Decision 3.
    """

    TESTNET = "testnet"
    LIVE = "live"

    @property
    def testnet(self) -> bool:
        """Back-compat boolean read for the WS URL builder and old call sites."""
        return self is Mode.TESTNET

    @property
    def db_suffix(self) -> str:
        return self.value

    @classmethod
    def from_testnet(cls, testnet: bool) -> "Mode":
        return cls.TESTNET if testnet else cls.LIVE


class RunnerBusy(Exception):
    """Raised when ``Runner.switch_mode`` is invoked while another
    different-value mode switch is in progress.

    Same-value calls short-circuit before acquiring the lock and never
    raise this. See ADR-005 § Decision 3.
    """

    pass


def _parse_symbols_payload(raw: dict) -> Set[str]:
    """Parse a ``{"symbols": [...]}`` payload into a set.

    Local helper retained for the one remaining consumer of the
    symbols-payload shape (``SYMBOLS_UNTRADEABLE`` from
    ``trade_manager``). The ``parse_symbol_event`` shared parser was
    removed in T-024 (Path B) along with the orphan
    ``symbols:added`` / ``symbols:removed`` streams.
    """
    payload = json.loads(raw["data"])
    return set(payload.get("symbols", []))


class _CoreResources:
    """Bundle of external-dependency objects owned by ``Runner``.

    Returned by ``Runner._build_core_resources``; fields are plain
    attributes with no behaviour. Keeps ``__init__`` and ``switch_mode``
    in lockstep without introducing a new public type.
    """

    __slots__ = (
        "db",
        "redis",
        "exchange_client",
        "exchange_ws_client",
        "scheduler",
        "process_pool",
    )

    def __init__(
        self,
        db: Any,
        redis: Any,
        exchange_client: Any,
        exchange_ws_client: Any,
        scheduler: Scheduler,
        process_pool: ProcessPoolExecutor,
    ) -> None:
        self.db = db
        self.redis = redis
        self.exchange_client = exchange_client
        self.exchange_ws_client = exchange_ws_client
        self.scheduler = scheduler
        self.process_pool = process_pool


class Runner:
    def __init__(self, config: Settings):
        self.config = config
        self.mode: Mode = Mode.from_testnet(config.binance.testnet)
        self._mode_lock = asyncio.Lock()

        core = self._build_core_resources(config)
        self.db = core.db
        self.redis = core.redis
        self.exchange_client = core.exchange_client
        self.exchange_ws_client = core.exchange_ws_client
        self.scheduler = core.scheduler
        self.process_pool = core.process_pool

        self._reset_components()

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_core_resources(config: Settings) -> _CoreResources:
        """Construct the external-dependency objects (DB pool, Redis,
        exchange REST + WS clients, scheduler, process pool).

        Used both by ``__init__`` and by ``switch_mode`` so the two paths
        stay in lockstep. Returns a small namespace; caller assigns onto
        ``self``. The returned objects are not yet connected — call
        ``db.initialize()`` / ``redis.connect()`` before use (see
        ``start()``).

        The ``Scheduler`` is built empty here; jobs are constructed in
        ``_setup`` and passed via ``Scheduler.add_job``. ADR-008 D5:
        Runner is the only point that knows the job list.
        """
        return _CoreResources(
            db=init_db(config.database),
            redis=init_redis(config.redis),
            exchange_client=BinanceClient(config.binance),
            exchange_ws_client=BinanceWebSocketClient(config.binance),
            scheduler=Scheduler(),
            process_pool=ProcessPoolExecutor(max_workers=2),
        )

    def _reset_components(self) -> None:
        """Reset all component-level attributes to their pre-``_setup`` state.

        ``_setup`` is the single creator of these objects. Calling this
        before re-running ``_setup`` (e.g. from ``switch_mode``) guarantees
        a clean rebuild with no leftover references to the old mode's
        containers or exchange client.
        """
        self.position_manager = None
        self.market_collector = None
        self.strategies: Dict[str, BaseStrategy] = {}
        self.risk_manager = None
        self.trade_manager = None
        self.portfolio_manager = None
        self.discovered_pair_crud = None
        self.publisher = None
        # ``pair_discovery_job`` is the only job the runner holds a
        # direct reference to — used to inject ``crud`` at construction
        # and to fire ``_trigger_discovery_for`` from the strategy
        # lifecycle hooks (T-026; ADR-009 D1/D3). The job itself is
        # strategy-decoupled; the mutators it had in T-025
        # (``set_strategy`` / ``clear_strategy``) are gone. The other
        # jobs (market-collector restart, position reconciler) are
        # owned by the Scheduler; access them via
        # ``self.scheduler.jobs`` if needed.
        self.pair_discovery_job: Optional[PairDiscoveryJob] = None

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

        # ------------------------------------------------------------------
        # Scheduled jobs (T-025; see ADR-008)
        # ------------------------------------------------------------------
        # The runner is the only point that knows the job list (ADR-008 D5).
        # Each job is constructed with the deps it needs and registered
        # with the unified ``Scheduler`` below. New scheduled work is a
        # 1-class change: subclass ``BaseJob``, set the three required
        # attrs, implement ``run()``, register here.

        # 1. Market collector restart — canonical "add a new job" example
        #    (ADR-008 D4). Replaces the inline apscheduler.add_job call
        #    that previously lived in ``_schedule``. The local var
        #    goes out of scope after registration; the Scheduler is
        #    the sole owner (the job is reachable via
        #    ``self.scheduler.jobs`` if needed).
        market_collector_restart_job = MarketCollectorRestartJob(
            collector=self.market_collector,
            interval_sec=self.config.market_collector.rediscover_interval_sec,
        )
        self.scheduler.add_job(market_collector_restart_job)

        # 2. Pair discovery — singleton (ADR-008 D3 amended by ADR-009
        #    D1/D3). The job is **decoupled from the strategy**: it
        #    holds no ``BaseStrategy`` reference, no ``set_strategy`` /
        #    ``clear_strategy`` mutators. The "should I run?" decision
        #    is a DB query against ``discovered_pair_crud``
        #    (``get_active_pairs(strategy_name)``). The strategy's
        #    keep/obsolete policy lives in ``update_pairs`` on the
        #    ``pairs:updated`` event. The runner injects ``crud`` at
        #    construction; the scheduler is the tick-loop owner.
        self.pair_discovery_job = PairDiscoveryJob(
            strategy_name="pairs_strategy",
            exchange_client=self.exchange_client,
            publisher=self.publisher,
            db_pool=self.db,
            process_pool=self.process_pool,
            crud=self.discovered_pair_crud,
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
        self.scheduler.add_job(self.pair_discovery_job)

        # 3. Position reconciler (detect + alert only; see ADR-004).
        #    Reads via the BasePositionManager (NOT PortfolioManager —
        #    that would double the Binance API weight per tick).
        #    Publishes operator alerts to the telegram:notify stream
        #    (ADR-007). Local var; the Scheduler owns the reference.
        position_reconciler_job = PositionReconcilerJob(
            position_manager=self.position_manager,
            exchange_client=self.exchange_client,
            config=self.config.position_reconciler,
            publisher=self.publisher,
        )
        self.scheduler.add_job(position_reconciler_job)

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

        # --- RiskManager — unified market data stream ---
        rm_consumer = self.risk_manager.consumer
        rm_consumer.register_callback(
            StreamKey.MARKET_DATA_ALL,
            self.risk_manager.on_tick,
            parser=parse_tick_data,
        )

        # --- Strategies — symbol events + extra streams ---
        for name, strategy in self.strategies.items():
            sc = getattr(strategy, "symbol_consumer", None) or getattr(
                strategy, "consumer", None
            )
            if not sc:
                continue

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
                    parser=_parse_symbols_payload,
                )

    # ------------------------------------------------------------------
    # _bootstrap: build registry, init symbols, start collector
    # ------------------------------------------------------------------

    async def _bootstrap(self):
        """Start market collector and bootstrap downstream components."""
        await self.market_collector.restart()

        # RiskManager gets its initial symbol set via the lazy tracker
        # creation in on_tick (see RiskManager:on_tick). No bootstrap
        # stream event needed — the unified market_data:all stream
        # carries the symbols the first time they tick.
        self.trade_manager.start_listening()
        self.risk_manager.start_listening()

    # ------------------------------------------------------------------
    # _schedule: start listeners, schedulers
    # ------------------------------------------------------------------

    async def _schedule(self):
        """Start trade manager, risk manager, and the unified Scheduler.

        T-025: the inline ``apscheduler.add_job`` for the market-collector
        restart and the ``position_reconciler_scheduler.start()`` call
        are gone. The ``Scheduler`` owns the shared ``AsyncIOScheduler``
        privately; the three jobs were already registered in ``_setup``;
        ``start()`` registers each enabled job with APScheduler and
        starts the inner scheduler.
        """
        self.scheduler.start()
        logger.info("Core services started (no strategies).")

    # ------------------------------------------------------------------
    # Services stop
    # ------------------------------------------------------------------

    async def stop_services(self):
        """Stop the non-strategy parts of the system."""
        await self.market_collector.stop()
        self.risk_manager.stop_listening()
        self.trade_manager.stop_listening()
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
            list(strategy.symbols),
            self.config.strategies[name].price_tracker.tick_accumulation_sec,
            self.config.strategies[name].price_tracker.lookback_period,
        )
        strategy.load_historical_data(ticks)
        strategy.start_listening()

        if isinstance(strategy, MultivariantStrategy):
            await strategy.load_pca_statistics()

        # If the DB has no active pairs for this strategy, fire an
        # immediate discovery run. The "trigger-on-empty" behaviour
        # matches the pre-T-025 ``DiscoveryScheduler.start()``
        # semantics — without it, a fresh ``pairs_strategy`` waits
        # up to ``check_interval_sec`` for the first tick to land
        # pairs. T-026: the runner no longer calls
        # ``pair_discovery_job.set_strategy(strategy)``; the job is
        # strategy-decoupled (ADR-009 D1/D3).
        if name == "pairs_strategy":
            await self._trigger_discovery_for(name)
        logger.info(f"Strategy '{name}' started.")

    async def start_all_strategies(self):
        for name, strategy in self.strategies.items():
            if strategy.is_listening:
                continue
            ticks = await self._preload_ohlcv(
                list(strategy.symbols),
                self.config.strategies[name].price_tracker.tick_accumulation_sec,
                self.config.strategies[name].price_tracker.lookback_period,
            )
            strategy.load_historical_data(ticks)
            strategy.start_listening()

            if isinstance(strategy, MultivariantStrategy):
                await strategy.load_pca_statistics()

            if name == "pairs_strategy":
                await self._trigger_discovery_for(name)
            logger.info(f"Strategy '{name}' started.")

    async def _trigger_discovery_for(self, name: str) -> None:
        """Fire an immediate discovery run when the strategy has no active pairs.

        Restores the pre-T-025 ``DiscoveryScheduler.start()`` "trigger
        if no active pairs" behaviour (T-025 dropped it during the
        refactor; the operator reported the regression on 2026-06-13).
        A query failure is logged-and-swallowed — the next scheduled
        tick (within ``check_interval_sec``) will retry.

        T-026: the job's "should I run?" decision is now its own DB
        gate (``PairDiscoveryJob._should_run``); we just need to
        kick the job off here, and the job will skip if the DB has
        been populated in the meantime.
        """
        # Both deps are wired in ``_setup`` before any strategy is
        # started; ``start_strategy`` is the only caller and is only
        # reached after ``Runner.start()`` completes, so the asserts
        # below are belt-and-braces for the type checker and never
        # fire in practice. Mirrors the pattern in
        # ``PairDiscoveryJob.run`` (src/pair_discovery/job.py:~150).
        crud = self.discovered_pair_crud
        job = self.pair_discovery_job
        assert crud is not None
        assert job is not None
        try:
            active_pairs = await crud.get_active_pairs(strategy_type=name)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                f"Failed to check active pairs for '{name}'; "
                f"skipping immediate trigger: {exc}"
            )
            return
        if not active_pairs:
            logger.info(f"No active pairs for '{name}'; triggering immediate discovery")
            asyncio.create_task(job.run())

    async def pause_strategy(self, name: str):
        strategy = self.strategies.get(name)
        if strategy:
            strategy.stop_listening()

        # T-026: the singleton ``PairDiscoveryJob`` is no longer
        # strategy-bound (ADR-009 D1/D3). There is nothing to
        # ``clear_strategy()``; the job's gating DB query simply
        # returns False while the strategy is paused (if any active
        # pairs exist in the DB, the next tick will skip; if not,
        # the next tick will run discovery — which is fine, the
        # strategy isn't listening, so it won't process the events).

    async def pause_all_strategies(self):
        for s in self.strategies.values():
            s.stop_listening()
        # T-026: the singleton ``PairDiscoveryJob`` is no longer
        # strategy-bound (ADR-009 D1/D3). Nothing to clear.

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
        self.scheduler.stop()
        self.process_pool.shutdown(wait=True)
        await self.pause_all_strategies()
        await self.stop_services()

        await self.db.close()
        await self.redis.disconnect()
        logger.info("Runner fully stopped.")

    async def switch_mode(self, testnet: bool) -> bool:
        """Switch between testnet and live trading modes.

        Idempotent on same-value (no-op, returns ``True`` without taking
        the lock). Different-value switches serialise on ``_mode_lock``;
        a concurrent different-value call raises ``RunnerBusy`` instead
        of corrupting shared state. See ADR-005 § Decision 3.

        On a connect failure against the new mode's container, the
        ``testnet`` flag is rolled back to its previous value and the
        underlying ``asyncpg.PostgresError`` / ``redis.exceptions.ConnectionError``
        is re-raised so the caller (Telegram ``handle_switch_mode``) can
        surface a clear error. See ADR-006 § Decision 3.
        """
        new_mode = Mode.from_testnet(testnet)
        if self.mode is new_mode:
            logger.debug(f"switch_mode({testnet}): no-op, already in {self.mode.value}")
            return True

        if self._mode_lock.locked():
            raise RunnerBusy(
                f"Runner is already switching mode; current={self.mode.value}, "
                f"requested={new_mode.value}"
            )

        async with self._mode_lock:
            # Re-check inside the lock: a same-value call may have
            # arrived while we waited and already returned True.
            if self.mode is new_mode:
                return True

            active = await self.position_manager.get_all_active_positions()
            if active:
                logger.warning(
                    f"Refusing mode switch: {len(active)} active position(s) open"
                )
                return False

            running = [name for name, s in self.strategies.items() if s.is_listening]

            await self.stop()

            # Save previous flag values so we can roll back on connect
            # failure (ADR-006 § Decision 3). The runner is the only
            # legitimate writer of these flags.
            prev_db_testnet = self.config.database.testnet
            prev_redis_testnet = self.config.redis.testnet

            # Flip the flags; ``host`` / ``port`` / ``name`` / ``url``
            # are derived @property views on DatabaseConfig / RedisConfig
            # and reflect the new mode immediately.
            self.config.database.testnet = testnet
            self.config.redis.testnet = testnet
            self.config.binance.testnet = testnet

            # Re-init core resources against the new mode's container
            core = self._build_core_resources(self.config)
            self.db = core.db
            self.redis = core.redis
            self.exchange_client = core.exchange_client
            self.exchange_ws_client = core.exchange_ws_client
            self.scheduler = core.scheduler
            self.process_pool = core.process_pool

            # Connect-verify: round-trip a SELECT 1 / PING against the
            # new container BEFORE committing the mode flip. On failure
            # we restore the previous flags, close the half-initialised
            # pool, and re-raise so the caller (Telegram) can surface the
            # error. The runner is left on the previous mode with the
            # previous container's resources still available (they were
            # ``.close()``-d in ``stop()`` above; a follow-up ``start()``
            # by the caller would re-open them).
            try:
                await self.db.initialize()
                await self.db.fetchval("SELECT 1")
                redis_ok = await self.redis.connect()
                if not redis_ok:
                    raise RuntimeError(
                        f"Redis PING failed at {self.config.redis.host}:"
                        f"{self.config.redis.port}"
                    )
            except Exception as exc:
                # Roll back flag values so the runner's config surface
                # matches the previous mode.
                self.config.database.testnet = prev_db_testnet
                self.config.redis.testnet = prev_redis_testnet
                self.config.binance.testnet = prev_db_testnet
                try:
                    await self.db.close()
                except Exception:
                    pass
                logger.error(
                    f"Mode switch to {new_mode.value} failed at "
                    f"{self.config.database.host}:{self.config.database.port} "
                    f"(DB) / {self.config.redis.host}:{self.config.redis.port} "
                    f"(Redis); rolled back to {prev_db_testnet and 'testnet' or 'live'}: {exc}"
                )
                raise

            # Connect-verify succeeded — commit the mode flip and
            # recreate downstream components.
            self.mode = new_mode

            # Reset component references so _setup() recreates them
            self._reset_components()

            await self.start()

            for name in running:
                await self.start_strategy(name)

            logger.info(
                f"Switched to {new_mode.value} mode "
                f"(DB host={self.config.database.host} port={self.config.database.port} "
                f"db={self.config.database.name}, "
                f"Redis host={self.config.redis.host} port={self.config.redis.port})"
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
