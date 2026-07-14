"""Regression tests for the Position Reconciler wiring in ``Runner``.

Catches the bug where the runner instantiates ``PositionReconcilerJob``
with the wrong position-read object. The correct read path is the
shared ``PositionCRUD`` (the reconciler must not be coupled to a
heavy service that re-fetches Binance state).
"""

from unittest.mock import AsyncMock, MagicMock, patch

from src.services.registry import ServiceRegistry


def _build_runner_with_mocks(position_crud=None, dry_run=False):
    """Build a Runner-shaped object with all heavy deps stubbed.

    The reconciler wiring is what we are testing, so we let the real
    ``_setup`` run (patching only the things it instantiates) and
    inspect the resulting ``position_reconciler`` and
    ``position_reconciler_scheduler`` attributes.
    """
    crud = (
        position_crud
        if position_crud is not None
        else MagicMock(name="position_crud")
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
    # T-025: scheduler is a real ``Scheduler`` instance with a
    # mocked inner ``AsyncIOScheduler``.
    from src.services.scheduler_service import SchedulerService as Scheduler

    runner.scheduler = Scheduler()
    runner.scheduler._aps = MagicMock()
    runner.scheduler.mark_jobs_ready()
    # Return a factory that captures the kwargs of the constructed job.
    captured: dict = {}
    captured_job: list = []

    def fake_job_factory(*args, **kwargs):
        captured.update(kwargs)
        job = MagicMock()
        job.config = MagicMock()
        captured_job.append(job)
        return job

    crud_factory = patch("src.runner.PositionCRUD", return_value=crud)
    job_factory = patch(
        "src.runner.PositionReconcilerJob", side_effect=fake_job_factory
    )

    return (
        runner,
        crud,
        captured,
        captured_job,
        (
            crud_factory,
            job_factory,
        ),
    )


def test_runner_wires_position_crud_to_reconciler():
    """The reconciler must receive the shared ``PositionCRUD``."""
    runner, crud, captured, captured_job, factories = _build_runner_with_mocks()

    crud_factory, job_factory = factories
    with (
        crud_factory,
        job_factory,
        patch("src.runner.PositionManagerService", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.TradingService", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    assert "position_crud" in captured, (
        "Runner._setup() did not pass position_crud to PositionReconcilerJob"
    )
    assert captured["position_crud"] is crud, (
        "PositionReconcilerJob was passed the wrong object as position_crud; "
        "expected the shared PositionCRUD."
    )
    assert "exchange_client" in captured
    assert "config" in captured


def test_runner_assigns_position_reconciler_attributes():
    """After ``_setup``, the reconciler attribute is populated.

    T-025: the runner no longer holds a separate
    ``position_reconciler_scheduler`` wrapper; the
    ``PositionReconcilerJob`` is registered with the unified
    ``Scheduler`` instead.
    """
    runner, crud, captured, captured_job, factories = _build_runner_with_mocks()
    crud_factory, job_factory = factories
    with (
        crud_factory,
        job_factory,
        patch("src.runner.PositionManagerService", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.TradingService", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    # The captured factory output is registered with the Scheduler
    # (the job is the test's MagicMock stand-in, not a real
    # PositionReconcilerJob — that's why we don't use isinstance).
    assert len(captured_job) == 1
    assert captured["position_crud"] is crud
    assert captured_job[0] in runner.scheduler.jobs


def test_runner_schedule_starts_unified_scheduler():
    """``_schedule()`` must start the unified :class:`SchedulerService`.

    T-025: the per-job ``PositionReconcilerScheduler`` wrapper is
    gone. ``await scheduler_service.start()`` runs the service lifecycle,
    which calls ``start_engine()`` and starts the inner ``AsyncIOScheduler``.
    """
    runner, _, _, _, _ = _build_runner_with_mocks()

    with (
        patch.object(runner, "_setup", AsyncMock()),
        patch.object(runner, "_bootstrap", AsyncMock()),
    ):
        import asyncio

        asyncio.run(runner._schedule())

    runner.scheduler._aps.start.assert_called_once()


# ---------------------------------------------------------------------------
# Dry-run: reconciler is registered but blocked via ``should_run``.
# ---------------------------------------------------------------------------


def test_runner_registers_reconciler_in_dry_run_with_gate():
    """``dry_run=True`` still registers the job; execution is gated."""
    runner, crud, captured, captured_job, factories = _build_runner_with_mocks(
        dry_run=True
    )
    crud_factory, job_factory = factories
    with (
        crud_factory,
        job_factory,
        patch("src.runner.PositionManagerService", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.TradingService", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    assert len(captured_job) == 1
    assert captured.get("dry_run") is True
    assert captured_job[0] in runner.scheduler.jobs


def test_runner_registers_reconciler_when_dry_run_false():
    """Regression: ``dry_run=False`` registers the reconciler as before."""
    runner, crud, captured, captured_job, factories = _build_runner_with_mocks(
        dry_run=False
    )
    crud_factory, job_factory = factories
    with (
        crud_factory,
        job_factory,
        patch("src.runner.PositionManagerService", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.PositionMonitorService", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.TradingService", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    assert len(captured_job) == 1
    assert captured.get("dry_run") is False
    assert captured_job[0] in runner.scheduler.jobs
