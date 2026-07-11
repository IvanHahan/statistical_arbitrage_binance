"""FastAPI application entry point with health check endpoint.

Per ADR-011: the two-image deployment model means the active mode
(testnet/live) is selected at image build time via the top-level
``MODE`` env var on ``Settings``. There is no runtime mode switch
on ``Runner`` — to change modes, restart the other image.
"""

import asyncio
from concurrent.futures import ProcessPoolExecutor
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from src.basket_discovery.job import BasketDiscoveryJob
from src.execution import create_execution_engine
from src.infra.db import init_db
from src.infra.exchange import BinanceClient, BinanceWebSocketClient
from src.infra.redis_client import init_redis
from src.portfolio_manager import PortfolioManager
from src.position_manager import BasePositionManager, init_position_manager
from src.position_reconciler.job import PositionReconcilerJob
from src.risk_manager import RiskManager
from src.scheduler.scheduler import Scheduler
from src.services.event_bus import EventType
from src.services.event_bus.in_memory import Listener
from src.services.event_bus.service import RedisEventBusService
from src.services.market_collector_service import MarketCollectorService
from src.strategies import get_strategy_class
from src.strategies.base_strategy import BaseStrategy
from src.strategies.basket_strategy import BasketStrategy
from src.streams.consumer import RedisStreamConsumer
from src.streams.listeners import (
    BasketDiscoveryListener,
    BasketInvalidateListener,
    StreamKey,
    parse_json_data,
    parse_signal,
    parse_tick_data,
)
from src.streams.publisher import RedisPublisher
from src.trade_manager import TradeManager, init_trade_manager
from src.utils.config import Settings
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.strategies.base_strategy import PauseLevel


