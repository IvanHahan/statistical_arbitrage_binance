"""Regression tests for the Position Reconciler wiring in ``Runner``.

Catches the bug where the runner instantiates ``PositionReconcilerJob``
with the ``PortfolioManager`` (which would re-fetch Binance state on
every reconciliation tick and couple the reconciler to the PnL/stats
surface). The correct read path is the ``BasePositionManager`` — see
[ADR-004 § Decision 2](../adrs/adr-004-position-reconciler-policy.md).
"""

from unittest.mock import AsyncMock, MagicMock, patch


def _build_runner_with_mocks(
    position_manager=None, portfolio_manager=None, dry_run=False
):
    """Build a Runner-shaped object with all heavy deps stubbed.

    The reconciler wiring is what we are testing, so we let the real
    ``_setup`` run (patching only the things it instantiates) and
    inspect the resulting ``position_reconciler`` and
    ``position_reconciler_scheduler`` attributes.
    """
    pm = (
        position_manager
        if position_manager is not None
        else MagicMock(name="position_manager")
    )
    pf = (
        portfolio_manager
        if portfolio_manager is not None
        else MagicMock(name="portfolio_manager")
    )

    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())

    runner.config = MagicMock()
    runner.config.market_collector = MagicMock()
    runner.config.market_collector.rediscover_interval_sec = 300
    runner.config.position_manager = MagicMock()
    runner.config.position_monitor = MagicMock()
    runner.config.execution = MagicMock()
    runner.config.execution.dry_run = dry_run
    runner.config.trade_manager = MagicMock()
    runner.config.binance = MagicMock()
    runner.config.database = MagicMock()
    runner.config.redis = MagicMock()
    runner.config.strategies = {}
    # Position reconciler config
    runner.config.position_reconciler = MagicMock()
    runner.config.position_reconciler.enabled = True
    runner.config.position_reconciler.interval_sec = 300
    runner.config.position_reconciler.quantity_tolerance_pct = 0.001
    runner.config.position_reconciler.alert_cooldown_sec = 300

    runner.db = MagicMock()
    runner.redis = MagicMock()
    runner.exchange_client = MagicMock()
    runner.exchange_ws_client = MagicMock()
    # T-025: scheduler is a real ``Scheduler`` instance with a
    # mocked inner ``AsyncIOScheduler``.
    from src.services.scheduler_service import SchedulerService as Scheduler

    runner.scheduler = Scheduler()
    runner.scheduler._aps = MagicMock()
    runner.scheduler.mark_jobs_ready()
    runner.process_pool = MagicMock()
    runner.market_collector_service = MagicMock()
    runner.event_bus_service = MagicMock()
    runner._market_tick_listeners = []
    runner.publisher = None

    # Return a factory that captures the kwargs of the constructed job.
    captured: dict = {}
    captured_job: list = []

    def fake_job_factory(*args, **kwargs):
        captured.update(kwargs)
        job = MagicMock()
        job.config = MagicMock()
        captured_job.append(job)
        return job

    pm_factory = patch("src.runner.init_position_manager", MagicMock(return_value=pm))
    pf_factory = patch("src.runner.PortfolioManager", MagicMock(return_value=pf))
    job_factory = patch(
        "src.runner.PositionReconcilerJob", side_effect=fake_job_factory
    )

    return (
        runner,
        pm,
        pf,
        captured,
        captured_job,
        (
            pm_factory,
            pf_factory,
            job_factory,
        ),
    )


