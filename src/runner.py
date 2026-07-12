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
from src.services.position_watcher_service import PositionWatcherService
from src.services.position_monitor_service import PositionMonitorService
from src.services.postgres_service import PostgresService
from src.services.redis_service import RedisService
from src.services.registry import ServiceRegistry
from src.services.scheduler_service import SchedulerService
from src.services.event_bus import EventType
from src.services.event_bus.in_memory import Listener
from src.services.event_bus.service import RedisEventBusService
from src.services.basket_strategy_service import BasketStrategyService
from src.services.market_collector_controller_service import (
    MarketCollectorControllerService,
)
from src.services.market_collector_service import MarketCollectorService
from src.strategies import get_strategy_class, is_basket_strategy
from src.strategies.base_strategy import BaseStrategy
from src.streams.consumer import RedisStreamConsumer
from src.streams.listeners import parse_tick_data
from src.streams.publisher import RedisPublisher
from src.services.trading_service import TradingService
from src.utils.config import Settings, TelegramConfig
from src.utils.logging import logger

if TYPE_CHECKING:
    pass


_BASKET_DISCOVERY_FALLBACK_SYMBOLS = [
    "BTCUSDT",
    "ETHUSDT",
    "BNBUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "ADAUSDT",
    "DOGEUSDT",
    "DOTUSDT",
]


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
        "scheduler_service",
        "process_pool",
    )

    def __init__(
        self,
        db: Any,
        redis: Any,
        exchange_client: Any,
        exchange_ws_client: Any,
        scheduler_service: SchedulerService,
        process_pool: ProcessPoolExecutor,
    ) -> None:
        self.db = db
        self.redis = redis
        self.exchange_client = exchange_client
        self.exchange_ws_client = exchange_ws_client
        self.scheduler_service = scheduler_service
        self.process_pool = process_pool


