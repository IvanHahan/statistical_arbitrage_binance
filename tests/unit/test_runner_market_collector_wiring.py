"""Regression tests for MarketDataCollector wiring in Runner.

Catches the bug where the runner instantiated ``MarketDataCollector``
without ``position_manager`` or ``strategies``, so the collector could
not compute the active symbol set on restart().

T-025 update: the runner no longer builds ``DiscoveryScheduler`` or
``PositionReconcilerScheduler``; the restart job is the new
``MarketCollectorRestartJob`` registered with the unified
``Scheduler``. The patches in ``_build_runner_with_mocks`` no longer
need to mock the deleted schedulers.
"""

from unittest.mock import AsyncMock, MagicMock, patch


def _build_runner_with_mocks():
    """Build a Runner-shaped object with all heavy deps stubbed.

    Returns a Runner instance created by bypassing ``__init__`` and
    populating only the attributes ``_setup()`` touches, so we can
    inspect how ``MarketDataCollector`` is wired.
    """
    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())

    runner.config = MagicMock()
    runner.config.market_collector = MagicMock()
    runner.config.market_collector.rediscover_interval_sec = 300
    runner.config.position_manager = MagicMock()
    runner.config.risk_manager = MagicMock()
    runner.config.execution = MagicMock()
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
    # T-025: scheduler is a real ``Scheduler`` instance with a
    # mocked inner ``AsyncIOScheduler`` so add_job / start are
    # observable but APScheduler is not actually started.
    from src.scheduler.scheduler import Scheduler

    runner.scheduler = Scheduler()
    runner.scheduler._aps = MagicMock()
    runner.process_pool = MagicMock()

    return runner