class _CoreResources:
    """Bundle of external-dependency objects owned by ``Runner``.

    Returned by ``Runner._build_core_resources``; fields are plain
    attributes with no behaviour. Keeps the construction site
    (the only place these are built) in one place.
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

        Returns a small namespace; caller assigns onto ``self``. The
        returned objects are not yet connected — the service registry
        opens the DB pool and Redis connection before ``start()`` (see
        ``main.py``).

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
        before re-running ``_setup`` (e.g. in a future restart path)
        guarantees a clean rebuild.
        """
        self.position_manager: Optional[BasePositionManager] = None
        self.market_collector_service: Optional[MarketCollectorService] = None
        self.event_bus_service: Optional[RedisEventBusService] = None
        self._market_tick_listeners: list[Listener] = []
        self.strategies: Dict[str, BaseStrategy] = {}
        self.risk_manager: Optional[RiskManager] = None
        self.trade_manager: Optional[TradeManager] = None
        self.portfolio_manager: Optional[PortfolioManager] = None
        self.publisher: Optional[RedisPublisher] = None
        # ADR-017 D3: one basket discovery job per basket strategy (one
        # per basket size). Supersedes ADR-016 § D6's singleton statement.
        # The job's ``job_id`` is ``basket_discovery:{strategy_name}``
        # (unique per instance; the ``Scheduler`` dedupes by job_id).
        self.basket_discovery_jobs: Dict[str, BasketDiscoveryJob] = {}

    # ------------------------------------------------------------------
    # Public lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start everything EXCEPT strategies."""
        await self._setup()
        await self._bootstrap()
        await self._schedule()

    # ------------------------------------------------------------------
    # _setup: construct components, wire ALL callbacks
    # ------------------------------------------------------------------

    async def _setup(self) -> None:
        """Instantiate all components and register callbacks."""
        # Position manager
        self.position_manager = init_position_manager(
            self.config.position_manager, db_pool=self.db, redis_client=self.redis
        )

        # Strategies (created before collector so collector can reference them)
        self.strategies = {}
        for name, str_cfg in self.config.strategies.items():
            cls = get_strategy_class(name)
            if cls is None:
                raise ValueError(f"Unknown strategy class for {name}")
            self.strategies[name] = cls(
                config=str_cfg,
                consumer=RedisStreamConsumer(self.redis),
                publisher=RedisPublisher(self.redis),
                position_manager=self.position_manager,
                db_pool=self.db,
                strategy_name=name,
            )

        # Market collector service is attached from main (see main.py).
        if self.market_collector_service is not None:
            self.market_collector_service.attach(strategies=self.strategies)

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

        # ------------------------------------------------------------------
        # Scheduled jobs (T-025; see ADR-008)
        # ------------------------------------------------------------------
        # The runner is the only point that knows the job list (ADR-008 D5).
        # Each job is constructed with the deps it needs and registered
        # with the unified ``Scheduler`` below. New scheduled work is a
        # 1-class change: subclass ``BaseJob``, set the three required
        # attrs, implement ``run()``, register here.

        # 1. Basket discovery jobs (ADR-017 D3; one per basket
        #     strategy — one per basket size). Supersedes ADR-016 § D6's
        #     singleton: the runner now holds a dict of jobs keyed by
        #     strategy name. Each job is scoped to its strategy's
        #     ``strategy_name`` (unique ``job_id =
        #     basket_discovery:{strategy_name}``), gates on its own
        #     ``discovered_baskets.strategy_type`` rows, and carries its
        #     own ``BasketDiscoveryConfig`` (from
        #     ``config.basket_discoveries[name]``) — crucially its own
        #     ``basket_size`` + ``universe`` (larger k needs a smaller
        #     universe). All jobs start disabled; the runner enables
        #     each when its basket strategy starts.
        for name, strategy in self.strategies.items():
            if not isinstance(strategy, BasketStrategy):
                continue
            discovery_config = self._basket_discovery_config(name)
            job = BasketDiscoveryJob(
                strategy_name=name,
                exchange_client=self.exchange_client,
                publisher=self.publisher,
                db_pool=self.db,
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
                discovery_config=discovery_config,
                position_manager=self.position_manager,
            )
            self.basket_discovery_jobs[name] = job
            self.scheduler.add_job(job)

        # 2. Position reconciler (detect + alert only; see ADR-004).
        #    Reads via the BasePositionManager (NOT PortfolioManager —
        #    that would double the Binance API weight per tick).
        #    Publishes operator alerts to the telegram:notify stream
        #    (ADR-007). Local var; the Scheduler owns the reference.
        #    Skipped entirely in dry-run: the diff is always empty
        #    (the local DB has no real positions, the dry-run stub
        #    never opens real positions on the exchange), so the
        #    alerts would be false-positive noise and the per-tick
        #    ``account_info`` call would burn Binance API weight for
        #    no operational benefit. Supersedes the "skip-alerts-only"
        #    approach from ADR-015 § D4 (the operator pivoted in
        #    T-039d: prefer zero API weight + zero job bookkeeping
        #    over metrics visibility during dry-run).
        if not self.config.execution.dry_run:
            position_reconciler_job = PositionReconcilerJob(
                position_manager=self.position_manager,
                exchange_client=self.exchange_client,
                config=self.config.position_reconciler,
                publisher=self.publisher,
            )
            self.scheduler.add_job(position_reconciler_job)

        # --- ALL callback registrations happen HERE at the end ---
        self._register_all_callbacks()
        self._register_market_tick_listeners()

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

        # RiskManager ticks are delivered via the event bus (MARKET_TICK);
        # see :meth:`_register_market_tick_listeners`.

        # --- Strategies — symbol events + extra streams ---
        for name, strategy in self.strategies.items():
            sc = getattr(strategy, "symbol_consumer", None) or getattr(
                strategy, "consumer", None
            )
            if not sc:
                continue

            # Basket discovery updates (BasketStrategy only; ADR-016 D6 /
            # ADR-017 D6). The ``BasketDiscoveryJob`` publishes
            # ``baskets:updated``; each ``BasketStrategy`` consumes it and
            # filters by ``strategy_name`` (one job per basket instance per
            # ADR-017 D3, all instances share the stream + early-return on
            # name mismatch). This wiring was missing in T-040 (a latent
            # bug: discovery updates never reached the strategy); it is
            # filled here as the prerequisite for multi-instance baskets.
            if isinstance(strategy, BasketDiscoveryListener):
                sc.register_callback(
                    StreamKey.BASKETS_UPDATED,
                    strategy.on_discovered_baskets,
                    parser=parse_json_data,
                )

            # Basket invalidate events (BasketStrategy only; ADR-016 D6 /
            # ADR-017 D6 — mirrors the pair invalidate contract). The
            # Telegram bot is a pure publisher (``baskets:invalidate``);
            # the strategy owns the DB write + in-memory cleanup.
            if isinstance(strategy, BasketInvalidateListener):
                sc.register_callback(
                    StreamKey.BASKETS_INVALIDATE,
                    strategy.on_baskets_invalidated,
                    parser=parse_json_data,
                )

    def _register_market_tick_listeners(self) -> None:
        """Wire MARKET_TICK consumers: risk manager + legacy stream relay."""
        if self.event_bus_service is None or self.risk_manager is None:
            return
        if self.publisher is None:
            return

        async def on_risk_tick(payload: dict) -> None:
            await self.risk_manager.on_tick(parse_tick_data(payload))

        self._market_tick_listeners.append(
            self.event_bus_service.add_listener(
                "Risk Manager",
                EventType.MARKET_TICK,
                on_risk_tick,
            )
        )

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

    # ------------------------------------------------------------------
    # _bootstrap: build registry, init symbols, start collector
    # ------------------------------------------------------------------

    @property
    def market_collector(self) -> Optional[MarketCollectorService]:
        """Backward-compatible access to the market collector service."""
        return self.market_collector_service

    async def _bootstrap(self):
        """Start market collector and bootstrap downstream components."""
        if self.market_collector_service is not None:
            logger.info("Runner._bootstrap: starting market collector service")
            await self.market_collector_service.start()

        # RiskManager gets its initial symbol set via the lazy tracker
        # creation in on_tick (see RiskManager:on_tick). No bootstrap
        # stream event needed — the unified market_data:all stream
        # carries the symbols the first time they tick.
        logger.info("Runner._bootstrap: starting trade and risk managers")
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
        self._unregister_market_tick_listeners()
        if self.market_collector_service is not None:
            await self.market_collector_service.stop()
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

    # ------------------------------------------------------------------
    # Basket discovery job helpers (ADR-017 D3/D4)
    # ------------------------------------------------------------------

    def _basket_discovery_config(self, name: str) -> "Any":
        """Resolve the ``BasketDiscoveryConfig`` for basket strategy *name*.

        ADR-017 D4: discovery config is per-name
        (``Settings.basket_discoveries``) so each basket size carries its
        own ``basket_size`` + ``universe`` + thresholds. A missing entry
        falls back to a default config with a loud warning — the default
        ``basket_size=3`` will likely be wrong for a k=5/7/10 instance,
        so the warning makes the misconfiguration visible.
        """
        from src.basket_discovery.models import BasketDiscoveryConfig

        configs = getattr(self.config, "basket_discoveries", None) or {}
        cfg = configs.get(name)
        if cfg is not None:
            return cfg
        logger.warning(
            f"No basket_discoveries entry for '{name}'; "
            f"falling back to a default BasketDiscoveryConfig "
            f"(basket_size=3) — this is likely wrong for a multi-size "
            f"instance; add an entry under basket_discoveries: in the "
            f"config. See ADR-017 D4."
        )
        return BasketDiscoveryConfig()

    def _enable_basket_discovery(self, name: str) -> None:
        """Enable + resume + fire-now the basket discovery job for *name*."""
        job = self.basket_discovery_jobs.get(name)
        if job is None:
            logger.warning(f"No basket discovery job for '{name}'; cannot enable")
            return
        job.enabled = True
        self.scheduler.resume_job(f"basket_discovery:{name}")
        self.scheduler.run_job_now(f"basket_discovery:{name}")

    def _disable_basket_discovery(self, name: str) -> None:
        """Disable + pause the basket discovery job for *name*."""
        job = self.basket_discovery_jobs.get(name)
        if job is None:
            return
        job.enabled = False
        self.scheduler.pause_job(f"basket_discovery:{name}")

    async def start_strategy(self, name: str) -> None:
        strategy = self.strategies.get(name)
        if not strategy:
            logger.error(f"Strategy '{name}' not found.")
            return

        # BasketStrategy reads the latest tick per asset, not a candle
        # history, so it neither needs nor exposes a ``price_tracker``
        # config (ADR-016) and has no ``load_historical_data``. Skip the
        # OHLCV preload + load for it.
        if not isinstance(strategy, BasketStrategy):
            ticks = await self._preload_ohlcv(
                list(strategy.symbols),
                self.config.strategies[name].price_tracker.tick_accumulation_sec,
                self.config.strategies[name].price_tracker.lookback_period,
            )
            strategy.load_historical_data(ticks)
        strategy.start_listening()
        logger.info(
            f"Runner.start_strategy: '{name}' "
            f"is_listening={strategy.is_listening}"
        )

        # ADR-017 D3: enable this basket strategy's discovery job when
        # it starts (one job per basket instance).
        if isinstance(strategy, BasketStrategy):
            self._enable_basket_discovery(name)

        logger.info(f"Strategy '{name}' started.")

    async def start_all_strategies(self) -> None:
        logger.info(
            f"Runner.start_all_strategies: starting "
            f"{len(self.strategies)} strategy(s)"
        )
        for name, strategy in self.strategies.items():
            if strategy.is_listening:
                logger.info(
                    f"Runner.start_all_strategies: '{name}' "
                    f"already listening; skipping"
                )
                continue
            # BasketStrategy reads the latest tick per asset, not a
            # candle history — skip the OHLCV preload + load for it
            # (ADR-016).
            if not isinstance(strategy, BasketStrategy):
                ticks = await self._preload_ohlcv(
                    list(strategy.symbols),
                    self.config.strategies[name].price_tracker.tick_accumulation_sec,
                    self.config.strategies[name].price_tracker.lookback_period,
                )
                strategy.load_historical_data(ticks)
            strategy.start_listening()

            # ADR-017 D3: enable each basket strategy's own discovery
            # job when it starts (one job per basket instance).
            if isinstance(strategy, BasketStrategy):
                self._enable_basket_discovery(name)
            logger.info(f"Strategy '{name}' started.")
        logger.info("Runner.start_all_strategies: all strategies started")

    async def pause_strategy(self, name: str) -> None:
        strategy = self.strategies.get(name)
        if strategy:
            strategy.stop_listening()

        # ADR-017 D3: pause this basket strategy's discovery job when it
        # stops (one job per basket instance).
        if strategy is not None and isinstance(strategy, BasketStrategy):
            self._disable_basket_discovery(name)

    async def set_pause_level(self, name: str, level: "PauseLevel") -> None:
        """Set the pause level on a strategy (ADR-014 D3).

        This is the single dispatcher for the new partial-pause states
        (``PauseLevel.ENTRIES``, ``PauseLevel.ENTRIES_AND_EXITS``) and
        the resume-to-full transition (``PauseLevel.NONE``). The
        existing :meth:`pause_strategy` is the "completely shut"
        path; it is not affected by this method.

        Per ADR-014 D3, the dispatcher does **not** touch the
        consumer or the pair-discovery scheduler: the consumer keeps
        running in all ``PauseLevel`` values (so the price trackers
        keep accumulating), and the pair-discovery job keeps running
        so the operator resumes into a fresh pair set. The risk
        manager is independent and stays armed in all states.

        ``set_pause_level`` is defined on ``BaseStrategy``, so all
        strategies accept the call. Hot-path gating (checking
        ``_entries_paused`` / ``_exits_paused``) is opt-in per
        strategy: strategies that don't check the flags simply won't
        act on the level. Re-introducing direct
        ``strategy.pause_level = ...`` reach-in requires a new ADR
        that supersedes ADR-014.
        """
        strategy = self.strategies.get(name)
        if strategy is None:
            logger.error(f"Strategy '{name}' not found.")
            return
        # set_pause_level is defined on BaseStrategy, so all
        # strategies support it. The hot-path gating is opt-in:
        # strategies that don't check _entries_paused / _exits_paused
        # simply won't act on the level (state changes silently).
        strategy.set_pause_level(level)

    async def pause_all_strategies(self) -> None:
        for s in self.strategies.values():
            s.stop_listening()

        # ADR-017 D3: pause every basket discovery job (one per basket
        # instance) when all strategies stop.
        for _bname in list(self.basket_discovery_jobs.keys()):
            self._disable_basket_discovery(_bname)

    # ------------------------------------------------------------------
    # Full system control
    # ------------------------------------------------------------------

    async def stop(self):
        self.scheduler.stop()
        self.process_pool.shutdown(wait=True)
        await self.pause_all_strategies()
        await self.stop_services()

        logger.info("Runner fully stopped.")


_runner: Optional[Runner] = None


def get_runner() -> Optional[Runner]:
    """Get the global Runner instance."""
    return _runner


def init_runner(config: Settings) -> None:
    """Initialize the global Runner instance."""
    global _runner
    if _runner is None:
        _runner = Runner(config)
