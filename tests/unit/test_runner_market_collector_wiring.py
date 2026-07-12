"""Regression tests for market collector wiring in Runner.

The collector is owned by
:class:`~src.services.market_collector_service.MarketCollectorService`.
The controller is registered in ``Runner._build_service_registry``;
``Runner._bootstrap`` does not
start the collector directly.
"""

from unittest.mock import AsyncMock, MagicMock, patch


def _build_runner_with_mocks():
    """Build a Runner-shaped object with all heavy deps stubbed."""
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
    from src.services.scheduler_service import SchedulerService as Scheduler

    runner.scheduler = Scheduler()
    runner.scheduler._aps = MagicMock()
    runner.process_pool = MagicMock()
    runner.market_collector_service = None
    runner.market_collector_controller = None
    runner.event_bus_service = None
    runner._market_tick_listeners = []
    runner.publisher = None
    runner.event_bus_service = MagicMock()

    return runner


def test_bootstrap_does_not_start_market_collector_directly():
    """Collector lifecycle is owned by the controller via the registry."""
    runner = _build_runner_with_mocks()
    fake_collector = MagicMock()
    fake_collector.start = AsyncMock()
    fake_controller = MagicMock()
    fake_controller.start = AsyncMock()
    runner.market_collector_service = fake_collector
    runner.market_collector_controller = fake_controller

    runner.position_monitor = MagicMock()
    runner.position_monitor.stop = AsyncMock()
    runner.position_monitor.is_running = False
    runner.position_watcher = MagicMock()
    runner.position_watcher.start = AsyncMock()
    runner.trading_service = MagicMock()
    runner.trading_service.start = AsyncMock()

    import asyncio

    asyncio.run(runner._bootstrap())

    fake_collector.start.assert_not_called()
    fake_controller.start.assert_not_called()


def test_stop_services_stops_market_collector_controller():
    """``Runner.stop_services`` must stop the market collector controller."""
    runner = _build_runner_with_mocks()
    fake_controller = MagicMock()
    fake_controller.stop = AsyncMock()
    runner.market_collector_controller = fake_controller
    runner.position_watcher = MagicMock()
    runner.position_watcher.stop = AsyncMock()
    runner.position_monitor = MagicMock()
    runner.position_monitor.stop = AsyncMock()
    runner.position_monitor.is_running = False
    runner.trading_service = MagicMock()
    runner.trading_service.stop = AsyncMock()

    import asyncio

    asyncio.run(runner.stop_services())

    fake_controller.stop.assert_awaited_once()


def test_setup_does_not_register_market_collector_scheduler_jobs():
    """Rediscovery is owned by the controller service, not Runner scheduler."""
    runner = _build_runner_with_mocks()
    runner.market_collector_service = MagicMock()

    with (
        patch("src.runner.init_position_manager", MagicMock()),
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.PositionWatcherService", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.TradingService", MagicMock()),
        patch("src.runner.PortfolioManager", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
        patch.object(runner, "_register_market_tick_listeners", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    from src.market_collector.jobs import MarketCollectorRestartJob

    for job in runner.scheduler.jobs:
        assert not isinstance(job, MarketCollectorRestartJob)
