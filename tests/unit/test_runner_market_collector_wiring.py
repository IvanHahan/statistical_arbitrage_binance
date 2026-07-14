"""Regression tests for market collector wiring in Runner.

The collector is registered in ``Runner._build_service_registry``;
``Runner._bootstrap`` does not start it directly.
"""

from unittest.mock import AsyncMock, MagicMock, patch


def _build_runner_with_mocks():
    """Build a Runner-shaped object with all heavy deps stubbed."""
    from src.services.registry import ServiceRegistry
    from src.services.scheduler_service import SchedulerService as Scheduler

    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())

    runner.config = MagicMock()
    runner.config.market_collector = MagicMock()
    runner.config.market_collector.rediscover_interval_sec = 300
    runner.config.position_manager = MagicMock()
    runner.config.position_monitor = MagicMock()
    runner.config.execution = MagicMock()
    runner.config.execution.dry_run = True
    runner.config.trade_manager = MagicMock()
    runner.config.binance = MagicMock()
    runner.config.database = MagicMock()
    runner.config.redis = MagicMock()
    runner.config.discovery_engine = MagicMock()
    runner.config.position_reconciler = MagicMock()
    runner.config.strategies = {}

    runner.db = MagicMock()
    runner.redis = MagicMock()
    runner.exchange_client = MagicMock()
    runner.exchange_ws_client = MagicMock()
    runner.process_pool = MagicMock()
    runner.service_registry = ServiceRegistry()
    event_bus = MagicMock()
    event_bus.service_id = "event_bus"
    runner.service_registry.register(event_bus)
    postgres = MagicMock()
    postgres.service_id = "postgres"
    redis = MagicMock()
    redis.service_id = "redis"
    runner.service_registry.register(postgres)
    runner.service_registry.register(redis)
    runner.scheduler = Scheduler()
    runner.scheduler._aps = MagicMock()

    return runner


def test_bootstrap_does_not_start_market_collector_directly():
    """Collector lifecycle is owned by the service registry."""
    runner = _build_runner_with_mocks()
    fake_collector = MagicMock()
    fake_collector.start = AsyncMock()
    fake_collector.service_id = "market_collector"
    runner.service_registry.register(fake_collector)

    runner.position_monitor = MagicMock()
    runner.position_monitor.stop = AsyncMock()
    runner.position_monitor.is_running = False
    runner.position_monitor = MagicMock()
    runner.position_monitor.start = AsyncMock()
    runner.trading_service = MagicMock()
    runner.trading_service.start = AsyncMock()
    runner.portfolio_manager = MagicMock()
    runner.portfolio_manager.start = AsyncMock()

    import asyncio

    asyncio.run(runner._bootstrap())

    fake_collector.start.assert_not_called()


def test_stop_services_stops_market_collector():
    """``Runner.stop_services`` must stop the market collector."""
    runner = _build_runner_with_mocks()
    fake_collector = MagicMock()
    fake_collector.stop = AsyncMock()
    fake_collector.service_id = "market_collector"
    runner.service_registry.register(fake_collector)
    runner.position_monitor = MagicMock()
    runner.position_monitor.stop = AsyncMock()
    runner.position_monitor.is_running = False
    runner.trading_service = MagicMock()
    runner.trading_service.stop = AsyncMock()

    import asyncio

    asyncio.run(runner.stop_services())

    fake_collector.stop.assert_awaited_once()


def test_setup_does_not_register_market_collector_scheduler_jobs():
    """Rediscovery is owned by the collector service, not Runner scheduler."""
    runner = _build_runner_with_mocks()

    with (
        patch("src.runner.PositionManagerService", return_value=MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.TradingService", MagicMock()),
        patch("src.runner.PortfolioManagerService", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    job_ids = {j.job_id for j in runner.scheduler.jobs}
    assert "market_collector_restart" not in job_ids