class Runner:
    def __init__(self, config: Settings):
        self.config = config

        core = self._build_core_resources(config)
        self.db = core.db
        self.redis = core.redis
        self.exchange_client = core.exchange_client
        self.exchange_ws_client = core.exchange_ws_client
        self.scheduler_service = core.scheduler_service
        self.process_pool = core.process_pool

        self._reset_components()
        self.service_registry = self._build_service_registry()

    @property
    def scheduler(self) -> SchedulerService:
        """Backward-compatible access to the scheduler service."""
        return self.scheduler_service

    @scheduler.setter
    def scheduler(self, value: SchedulerService) -> None:
        self.scheduler_service = value

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_core_resources(config: Settings) -> _CoreResources:
        """Construct the external-dependency objects (DB pool, Redis,
        exchange REST + WS clients, scheduler, process pool).

        Returns a small namespace; caller assigns onto ``self``. The
        returned objects are not yet connected — :meth:`start_registry`
        opens the DB pool and Redis connection before :meth:`start`.

        The :class:`~src.services.scheduler_service.SchedulerService` is
        built empty here; jobs are constructed in ``_setup`` and passed
        via :meth:`SchedulerService.add_job`. ADR-008 D5: Runner is the
        only point that knows the job list.
        """
        scheduler_service = SchedulerService()
        return _CoreResources(
            db=init_db(config.database),
            redis=init_redis(config.redis),
            exchange_client=BinanceClient(config.binance),
            exchange_ws_client=BinanceWebSocketClient(config.binance),
            scheduler_service=scheduler_service,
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
        self.market_collector_controller: Optional[
            MarketCollectorControllerService
        ] = None
        self.event_bus_service: Optional[RedisEventBusService] = None
        self._market_tick_listeners: list[Listener] = []
        self.strategies: Dict[str, BaseStrategy] = {}
        self.basket_strategy_services: Dict[str, BasketStrategyService] = {}
        self.position_monitor: Optional[PositionMonitorService] = None
        self.position_watcher: Optional[PositionWatcherService] = None
        self.trading_service: Optional[TradingService] = None
        self.portfolio_manager: Optional[PortfolioManager] = None
        self.publisher: Optional[RedisPublisher] = None
        # ADR-017 D3: one basket discovery job per basket strategy (one
        # per basket size). Supersedes ADR-016 § D6's singleton statement.
        # The job's ``job_id`` is ``basket_discovery:{strategy_name}``
        # (unique per instance; the ``Scheduler`` dedupes by job_id).
        self.basket_discovery_jobs: Dict[str, BasketDiscoveryJob] = {}

    def _build_service_registry(self) -> ServiceRegistry:
        """Construct infrastructure services and register them."""
        from src.services.telegram_bot_service import TelegramBotService
        from src.services.telegram_notifier_service import TelegramNotifierService

        registry = ServiceRegistry()

        redis_service = RedisService(self.redis)
        postgres_service = PostgresService(self.db)
        event_bus_service = RedisEventBusService(redis_service)
        telegram_bot_service = TelegramBotService(TelegramConfig())
        market_collector_service = MarketCollectorService(
            self.config.market_collector,
            event_bus_service=event_bus_service,
            exchange_ws_client=self.exchange_ws_client,
            exchange_client=self.exchange_client,
        )
        market_collector_controller = MarketCollectorControllerService(
            self.config.market_collector,
            market_collector_service=market_collector_service,
            postgres_service=postgres_service,
        )

        self.market_collector_service = market_collector_service
        self.market_collector_controller = market_collector_controller
        self.event_bus_service = event_bus_service

        registry.register(postgres_service)
        registry.register(redis_service)
        registry.register(event_bus_service)
        registry.register(self.scheduler_service)
        registry.register(telegram_bot_service)
        registry.register(
            TelegramNotifierService(telegram_bot_service, event_bus_service)
        )
        registry.register(market_collector_controller)

        return registry

    # ------------------------------------------------------------------
    # Public lifecycle
    # ------------------------------------------------------------------

    async def start_registry(self) -> None:
        """Start all registered infrastructure services."""
        await self.service_registry.start_all()

    async def stop_registry(self) -> None:
        """Stop all registered infrastructure services."""
        await self.service_registry.stop_all()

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

        # Strategies — basket instances are owned by BasketStrategyService.
        self.strategies = {}
        self.basket_strategy_services = {}
        for name, str_cfg in self.config.strategies.items():
            cls = get_strategy_class(name)
            if cls is None:
                raise ValueError(f"Unknown strategy class for {name}")
            if is_basket_strategy(name):
                if self.event_bus_service is None:
                    raise RuntimeError(
                        "event_bus_service must be set before Runner._setup"
                    )
                service = BasketStrategyService(
                    name,
                    str_cfg,
                    position_manager=self.position_manager,
                    event_bus_service=self.event_bus_service,
                    db_pool=self.db,
                )
                discovery_job = BasketDiscoveryJob(
                    strategy_name=name,
                    exchange_client=self.exchange_client,
                    db_pool=self.db,
                    process_pool=self.process_pool,
                    fallback_symbols=_BASKET_DISCOVERY_FALLBACK_SYMBOLS,
                    discovery_config=self._basket_discovery_config(name),
                    position_manager=self.position_manager,
                )
                self.basket_discovery_jobs[name] = discovery_job
                self.scheduler.register(discovery_job)
                self.basket_strategy_services[name] = service
                self.strategies[name] = service
            else:
                self.strategies[name] = cls(
                    config=str_cfg,
                    consumer=RedisStreamConsumer(self.redis),
                    publisher=RedisPublisher(self.redis),
                    position_manager=self.position_manager,
                    db_pool=self.db,
                    strategy_name=name,
                )

        if self.event_bus_service is None:
            raise RuntimeError("event_bus_service must be set before Runner._setup")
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

        # Trade manager
        engine = create_execution_engine(
            config=self.config.execution,
            client=self.exchange_client,
        )
        if self.event_bus_service is None:
            raise RuntimeError("event_bus_service must be set before Runner._setup")
        self.trading_service = TradingService(
            config=self.config.trade_manager,
            event_bus_service=self.event_bus_service,
            position_manager=self.position_manager,
            execution_engine=engine,
        )
        self.trading_service.register_strategies(list(self.strategies.keys()))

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

        # 1. Basket discovery jobs (ADR-017 D3; one per basket strategy).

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
        self.scheduler_service.mark_jobs_ready()

    def _register_all_callbacks(self):
        """Register ALL callbacks on each component's consumer.

        Every stream subscription is a direct ``register_callback`` call with
        a shared parser.  No wrapper abstractions.
        """

        # PositionMonitorService subscribes to MARKET_TICK in its own ``on_start``.
        # Basket strategy services subscribe in their own ``on_start``.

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

    # ------------------------------------------------------------------
    # _bootstrap: build registry, init symbols, start collector
    # ------------------------------------------------------------------

    @property
    def market_collector(self) -> Optional[MarketCollectorService]:
        """Backward-compatible access to the market collector service."""
        return self.market_collector_service

    async def _bootstrap(self):
        """Bootstrap downstream components after registry services are up."""
        # Market collector is started by MarketCollectorControllerService
        # via the service registry.

        # PositionMonitorService is started on demand by PositionWatcherService
        # when open positions exist.
        logger.info("Runner._bootstrap: starting trade manager and position watcher")
        await self.trading_service.start()
        await self.position_watcher.start()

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
        await self.scheduler_service.start()
        logger.info("Core services started (no strategies).")

    # ------------------------------------------------------------------
    # Services stop
    # ------------------------------------------------------------------

    async def stop_services(self):
        """Stop the non-strategy parts of the system."""
        self._unregister_market_tick_listeners()
        if self.market_collector_controller is not None:
            await self.market_collector_controller.stop()
        if self.position_watcher is not None:
            await self.position_watcher.stop()
        if self.position_monitor is not None and self.position_monitor.is_running:
            await self.position_monitor.stop()
        if self.trading_service is not None:
            await self.trading_service.stop()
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
            logger.warning(
                f"No basket discovery job for '{name}'; cannot enable discovery"
            )
            return
        job.enabled = True
        self.scheduler.resume_job(job.job_id)
        self.scheduler.run_job_now(job.job_id)

    def _disable_basket_discovery(self, name: str) -> None:
        """Disable + pause the basket discovery job for *name*."""
        job = self.basket_discovery_jobs.get(name)
        if job is None:
            return
        job.enabled = False
        self.scheduler.pause_job(job.job_id)

    async def start_strategy(self, name: str) -> None:
        basket_service = self.basket_strategy_services.get(name)
        if basket_service is not None:
            await basket_service.arm_and_start()
            self._enable_basket_discovery(name)
            logger.info(
                f"Runner.start_strategy: '{name}' "
                f"is_running={basket_service.is_running}"
            )
            logger.info(f"Strategy '{name}' started.")
            return

        strategy = self.strategies.get(name)
        if not strategy:
            logger.error(f"Strategy '{name}' not found.")
            return

        # BasketStrategy reads the latest tick per asset, not a candle
        # history, so it neither needs nor exposes a ``price_tracker``
        # config (ADR-016) and has no ``load_historical_data``. Skip the
        # OHLCV preload + load for it.
        if not isinstance(strategy, BasketStrategyService):
            ticks = await self._preload_ohlcv(
                list(strategy.symbols),
                self.config.strategies[name].price_tracker.tick_accumulation_sec,
                self.config.strategies[name].price_tracker.lookback_period,
            )
            strategy.load_historical_data(ticks)
        strategy.start_listening()
        logger.info(
            f"Runner.start_strategy: '{name}' "
            f"is_running={strategy.is_running}"
        )

        logger.info(f"Strategy '{name}' started.")

    async def start_all_strategies(self) -> None:
        logger.info(
            f"Runner.start_all_strategies: starting "
            f"{len(self.strategies)} strategy(s)"
        )
        for name, strategy in self.strategies.items():
            basket_service = self.basket_strategy_services.get(name)
            if basket_service is not None:
                if basket_service.is_running:
                    logger.info(
                        f"Runner.start_all_strategies: '{name}' "
                        f"already listening; skipping"
                    )
                    continue
                await basket_service.arm_and_start()
                self._enable_basket_discovery(name)
                logger.info(f"Strategy '{name}' started.")
                continue
            if strategy.is_running:
                logger.info(
                    f"Runner.start_all_strategies: '{name}' "
                    f"already listening; skipping"
                )
                continue
            # BasketStrategy reads the latest tick per asset, not a
            # candle history — skip the OHLCV preload + load for it
            # (ADR-016).
            if not isinstance(strategy, BasketStrategyService):
                ticks = await self._preload_ohlcv(
                    list(strategy.symbols),
                    self.config.strategies[name].price_tracker.tick_accumulation_sec,
                    self.config.strategies[name].price_tracker.lookback_period,
                )
                strategy.load_historical_data(ticks)
            strategy.start_listening()

            logger.info(f"Strategy '{name}' started.")
        logger.info("Runner.start_all_strategies: all strategies started")

    async def pause_strategy(self, name: str) -> None:
        basket_service = self.basket_strategy_services.get(name)
        if basket_service is not None:
            self._disable_basket_discovery(name)
            await basket_service.disarm_and_stop()
            return

        strategy = self.strategies.get(name)
        if strategy:
            strategy.stop_listening()

    async def set_running_mode(self, name: str, mode: str) -> None:
        """Set the running mode on a listening strategy.

        Modes:
        - ``full`` — entries and exits allowed.
        - ``exit_only`` — close positions only; block new entries.

        The fully shut path remains :meth:`pause_strategy`.
        """
        strategy = self.strategies.get(name)
        if strategy is None:
            logger.error(f"Strategy '{name}' not found.")
            return
        if mode == "full":
            strategy.run_full()
        elif mode == "exit_only":
            strategy.run_exit_only()
        else:
            logger.error(f"Unknown running mode {mode!r} for '{name}'")

    async def pause_all_strategies(self) -> None:
        for name, strategy in self.strategies.items():
            basket_service = self.basket_strategy_services.get(name)
            if basket_service is not None:
                self._disable_basket_discovery(name)
                await basket_service.disarm_and_stop()
                continue
            strategy.stop_listening()

    # ------------------------------------------------------------------
    # Full system control
    # ------------------------------------------------------------------

    async def stop(self):
        await self.scheduler_service.stop()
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