def test_market_collector_built_with_required_kwargs():
    """``Runner._setup`` must pass ``position_manager`` and ``strategies``.

    Regression: previously the runner instantiated
    ``MarketDataCollector(config, ws, publisher)`` without these,
    so ``restart()`` could not compute the active symbol set.
    """
    runner = _build_runner_with_mocks()

    captured_kwargs: dict = {}

    def fake_collector_factory(*args, **kwargs):
        captured_kwargs.update(kwargs)
        collector = MagicMock()
        collector.config = MagicMock()
        return collector

    with (
        patch("src.runner.MarketDataCollector", side_effect=fake_collector_factory),
        patch("src.runner.init_position_manager", MagicMock()),
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.RiskManager", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.init_trade_manager", MagicMock()),
        patch("src.runner.PortfolioManager", MagicMock()),
        patch("src.runner.DiscoveredPairCRUD", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    assert (
        "position_manager" in captured_kwargs
    ), "Runner._setup() did not pass position_manager to MarketDataCollector"
    assert (
        "strategies" in captured_kwargs
    ), "Runner._setup() did not pass strategies to MarketDataCollector"


def test_market_collector_restart_called_in_bootstrap():
    """``Runner._bootstrap`` must call ``market_collector.restart()``.

    ``restart()`` computes the initial active symbol set and starts
    the WebSocket via ``update_symbols()`` when symbols are present.

    T-024 (Path B): the bootstrap no longer calls
    ``risk_manager.on_symbols_added`` — that mixin is gone.
    RiskManager's on_tick creates price trackers lazily.
    """
    runner = _build_runner_with_mocks()

    runner.market_collector = MagicMock()
    runner.market_collector.symbols = []
    runner.market_collector.restart = AsyncMock()

    runner.risk_manager = MagicMock()
    runner.risk_manager.on_symbols_added = AsyncMock()
    runner.risk_manager.start_listening = MagicMock()

    runner.trade_manager = MagicMock()
    runner.trade_manager.start_listening = MagicMock()

    runner.strategies = {}

    with (
        patch.object(runner, "_setup", AsyncMock()),
        patch.object(runner, "_schedule", AsyncMock()),
    ):
        import asyncio

        asyncio.run(runner._bootstrap())

    runner.market_collector.restart.assert_called_once()
    runner.risk_manager.on_symbols_added.assert_not_called()


def test_market_collector_restart_scheduled():
    """``Runner._schedule`` must register the collector restart job.

    T-025: the restart job is now :class:`MarketCollectorRestartJob`
    registered with the unified ``Scheduler``. The single
    ``scheduler.start()`` call replaces the previous inline
    ``add_job`` + the position-reconciler scheduler start.
    """
    runner = _build_runner_with_mocks()

    runner.market_collector = MagicMock()
    runner.market_collector.restart = MagicMock()

    with (
        patch.object(runner, "_setup", AsyncMock()),
        patch.object(runner, "_bootstrap", AsyncMock()),
    ):
        import asyncio

        asyncio.run(runner._schedule())

    # The unified scheduler must have been started exactly once.
    runner.scheduler._aps.start.assert_called_once()


def test_market_collector_restart_job_registered_in_setup():
    """``Runner._setup`` registers :class:`MarketCollectorRestartJob` with the unified scheduler.

    T-025: this is the canonical "add a new job" example. The
    restart job replaces the previous inline
    ``scheduler.add_job(market_collector.restart, ...)`` call in
    ``_schedule``.
    """
    runner = _build_runner_with_mocks()

    fake_collector = MagicMock()
    fake_collector.config = MagicMock()
    fake_collector.restart = MagicMock()

    with (
        patch("src.runner.MarketDataCollector", return_value=fake_collector),
        patch("src.runner.init_position_manager", MagicMock()),
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.RiskManager", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.init_trade_manager", MagicMock()),
        patch("src.runner.PortfolioManager", MagicMock()),
        patch("src.runner.DiscoveredPairCRUD", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    # The MarketCollectorRestartJob is registered with the unified
    # Scheduler; the runner does not hold a direct reference (the
    # Scheduler is the sole owner per ADR-008 D2).
    from src.market_collector.jobs import MarketCollectorRestartJob

    restart_jobs = [
        j for j in runner.scheduler.jobs if isinstance(j, MarketCollectorRestartJob)
    ]
    assert len(restart_jobs) == 1
    assert restart_jobs[0].interval_sec == 300


def test_market_collector_stop_called_in_stop_services():
    """``Runner.stop_services`` must call ``market_collector.stop()``."""
    from unittest.mock import AsyncMock

    runner = _build_runner_with_mocks()

    runner.market_collector = MagicMock()
    runner.market_collector.stop = AsyncMock()
    runner.risk_manager = MagicMock()
    runner.risk_manager.stop_listening = MagicMock()
    runner.trade_manager = MagicMock()
    runner.trade_manager.stop_listening = MagicMock()

    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        Runner.stop_services = Runner.stop_services
    import asyncio

    asyncio.run(runner.stop_services())

    runner.market_collector.stop.assert_awaited_once()


def test_market_collector_stop_awaited_in_stop_services():
    """T-020 regression: ``MarketDataCollector.stop`` is an ``async def`` coroutine;
    ``Runner.stop_services`` must ``await`` it. With a sync ``MagicMock`` the prior
    test passes either way (the call is recorded), so this test uses ``AsyncMock``
    and asserts the coroutine was awaited — not just created. If a future change
    drops the ``await``, ``AsyncMock.assert_awaited_once()`` fails with
    'A coroutine was never awaited' before the warning can ever reach the logs.
    """
    from unittest.mock import AsyncMock

    runner = _build_runner_with_mocks()
    runner.market_collector = MagicMock()
    runner.market_collector.stop = AsyncMock()
    runner.risk_manager = MagicMock()
    runner.risk_manager.stop_listening = MagicMock()
    runner.trade_manager = MagicMock()
    runner.trade_manager.stop_listening = MagicMock()

    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        Runner.stop_services = Runner.stop_services
    import asyncio

    asyncio.run(runner.stop_services())

    runner.market_collector.stop.assert_awaited_once()
