"""Unit tests for ``Scheduler`` (ADR-008 § Decision 2).

Covers:
- ``start()`` registers every ``enabled`` job on the inner
  ``AsyncIOScheduler`` with the expected id, trigger, seconds, and
  ``replace_existing=True``.
- ``start()`` is idempotent: a second call is a no-op.
- ``start()`` short-circuits on ``job.enabled is False``.
- ``start()`` rejects jobs with invalid ``interval_sec`` (``<= 0`` or
  non-numeric).
- ``add_job`` is idempotent by ``job_id`` and does not re-register.
- ``add_job`` after ``start()`` does not register the new job.
- ``remove_job`` is idempotent (swallows ``JobLookupError``).
- ``stop()`` calls ``apscheduler.shutdown(wait=False)`` exactly once
  and is a no-op on a never-started scheduler.
- The inner ``AsyncIOScheduler`` is a real instance and the
  ``Scheduler`` owns it privately.

Implementation note: ``AsyncIOScheduler.start()`` requires a running
event loop, which is awkward in a unit test. The unit tests inject a
``MagicMock`` as the ``apscheduler`` kwarg so we never touch a real
``AsyncIOScheduler``. The integration test
``tests/integration/test_position_reconciler_integration.py`` uses
the real ``AsyncIOScheduler`` (it already runs under an event loop).
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from src.jobs.base import BaseJob, JobState
from src.services.scheduler_service import Scheduler, SchedulerService

# ----------------------------------------------------------------------
# Test doubles
# ----------------------------------------------------------------------


def _make_job(
    job_id: str = "test",
    interval_sec: float = 60.0,
    enabled: bool = True,
) -> BaseJob:
    """Build a minimal ``BaseJob`` subclass for tests."""

    class _Job(BaseJob):
        def __init__(self, jid: str, secs: float, en: bool) -> None:
            super().__init__()
            self._job_id = jid
            self._interval_sec = secs
            self._enabled = en

        @property
        def job_id(self) -> str:
            return self._job_id

        @property
        def interval_sec(self) -> float:
            return self._interval_sec

        @property
        def enabled(self) -> bool:
            return self._enabled

        async def run(self) -> None:
            return None

    return _Job(job_id, interval_sec, enabled)


# ----------------------------------------------------------------------
# 1. Construction
# ----------------------------------------------------------------------


def test_scheduler_builds_default_apscheduler_when_none_passed():
    """``Scheduler()`` builds its own ``AsyncIOScheduler``."""
    sched = Scheduler()
    assert isinstance(sched._aps, AsyncIOScheduler)
    assert sched._engine_started is False
    assert sched.jobs == []


def test_scheduler_accepts_external_apscheduler_for_tests():
    """``Scheduler(apscheduler=aps)`` uses the provided instance."""
    external = AsyncIOScheduler()
    sched = Scheduler(apscheduler=external)
    assert sched._aps is external


def test_scheduler_accepts_initial_jobs_at_construction():
    """``Scheduler(jobs=[...])`` stores the initial job list."""
    jobs = [_make_job("a"), _make_job("b")]
    sched = Scheduler(jobs=jobs)
    assert sched.jobs == jobs
    assert {j.job_id for j in sched.jobs} == {"a", "b"}


# ----------------------------------------------------------------------
# 2. start() — registration
# ----------------------------------------------------------------------


def test_start_registers_every_enabled_job_with_expected_args():
    """``start()`` adds an interval job per enabled BaseJob."""
    sched = Scheduler(
        jobs=[_make_job("collector", 300.0), _make_job("reconciler", 60.0)],
        apscheduler=MagicMock(),
    )
    sched.start_engine()
    assert sched._engine_started is True
    # Two jobs registered.
    assert sched._aps.add_job.call_count == 2
    calls = sched._aps.add_job.call_args_list
    # First call args
    assert calls[0][1]["trigger"] == "interval"
    assert calls[0][1]["seconds"] == 300.0
    assert calls[0][1]["id"] == "collector"
    assert calls[0][1]["replace_existing"] is True
    # Second call args
    assert calls[1][1]["seconds"] == 60.0
    assert calls[1][1]["id"] == "reconciler"


def test_start_skips_disabled_jobs():
    """Jobs with ``enabled=False`` are not registered with APScheduler."""
    sched = Scheduler(
        jobs=[_make_job("on", 60.0), _make_job("off", 60.0, enabled=False)],
        apscheduler=MagicMock(),
    )
    sched.start_engine()
    registered_ids = [c[1]["id"] for c in sched._aps.add_job.call_args_list]
    assert "on" in registered_ids
    assert "off" not in registered_ids


def test_start_rejects_invalid_interval_sec():
    """``interval_sec`` must be a positive number."""
    sched = Scheduler(
        jobs=[_make_job("bad", interval_sec=0.0)], apscheduler=MagicMock()
    )
    with pytest.raises(ValueError, match="invalid interval_sec"):
        sched.start_engine()
    sched = Scheduler(
        jobs=[_make_job("bad", interval_sec=-1.0)], apscheduler=MagicMock()
    )
    with pytest.raises(ValueError, match="invalid interval_sec"):
        sched.start_engine()


def test_start_is_idempotent():
    """A second ``start()`` call is a no-op (does not re-register jobs)."""
    sched = Scheduler(jobs=[_make_job("once", 60.0)], apscheduler=MagicMock())
    sched.start_engine()
    sched.start_engine()
    assert sched._aps.add_job.call_count == 1
    assert sched._aps.start.call_count == 1


# ----------------------------------------------------------------------
# 3. add_job / remove_job / stop
# ----------------------------------------------------------------------


def test_add_job_is_idempotent_by_job_id():
    """Adding a job with the same id twice does not duplicate it."""
    sched = Scheduler()
    sched.register(_make_job("x", 60.0))
    sched.register(_make_job("x", 120.0))
    assert [j.job_id for j in sched.jobs] == ["x"]
    assert sched.jobs[0].interval_sec == 60.0  # first wins


def test_add_job_after_start_registers_immediately():
    """``add_job`` after ``start()`` registers the job immediately."""
    sched = Scheduler(jobs=[_make_job("a", 60.0)], apscheduler=MagicMock())
    sched.start_engine()
    sched.add_job(_make_job("b", 60.0))
    registered_ids = [c[1]["id"] for c in sched._aps.add_job.call_args_list]
    assert "a" in registered_ids
    assert "b" in registered_ids
    assert {j.job_id for j in sched.jobs} == {"a", "b"}


def test_remove_job_swallows_joblookuperror():
    """``remove_job`` on a non-existent id is a no-op."""
    sched = Scheduler(apscheduler=MagicMock())
    sched.remove_job("nonexistent")  # should not raise
    sched._aps.remove_job.assert_called_once_with("nonexistent")


def test_remove_job_propagates_unexpected_errors():
    """``remove_job`` only swallows ``JobLookupError``."""
    sched = Scheduler(apscheduler=MagicMock())
    sched._aps.remove_job.side_effect = RuntimeError("boom")
    with pytest.raises(RuntimeError, match="boom"):
        sched.remove_job("x")


def test_stop_calls_shutdown_when_started():
    """``stop()`` calls ``apscheduler.shutdown(wait=False)``."""
    sched = Scheduler(jobs=[_make_job("a", 60.0)], apscheduler=MagicMock())
    sched.start_engine()
    sched.stop_engine()
    sched._aps.shutdown.assert_called_once_with(wait=False)
    assert sched._engine_started is False


def test_stop_is_noop_when_not_started():
    """``stop()`` on a never-started scheduler does not call shutdown."""
    sched = Scheduler(apscheduler=MagicMock())
    sched.stop_engine()
    sched._aps.shutdown.assert_not_called()


def test_stop_can_be_called_twice_without_error():
    """``stop()`` is idempotent — second call is a no-op."""
    sched = Scheduler(jobs=[_make_job("a", 60.0)], apscheduler=MagicMock())
    sched.start_engine()
    sched.stop_engine()
    sched.stop_engine()  # must not raise
    sched._aps.shutdown.assert_called_once()


# ----------------------------------------------------------------------
# 4. setup() / teardown() hooks
# ----------------------------------------------------------------------


def test_start_calls_setup_on_each_job():
    """``Scheduler.start()`` invokes ``job.setup()`` for every enabled job."""

    setup_called: list[str] = []

    class _HookedJob(BaseJob):
        def __init__(self) -> None:
            super().__init__()
            self._job_id = "hooked"
            self._interval_sec = 60.0

        @property
        def job_id(self) -> str:
            return self._job_id

        @property
        def interval_sec(self) -> float:
            return self._interval_sec

        async def run(self) -> None:
            return None

        def setup(self) -> None:
            setup_called.append(self.job_id)

    sched = Scheduler(jobs=[_HookedJob()], apscheduler=MagicMock())
    sched.start_engine()
    assert setup_called == ["hooked"]


# ----------------------------------------------------------------------
# 6. Introspection — started / get_job_status / last-run tracking
# ----------------------------------------------------------------------


def test_started_property_reflects_lifecycle():
    """``started`` is False before start and True after start."""
    sched = Scheduler(jobs=[_make_job("a", 60.0)], apscheduler=MagicMock())
    assert sched.started is False
    sched.start_engine()
    assert sched.started is True
    sched.stop_engine()
    assert sched.started is False


def test_get_job_status_returns_expected_fields():
    """``get_job_status()`` surfaces interval, enabled, registration, and times."""
    from datetime import datetime, timezone

    next_run = datetime(2026, 6, 13, 12, 0, 0, tzinfo=timezone.utc)
    aps_job = MagicMock()
    aps_job.next_run_time = next_run

    def _get_job(job_id: str):
        return aps_job if job_id == "enabled_job" else None

    aps = MagicMock()
    aps.get_job.side_effect = _get_job

    jobs = [
        _make_job("enabled_job", 300.0),
        _make_job("disabled_job", 900.0, enabled=False),
    ]
    sched = Scheduler(jobs=jobs, apscheduler=aps)
    sched.start_engine()
    statuses = sched.get_job_status()

    assert len(statuses) == 2
    enabled_status = statuses[0]
    assert enabled_status.job_id == "enabled_job"
    assert enabled_status.interval_sec == 300.0
    assert enabled_status.enabled is True
    assert enabled_status.registered is True
    assert enabled_status.next_run_time == next_run
    assert enabled_status.last_run_at is None

    disabled_status = statuses[1]
    assert disabled_status.job_id == "disabled_job"
    assert disabled_status.enabled is False
    # Disabled jobs are not registered with APScheduler.
    assert disabled_status.registered is False
    assert disabled_status.next_run_time is None


def test_get_job_status_marks_unregistered_when_job_missing_from_aps():
    """If APScheduler does not know the job id, registered is False."""
    aps = MagicMock()
    aps.get_job.return_value = None
    sched = Scheduler(jobs=[_make_job("orphan", 60.0)], apscheduler=aps)
    sched.start_engine()
    status = sched.get_job_status()[0]
    assert status.registered is False
    assert status.next_run_time is None


def test_event_listener_updates_next_run_without_recording_last_run():
    """Firing the APScheduler executed listener refreshes next-run cache."""
    job = _make_job("a", 60.0)
    sched = Scheduler(jobs=[job], apscheduler=MagicMock())
    sched.start_engine()

    listener = sched._aps.add_listener.call_args[0][0]
    event = MagicMock()
    event.job_id = "a"
    listener(event)

    assert job.last_run_at is None

    status = sched.get_job_status()[0]
    assert status.last_run_at is None


def test_stop_clears_next_run_and_removes_listener():
    """``stop()`` removes the event listener and clears next-run cache."""
    import asyncio

    class _RanJob(BaseJob):
        def __init__(self) -> None:
            super().__init__()
            self._job_id = "a"
            self._interval_sec = 60.0

        @property
        def job_id(self) -> str:
            return self._job_id

        @property
        def interval_sec(self) -> float:
            return self._interval_sec

        async def run(self) -> None:
            return None

    job = _RanJob()
    sched = Scheduler(jobs=[job], apscheduler=MagicMock())
    sched.start_engine()
    listener = sched._aps.add_listener.call_args[0][0]
    asyncio.run(job.tick())
    assert job.last_run_at is not None

    sched.stop_engine()
    assert job.next_run_at is None
    sched._aps.remove_listener.assert_called_once_with(listener)


# ----------------------------------------------------------------------
# 7. Privacy — no public access to the inner APScheduler
# ----------------------------------------------------------------------


def test_inner_apscheduler_is_not_exposed_publicly():
    """The inner ``AsyncIOScheduler`` has no public accessor.

    This is the ADR-008 D2 invariant: only ``Scheduler`` writes to it.
    A grep for ``sched.aps`` / ``sched._aps`` in production code must
    return only ``src/services/scheduler_service.py`` matches.
    """
    sched = Scheduler()
    # The attribute exists for internal use but is conventionally
    # ``_aps`` (private). The test asserts the name and the lack of
    # a public ``apscheduler`` / ``aps`` property.
    assert hasattr(sched, "_aps")
    public_attrs = {a for a in dir(sched) if not a.startswith("_")}
    assert "apscheduler" not in public_attrs
    assert "aps" not in public_attrs


# ----------------------------------------------------------------------
# 8. Per-job pause / resume / immediate run (T-027)
# ----------------------------------------------------------------------


def test_pause_job_before_start_skips_registration():
    """A job paused before start() is not registered with APScheduler."""
    sched = Scheduler(
        jobs=[_make_job("a", 60.0)],
        apscheduler=MagicMock(),
    )
    sched.pause_job("a")
    sched.start_engine()
    registered_ids = [c[1]["id"] for c in sched._aps.add_job.call_args_list]
    assert "a" not in registered_ids


def test_resume_job_after_start_registers_paused_job():
    """resume_job registers a paused job once the scheduler is started."""
    aps = MagicMock()
    aps.get_job.return_value = None
    sched = Scheduler(
        jobs=[_make_job("a", 60.0)],
        apscheduler=aps,
    )
    sched.pause_job("a")
    sched.start_engine()
    assert sched._aps.add_job.call_count == 0

    sched.resume_job("a")
    assert sched._aps.add_job.call_count == 1
    assert sched._aps.add_job.call_args[1]["id"] == "a"
    sched._aps.resume_job.assert_not_called()


def test_resume_job_resumes_already_registered_job():
    """resume_job re-adds the APScheduler trigger after pause removed it."""
    sched = Scheduler(
        jobs=[_make_job("a", 60.0)],
        apscheduler=MagicMock(),
    )
    sched.start_engine()
    sched.pause_job("a")
    sched._aps.remove_job.assert_called_once_with("a")

    sched.resume_job("a")
    assert sched._aps.add_job.call_count == 2
    sched._aps.resume_job.assert_not_called()


def test_add_job_after_start_registers_when_not_paused():
    """add_job after start() registers the job immediately if enabled."""
    sched = Scheduler(jobs=[_make_job("a", 60.0)], apscheduler=MagicMock())
    sched.start_engine()
    sched.add_job(_make_job("b", 120.0))
    registered_ids = [c[1]["id"] for c in sched._aps.add_job.call_args_list]
    assert registered_ids == ["a", "b"]


def test_add_job_after_start_does_not_register_paused_job():
    """add_job after start() does not register a job that is paused."""
    sched = Scheduler(jobs=[_make_job("a", 60.0)], apscheduler=MagicMock())
    sched.start_engine()
    sched.pause_job("b")
    sched.add_job(_make_job("b", 120.0))
    registered_ids = [c[1]["id"] for c in sched._aps.add_job.call_args_list]
    assert registered_ids == ["a"]


def test_pause_job_and_resume_job_are_idempotent():
    """Calling pause/resume multiple times is safe."""
    sched = Scheduler(jobs=[_make_job("a", 60.0)], apscheduler=MagicMock())
    sched.start_engine()
    sched.pause_job("a")
    sched.pause_job("a")
    sched.resume_job("a")
    sched.resume_job("a")
    sched._aps.remove_job.assert_called_once_with("a")
    assert sched._aps.add_job.call_count == 2


@pytest.mark.asyncio
async def test_run_job_now_runs_job_and_resets_next_run_time():
    """run_job_now executes the job and pushes the next run forward."""
    from datetime import datetime, timezone

    class _ImmediateJob(BaseJob):
        def __init__(self) -> None:
            super().__init__()
            self._job_id = "immediate"
            self._interval_sec = 60.0
            self.ran = False

        @property
        def job_id(self) -> str:
            return self._job_id

        @property
        def interval_sec(self) -> float:
            return self._interval_sec

        async def run(self) -> None:
            self.ran = True

    job = _ImmediateJob()
    aps = MagicMock()
    aps.get_job.return_value = MagicMock()
    sched = Scheduler(jobs=[job], apscheduler=aps)
    sched.start_engine()

    before = datetime.now(timezone.utc)
    task = sched.run_job_now("immediate")
    await task
    after = datetime.now(timezone.utc)

    assert job.ran is True
    aps.modify_job.assert_called_once()
    call_args = aps.modify_job.call_args
    assert call_args[0][0] == "immediate"
    next_run = call_args[1]["next_run_time"]
    assert before + timedelta(seconds=59) < next_run < after + timedelta(seconds=61)


@pytest.mark.asyncio
async def test_run_job_now_does_not_reset_when_job_not_registered():
    """Counter reset is a no-op when the job is absent from APScheduler."""

    class _ImmediateJob(BaseJob):
        def __init__(self) -> None:
            super().__init__()
            self._job_id = "immediate"
            self._interval_sec = 60.0

        @property
        def job_id(self) -> str:
            return self._job_id

        @property
        def interval_sec(self) -> float:
            return self._interval_sec

        async def run(self) -> None:
            pass

    aps = MagicMock()
    aps.get_job.return_value = None
    sched = Scheduler(jobs=[_ImmediateJob()], apscheduler=aps)
    sched.start_engine()

    task = sched.run_job_now("immediate")
    await task

    aps.modify_job.assert_not_called()


def test_run_job_now_raises_for_unknown_job():
    """run_job_now raises KeyError when the job id is not configured."""
    sched = Scheduler(apscheduler=MagicMock())
    with pytest.raises(KeyError, match="no job with id 'missing'"):
        sched.run_job_now("missing")


def test_pause_job_swallows_joblookuperror():
    """pause_job is idempotent when APScheduler does not know the job."""
    aps = MagicMock()
    from apscheduler.jobstores.base import JobLookupError

    aps.remove_job.side_effect = JobLookupError("missing")
    sched = Scheduler(jobs=[_make_job("a", 60.0)], apscheduler=aps)
    sched.start_engine()
    sched.pause_job("a")  # must not raise


def test_get_job_status_reflects_paused_state():
    """A paused job is reported with state=PAUSED and no APScheduler trigger."""
    job = _make_job("a", 60.0)
    sched = Scheduler(jobs=[job], apscheduler=MagicMock())
    sched.start_engine()
    sched.pause_job("a")
    status = sched.get_job_status()[0]
    assert status.state == JobState.PAUSED
    assert status.is_paused is True
    assert job.is_paused is True
    assert status.registered is False


# ----------------------------------------------------------------------
# Process pool ownership
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_stop_shuts_down_process_pool():
    """``on_stop`` shuts down the shared process pool after the engine."""
    pool = MagicMock()
    sched = SchedulerService(apscheduler=MagicMock(), process_pool=pool)
    sched.mark_jobs_ready()
    await sched.on_start()
    await sched.on_stop()
    pool.shutdown.assert_called_once_with(wait=True)
    assert sched._process_pool is None


def test_process_pool_lazy_create():
    """``process_pool`` creates an executor on first access when none injected."""
    fake_pool = MagicMock()
    with pytest.MonkeyPatch.context() as mp:
        ctor = MagicMock(return_value=fake_pool)
        mp.setattr(
            "src.services.scheduler_service.ProcessPoolExecutor",
            ctor,
        )
        sched = SchedulerService(apscheduler=MagicMock())
        assert sched._process_pool is None
        assert sched.process_pool is fake_pool
        assert sched.process_pool is fake_pool  # idempotent
        kwargs = ctor.call_args.kwargs
        assert kwargs.get("mp_context") is not None
        assert kwargs["mp_context"].get_start_method() == "spawn"


def test_reset_process_pool_replaces_broken_executor():
    """``reset_process_pool`` shuts down the old pool and creates a fresh one."""
    old_pool = MagicMock()
    new_pool = MagicMock()
    with pytest.MonkeyPatch.context() as mp:
        ctor = MagicMock(return_value=new_pool)
        mp.setattr(
            "src.services.scheduler_service.ProcessPoolExecutor",
            ctor,
        )
        sched = SchedulerService(apscheduler=MagicMock(), process_pool=old_pool)
        assert sched.reset_process_pool() is new_pool
        old_pool.shutdown.assert_called_once_with(wait=False)
        assert sched._process_pool is new_pool


@pytest.mark.asyncio
async def test_run_in_process_pool_retries_after_broken_pool(mocker):
    """BrokenProcessPool → reset → one successful retry."""
    from concurrent.futures.process import BrokenProcessPool

    broken = MagicMock()
    healthy = MagicMock()
    sched = SchedulerService(apscheduler=MagicMock(), process_pool=broken)
    reset = mocker.patch.object(sched, "reset_process_pool", return_value=healthy)

    loop = MagicMock()
    loop.run_in_executor = AsyncMock(side_effect=[BrokenProcessPool(), "ok"])
    mocker.patch(
        "src.services.scheduler_service.asyncio.get_running_loop",
        return_value=loop,
    )

    def _fn(x: int) -> str:
        return f"v{x}"

    assert await sched.run_in_process_pool(_fn, 1) == "ok"
    reset.assert_called_once()
    assert loop.run_in_executor.await_count == 2
    assert loop.run_in_executor.await_args_list[0].args[0] is broken
    assert loop.run_in_executor.await_args_list[1].args[0] is healthy


@pytest.mark.asyncio
async def test_run_in_process_pool_happy_path(mocker):
    """Successful submit does not recreate the pool."""
    pool = MagicMock()
    sched = SchedulerService(apscheduler=MagicMock(), process_pool=pool)
    reset = mocker.patch.object(sched, "reset_process_pool")

    loop = MagicMock()
    loop.run_in_executor = AsyncMock(return_value=42)
    mocker.patch(
        "src.services.scheduler_service.asyncio.get_running_loop",
        return_value=loop,
    )

    assert await sched.run_in_process_pool(lambda: 42) == 42
    reset.assert_not_called()
    loop.run_in_executor.assert_awaited_once()


# ----------------------------------------------------------------------
# Cron / trading-session scheduling
# ----------------------------------------------------------------------


def _make_cron_job(job_id: str = "agent:test") -> BaseJob:
    class _CronJob(BaseJob):
        def __init__(self) -> None:
            super().__init__()
            self._job_id = job_id
            self._interval_sec = 86400.0
            self.ran = False
            self.set_cron_trigger(
                {
                    "day_of_week": "mon-fri",
                    "hour": 10,
                    "minute": 0,
                    "timezone": "America/New_York",
                }
            )

        @property
        def job_id(self) -> str:
            return self._job_id

        @property
        def interval_sec(self) -> float:
            return self._interval_sec

        async def run(self) -> None:
            self.ran = True

    return _CronJob()


def test_start_registers_cron_job_with_cron_trigger():
    """Session jobs register CronTrigger kwargs, not interval."""
    job = _make_cron_job()
    assert job.schedule_mode == "cron"
    aps = MagicMock()
    sched = Scheduler(jobs=[job], apscheduler=aps)
    sched.start_engine()
    aps.add_job.assert_called_once()
    kwargs = aps.add_job.call_args[1]
    assert kwargs["trigger"] == "cron"
    assert kwargs["day_of_week"] == "mon-fri"
    assert kwargs["hour"] == 10
    assert kwargs["minute"] == 0
    assert kwargs["timezone"] == "America/New_York"
    assert "seconds" not in kwargs


def test_resume_job_re_registers_cron_not_interval():
    """Resume outside hours must re-add cron (not interval from now)."""
    job = _make_cron_job()
    job.pause()
    aps = MagicMock()
    sched = Scheduler(jobs=[job], apscheduler=aps)
    sched.start_engine()
    aps.reset_mock()
    sched.resume_job(job.job_id)
    aps.add_job.assert_called_once()
    kwargs = aps.add_job.call_args[1]
    assert kwargs["trigger"] == "cron"
    assert kwargs["hour"] == 10


@pytest.mark.asyncio
async def test_run_job_now_does_not_interval_reset_cron_job():
    """run_job_now must not rewrite cron next_run as now + interval."""
    job = _make_cron_job()
    aps = MagicMock()
    aps_job = MagicMock()
    aps_job.next_run_time = None
    aps.get_job.return_value = aps_job
    sched = Scheduler(jobs=[job], apscheduler=aps)
    sched.start_engine()
    aps.reset_mock()
    aps.get_job.return_value = aps_job

    task = sched.run_job_now(job.job_id)
    await task

    assert job.ran is True
    aps.modify_job.assert_not_called()


def test_cron_trigger_next_fire_monday_after_saturday():
    """Calendar cron next fire after Saturday is Monday agent_run slot."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from apscheduler.triggers.cron import CronTrigger

    from src.utils.market_hours import TradingSessionConfig

    cfg = TradingSessionConfig(enabled=True)
    trigger = CronTrigger(**cfg.agent_cron_kwargs())
    saturday = datetime(2026, 9, 19, 20, 0, tzinfo=ZoneInfo("America/New_York"))
    nxt = trigger.get_next_fire_time(previous_fire_time=None, now=saturday)
    assert nxt is not None
    local = nxt.astimezone(ZoneInfo("America/New_York"))
    assert local.weekday() == 0
    assert local.hour == 10
    assert local.minute == 0