def test_runner_wires_position_manager_not_portfolio_manager_to_reconciler():
    """ADR-004 § Decision 2: the reconciler must receive ``BasePositionManager``.

    The factory must receive the *position_manager* (which is the
    ``BasePositionManager``-shaped object the runner instantiated)
    and **not** the portfolio_manager.
    """
    runner, pm, pf, captured, captured_job, factories = _build_runner_with_mocks()

    pm_factory, pf_factory, job_factory = factories
    with (
        pm_factory,
        pf_factory,
        job_factory,
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.PositionWatcherService", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.TradingService", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
        patch.object(runner, "_register_market_tick_listeners", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    assert "position_manager" in captured, (
        "Runner._setup() did not pass position_manager to "
        "PositionReconcilerJob (ADR-004 § Decision 2)"
    )
    assert captured["position_manager"] is pm, (
        "PositionReconcilerJob was passed the wrong object as "
        "position_manager; expected the BasePositionManager-shaped object "
        "but got something else. See ADR-004 § Decision 2."
    )
    assert captured["position_manager"] is not pf, (
        "PositionReconcilerJob was passed the PortfolioManager. "
        "This violates ADR-004 § Decision 2 — the reconciler must read "
        "via BasePositionManager, not PortfolioManager."
    )
    assert "exchange_client" in captured
    assert "position_manager" in captured
    assert captured["position_manager"] is pm
    assert "exchange_client" in captured
    assert "config" in captured


def test_runner_assigns_position_reconciler_attributes():
    """After ``_setup``, the reconciler attribute is populated.

    T-025: the runner no longer holds a separate
    ``position_reconciler_scheduler`` wrapper; the
    ``PositionReconcilerJob`` is registered with the unified
    ``Scheduler`` instead.
    """
    runner, pm, pf, captured, captured_job, factories = _build_runner_with_mocks()
    pm_factory, pf_factory, job_factory = factories
    with (
        pm_factory,
        pf_factory,
        job_factory,
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.PositionWatcherService", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.TradingService", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
        patch.object(runner, "_register_market_tick_listeners", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    # The captured factory output is registered with the Scheduler
    # (the job is the test's MagicMock stand-in, not a real
    # PositionReconcilerJob — that's why we don't use isinstance).
    assert len(captured_job) == 1
    assert captured["position_manager"] is pm
    assert captured_job[0] in runner.scheduler.jobs


def test_runner_schedule_starts_unified_scheduler():
    """``_schedule()`` must start the unified :class:`SchedulerService`.

    T-025: the per-job ``PositionReconcilerScheduler`` wrapper is
    gone. ``await scheduler_service.start()`` runs the service lifecycle,
    which calls ``start_engine()`` and starts the inner ``AsyncIOScheduler``.
    """
    runner, _, _, _, _, _ = _build_runner_with_mocks()

    with (
        patch.object(runner, "_setup", AsyncMock()),
        patch.object(runner, "_bootstrap", AsyncMock()),
    ):
        import asyncio

        asyncio.run(runner._schedule())

    runner.scheduler._aps.start.assert_called_once()


# ---------------------------------------------------------------------------
# T-039d: ``PositionReconcilerJob`` is not registered in dry-run.
#
# The operator's in-session pivot superseded ADR-015 § D4: instead of
# constructing the job with a ``dry_run`` flag and gating alert
# publishing, the runner simply does not construct the job at all when
# ``self.config.execution.dry_run`` is True. This saves the per-tick
# ``account_info`` Binance API weight (the diff is always empty during
# dry-run, so the job has no operational value).
# ---------------------------------------------------------------------------


def test_runner_does_not_register_reconciler_in_dry_run():
    """``_setup`` must not construct or register the reconciler in dry-run.

    With ``runner.config.execution.dry_run = True`` the
    ``PositionReconcilerJob`` factory must not be called, the
    ``runner.scheduler.jobs`` list must not contain a reconciler.
    """
    runner, pm, pf, captured, captured_job, factories = _build_runner_with_mocks(
        dry_run=True
    )
    pm_factory, pf_factory, job_factory = factories
    with (
        pm_factory,
        pf_factory,
        job_factory,
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.PositionWatcherService", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.TradingService", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
        patch.object(runner, "_register_market_tick_listeners", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    assert captured_job == [], (
        "PositionReconcilerJob factory was called in dry-run; "
        "the runner must not construct the job when "
        "self.config.execution.dry_run is True (T-039d)."
    )
    assert all(
        getattr(j, "job_id", None) != "position_reconciler"
        for j in runner.scheduler.jobs
    ), "scheduler.jobs still contains a position_reconciler entry in dry-run"


def test_runner_registers_reconciler_when_dry_run_false():
    """Regression: ``dry_run=False`` registers the reconciler as before."""
    runner, pm, pf, captured, captured_job, factories = _build_runner_with_mocks(
        dry_run=False
    )
    pm_factory, pf_factory, job_factory = factories
    with (
        pm_factory,
        pf_factory,
        job_factory,
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.PositionWatcherService", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.TradingService", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
        patch.object(runner, "_register_market_tick_listeners", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    assert len(captured_job) == 1
    assert captured_job[0] in runner.scheduler.jobs
