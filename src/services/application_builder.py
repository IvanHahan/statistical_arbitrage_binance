"""Assemble the process :class:`ServiceRegistry` from settings.

One function — no Runner. ``main`` builds the registry, then
``start_all`` / ``stop_all`` owns lifecycle.
"""

from __future__ import annotations

from typing import Any

from src.agent_pipeline.analyzer import configure_trading_agents_pipeline
from src.agent_pipeline.pipeline import TradingAgentsPipeline
from src.basket_discovery.models import BasketDiscoveryConfig
from src.data_operations.positions import PositionCRUD
from src.infra.db import init_db
from src.infra.redis_client import init_redis
from src.jobs import BasketDiscoveryJob, PositionReconcilerJob
from src.services.basket_strategy_service import BasketStrategyService
from src.services.event_bus.service import RedisEventBusService
from src.services.exchange_factory import build_exchange_resources
from src.services.market_collector_service import MarketCollectorService
from src.services.portfolio import configure_portfolio
from src.services.position_monitor_service import PositionMonitorService
from src.services.postgres_service import PostgresService
from src.services.redis_service import RedisService
from src.services.registry import ServiceRegistry
from src.services.scheduler_service import SchedulerService
from src.services.trading_service import TradingService
from src.strategies import (
    get_strategy_class,
    is_agent_strategy,
    is_basket_strategy,
    iter_agent_strategy_entries,
    iter_basket_strategy_entries,
)
from src.strategies.agent_strategy import AgentStrategy, AgentStrategyConfig
from src.strategies.registry import StrategyRegistry, init_strategy_registry
from src.utils.config import Settings, TelegramConfig
from src.utils.logging import logger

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


def _basket_discovery_fallback_symbols(settings: Settings) -> list[str]:
    """Binance-only emergency pool; IBKR must not fall back to crypto perps."""
    if settings.exchange == "ibkr":
        return []
    return _BASKET_DISCOVERY_FALLBACK_SYMBOLS


def _basket_discovery_config(settings: Settings, name: str) -> Any:
    configs = getattr(settings, "basket_discoveries", None) or {}
    cfg = configs.get(name)
    if cfg is not None:
        return cfg
    logger.warning(
        f"No basket_discoveries entry for '{name}'; "
        f"falling back to default BasketDiscoveryConfig (basket_size=3). "
        f"See ADR-017 D4."
    )
    return BasketDiscoveryConfig()


def build_service_registry(settings: Settings) -> ServiceRegistry:
    """Construct infra clients, services, strategies, and jobs; return the registry.

    Strategies are ``manually_started`` so ``registry.start_all()`` leaves
    them idle. Scheduler jobs are registered and marked ready before return.
    The scheduler owns the shared process pool used by discovery jobs.
    """
    from src.services.telegram_bot_service import TelegramBotService
    from src.services.telegram_notifier_service import TelegramNotifierService

    db = init_db(settings.database)
    redis = init_redis(settings.redis)
    exchange = build_exchange_resources(settings)
    exchange_client = exchange.client
    exchange_feed = exchange.feed

    registry = ServiceRegistry()
    strategy_registry = StrategyRegistry()
    init_strategy_registry(strategy_registry)

    postgres = PostgresService(db)
    redis_service = RedisService(redis)
    event_bus = RedisEventBusService(redis_service)
    scheduler = SchedulerService()
    telegram_bot = TelegramBotService(TelegramConfig())
    market_collector = MarketCollectorService(
        settings.market_collector,
        event_bus_service=event_bus,
        exchange_feed=exchange_feed,
        exchange_client=exchange_client,
    )

    registry.register(postgres)
    registry.register(redis_service)
    registry.register(event_bus)
    registry.register(scheduler)
    registry.register(telegram_bot)
    registry.register(TelegramNotifierService(telegram_bot, event_bus))
    registry.register(market_collector)

    position_crud = PositionCRUD(postgres, redis_service)
    trading_agents_pipeline = TradingAgentsPipeline(settings.agent)
    configure_trading_agents_pipeline(trading_agents_pipeline)

    trading_session = settings.trading_session

    for name, str_cfg in iter_basket_strategy_entries(settings.strategies):
        discovery_config = _basket_discovery_config(settings, name)
        strategy = BasketStrategyService(
            name,
            str_cfg,
            position_crud=position_crud,
            event_bus_service=event_bus,
            db_pool=db,
            trading_session=trading_session,
        )
        registry.register(strategy)
        strategy_registry.register(strategy)
        job = BasketDiscoveryJob(
            strategy=strategy,
            exchange_client=exchange_client,
            exchange=settings.exchange,
            db_pool=db,
            scheduler=scheduler,
            fallback_symbols=_basket_discovery_fallback_symbols(settings),
            discovery_config=discovery_config,
            position_crud=position_crud,
            trading_session=trading_session,
        )
        if trading_session.enabled:
            job.set_cron_trigger(trading_session.discovery_cron_kwargs())
        scheduler.register(job)
        strategy.bind_discovery_job(scheduler, job.job_id)
        logger.info(
            "Basket registered: {} (basket_size={}, job_id={})",
            name,
            discovery_config.basket_size,
            job.job_id,
        )

    for name, str_cfg in iter_agent_strategy_entries(settings.strategies):
        agent_cfg: AgentStrategyConfig
        if isinstance(str_cfg, AgentStrategyConfig):
            agent_cfg = str_cfg
        else:
            agent_cfg = AgentStrategyConfig(**(str_cfg or {}))
        agent_strategy = AgentStrategy(
            config=agent_cfg,
            position_crud=position_crud,
            exchange_client=exchange_client,
            trading_agents_pipeline=trading_agents_pipeline,
            db_pool=db,
            strategy_name=name,
            trading_session=trading_session,
        )
        if trading_session.enabled:
            agent_strategy.set_cron_trigger(trading_session.agent_cron_kwargs())
        strategy_registry.register(agent_strategy)
        agent_strategy.bind_scheduler(scheduler)
        scheduler.register(agent_strategy)
        analysts = trading_agents_pipeline.resolve_analysts(agent_cfg)
        logger.info(
            "Agent registered: {} (profile={}, analysts={}, job_id={})",
            name,
            agent_cfg.profile,
            ",".join(analysts),
            agent_strategy.job_id,
        )

    for name, str_cfg in settings.strategies.items():
        if is_basket_strategy(name) or is_agent_strategy(name):
            continue
        cls = get_strategy_class(name)
        if cls is None:
            raise ValueError(f"Unknown strategy class for {name}")
        continuous = cls(
            config=str_cfg,
            position_crud=position_crud,
            event_bus_service=event_bus,
            db_pool=db,
            strategy_name=name,
        )
        registry.register(continuous)
        strategy_registry.register(continuous)

    position_monitor = PositionMonitorService(
        config=settings.position_monitor,
        position_crud=position_crud,
        event_bus_service=event_bus,
    )
    trading = TradingService(
        config=settings.trade_manager,
        event_bus_service=event_bus,
        position_crud=position_crud,
        execution_engine=exchange.execution_engine,
    )
    registry.register(position_monitor)
    registry.register(trading)

    configure_portfolio(client=exchange_client, position_crud=position_crud)

    scheduler.add_job(
        PositionReconcilerJob(
            position_crud=position_crud,
            exchange_client=exchange_client,
            config=settings.position_reconciler,
            dry_run=settings.execution.dry_run,
        )
    )
    scheduler.mark_jobs_ready()

    return registry


__all__ = ["build_service_registry"]
