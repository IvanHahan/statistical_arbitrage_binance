"""Regression tests for market collector wiring in Runner.

The collector is owned by
:class:`~src.services.market_collector_service.MarketCollectorService`.
``Runner._setup`` attaches runtime deps; ``Runner._bootstrap`` starts the service.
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
    runner.config.risk_manager = MagicMock()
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
    from src.scheduler.scheduler import Scheduler

    runner.scheduler = Scheduler()
    runner.scheduler._aps = MagicMock()
    runner.process_pool = MagicMock()
    runner.market_collector_service = None
    runner.event_bus_service = None
    runner._market_tick_listeners = []
    runner.publisher = None

    return runner


def test_setup_attaches_market_collector_service():
    """``Runner._setup`` must attach strategies to the collector service."""
    runner = _build_runner_with_mocks()
    fake_service = MagicMock()
    fake_service.attach = MagicMock()
    runner.market_collector_service = fake_service

    with (
        patch("src.runner.init_position_manager", MagicMock()),
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.RiskManager", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.init_trade_manager", MagicMock()),
        patch("src.runner.PortfolioManager", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
        patch.object(runner, "_register_market_tick_listeners", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    fake_service.attach.assert_called_once()
    kwargs = fake_service.attach.call_args.kwargs
    assert "strategies" in kwargs
    assert "position_manager" not in kwargs


def test_bootstrap_starts_market_collector_service():
    """``Runner._bootstrap`` must start the market collector service."""
    runner = _build_runner_with_mocks()
    fake_service = MagicMock()
    fake_service.start = AsyncMock()
    runner.market_collector_service = fake_service

    runner.risk_manager = MagicMock()
    runner.risk_manager.start_listening = MagicMock()
    runner.trade_manager = MagicMock()
    runner.trade_manager.start_listening = MagicMock()

    import asyncio

    asyncio.run(runner._bootstrap())

    fake_service.start.assert_awaited_once()


def test_stop_services_stops_market_collector_service():
    """``Runner.stop_services`` must stop the market collector service."""
    runner = _build_runner_with_mocks()
    fake_service = MagicMock()
    fake_service.stop = AsyncMock()
    runner.market_collector_service = fake_service
    runner.risk_manager = MagicMock()
    runner.risk_manager.stop_listening = MagicMock()
    runner.trade_manager = MagicMock()
    runner.trade_manager.stop_listening = MagicMock()

    import asyncio

    asyncio.run(runner.stop_services())

    fake_service.stop.assert_awaited_once()


def test_setup_does_not_register_market_collector_scheduler_jobs():
    """Rediscovery is owned by the service, not Runner scheduler."""
    runner = _build_runner_with_mocks()
    fake_service = MagicMock()
    fake_service.attach = MagicMock()
    runner.market_collector_service = fake_service

    with (
        patch("src.runner.init_position_manager", MagicMock()),
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.RiskManager", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.init_trade_manager", MagicMock()),
        patch("src.runner.PortfolioManager", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
        patch.object(runner, "_register_market_tick_listeners", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    from src.market_collector.jobs import MarketCollectorRestartJob

    for job in runner.scheduler.jobs:
        assert not isinstance(job, MarketCollectorRestartJob)
