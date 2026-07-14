"""FastAPI application entry point with health check endpoint.

Per ADR-011: the two-image deployment model means the active mode
(testnet/live) is selected at image build time via the top-level
``MODE`` env var on ``Settings``. There is no runtime mode switch
on ``Runner`` — to change modes, restart the other image.
"""

from concurrent.futures import ProcessPoolExecutor
from typing import TYPE_CHECKING, Any, Dict, Optional, cast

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
from src.services.registry import (
    ServiceRegistry,
    init_service_registry,
    reset_service_registry,
)
from src.services.scheduler_service import SchedulerService
from src.services.event_bus.service import RedisEventBusService
from src.services.basket_strategy_service import BasketStrategyService
from src.services.market_collector_controller_service import (
    MarketCollectorControllerService,
)
from src.services.market_collector_service import MarketCollectorService
from src.strategies import get_strategy_class, is_basket_strategy, iter_basket_strategy_entries
from src.strategies.base_strategy import BaseStrategy
from src.streams.consumer import RedisStreamConsumer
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


class Runner:
    def __init__(self, config: Settings):
        self.config = config
        self.db = init_db(config.database)
        self.redis = init_redis(config.redis)
        self.exchange_client = BinanceClient(config.binance)
        self.exchange_ws_client = BinanceWebSocketClient(config.binance)
        self.process_pool = ProcessPoolExecutor(max_workers=2)
        self.service_registry = self._build_service_registry()
        init_service_registry(self.service_registry)

    @property
    def scheduler(self) -> SchedulerService:
        """Backward-compatible access to the scheduler service."""
        return cast(SchedulerService, self.service_registry.get("scheduler"))

    @scheduler.setter
    def scheduler(self, value: SchedulerService) -> None:
        if "scheduler" in self.service_registry:
            self.service_registry.unregister("scheduler")
        self.service_registry.register(value)

    def _event_bus(self) -> RedisEventBusService:
        return cast(RedisEventBusService, self.service_registry.get("event_bus"))

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------

    def _build_service_registry(self) -> ServiceRegistry:
        """Construct infrastructure services and register them."""
        from src.services.telegram_bot_service import TelegramBotService
        from src.services.telegram_notifier_service import TelegramNotifierService

        registry = ServiceRegistry()

        scheduler_service = SchedulerService()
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

        registry.register(postgres_service)
        registry.register(redis_service)
        registry.register(event_bus_service)
        registry.register(scheduler_service)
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

        # Strategies — one basket instance per YAML entry (ADR-017).
        self.strategies = {}
        self.basket_strategy_services = {}
        self.basket_discovery_jobs = {}
        self._setup_basket_strategy_instances()
        self._setup_non_basket_strategies()

        event_bus = self._event_bus()
        self.position_monitor = PositionMonitorService(
            config=self.config.position_monitor,
            position_manager=self.position_manager,
            event_bus_service=event_bus,
        )
        self.position_watcher = PositionWatcherService(
            position_manager=self.position_manager,
            position_monitor_service=self.position_monitor,
            event_bus_service=event_bus,
        )

        # Trade manager
        engine = create_execution_engine(
            config=self.config.execution,
            client=self.exchange_client,
        )
        self.trading_service = TradingService(
            config=self.config.trade_manager,
            event_bus_service=event_bus,
            position_manager=self.position_manager,
            execution_engine=engine,
        )
        self.service_registry.register(self.position_monitor)
        self.service_registry.register(self.position_watcher)
        self.service_registry.register(self.trading_service)

        # Portfolio manager
        self.portfolio_manager = PortfolioManager(
            client=self.exchange_client,
            position_manager=self.position_manager,
        )

        # Publisher (shared)
        self.publisher = RedisPublisher(self.redis)

        self._setup_scheduler_jobs()

        # --- ALL callback registrations happen HERE at the end ---
        self._register_all_callbacks()
        self.scheduler.mark_jobs_ready()

    def _setup_basket_strategy_instances(self) -> None:
        """Build one ``BasketStrategyService`` + ``BasketDiscoveryJob`` per basket YAML entry.

        ADR-017: each ``basket_strategy_<size>`` key under ``strategies:`` becomes
        its own instance. Basket size and universe live on the matching
        ``basket_discoveries:<name>`` entry — not on ``BasketStrategyConfig``.
        """
        event_bus = self._event_bus()

        for name, str_cfg in iter_basket_strategy_entries(self.config.strategies):
            discovery_config = self._basket_discovery_config(name)
            service = BasketStrategyService(
                name,
                str_cfg,
                position_manager=self.position_manager,
                event_bus_service=event_bus,
                db_pool=self.db,
            )
            discovery_job = BasketDiscoveryJob(
                strategy_name=name,
                exchange_client=self.exchange_client,
                db_pool=self.db,
                process_pool=self.process_pool,
                fallback_symbols=_BASKET_DISCOVERY_FALLBACK_SYMBOLS,
                discovery_config=discovery_config,
                position_manager=self.position_manager,
            )
            self.basket_strategy_services[name] = service
            self.basket_discovery_jobs[name] = discovery_job
            self.strategies[name] = service
            logger.info(
                "Basket instance registered: {} (basket_size={}, job_id={})",
                name,
                discovery_config.basket_size,
                discovery_job.job_id,
            )

    def _setup_non_basket_strategies(self) -> None:
        """Build trend/LLM/other strategies that are not basket instances."""
        for name, str_cfg in self.config.strategies.items():
            if is_basket_strategy(name):
                continue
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

    def _setup_scheduler_jobs(self) -> None:
        """Register scheduled jobs; each starts blocked until ``should_run`` passes."""
        for job in self.basket_discovery_jobs.values():
            self.scheduler.register(job)

        position_reconciler_job = PositionReconcilerJob(
            position_manager=self.position_manager,
            exchange_client=self.exchange_client,
            config=self.config.position_reconciler,
            publisher=self.publisher,
            dry_run=self.config.execution.dry_run,
        )
        self.scheduler.add_job(position_reconciler_job)

    def _register_all_callbacks(self):
        """Register ALL callbacks on each component's consumer.

        Every stream subscription is a direct ``register_callback`` call with
        a shared parser.  No wrapper abstractions.
        """

        # PositionMonitorService subscribes to MARKET_TICK in its own ``on_start``.
        # Basket strategy services subscribe in their own ``on_start``.

    # ------------------------------------------------------------------
    # _bootstrap: build registry, init symbols, start collector
    # ------------------------------------------------------------------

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
        await self.scheduler.start()
        logger.info("Core services started (no strategies).")

    # ------------------------------------------------------------------
    # Services stop
    # ------------------------------------------------------------------

    async def stop_services(self):
        """Stop the non-strategy parts of the system."""
        if "market_collector_controller" in self.service_registry:
            await self.service_registry.stop("market_collector_controller")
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
        """Resume and trigger the basket discovery job for a listening strategy."""
        job = self.basket_discovery_jobs.get(name)
        if job is None:
            logger.warning(
                f"No basket discovery job for '{name}'; cannot enable discovery"
            )
            return
        self.scheduler.resume_job(job.job_id)
        self.scheduler.run_job_now(job.job_id)

    def _disable_basket_discovery(self, name: str) -> None:
        """Pause the basket discovery job while the strategy is shut."""
        job = self.basket_discovery_jobs.get(name)
        if job is None:
            return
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
        await self.scheduler.stop()
        self.process_pool.shutdown(wait=True)
        await self.pause_all_strategies()
        await self.stop_services()
        reset_service_registry()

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
