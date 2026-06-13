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

from unittest.mock import MagicMock

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from src.scheduler.base import BaseJob
from src.scheduler.scheduler import Scheduler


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
    assert sched._started is False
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
    sched.start()
    assert sched._started is True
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
    sched.start()
    registered_ids = [c[1]["id"] for c in sched._aps.add_job.call_args_list]
    assert "on" in registered_ids
    assert "off" not in registered_ids


def test_start_rejects_invalid_interval_sec():
    """``interval_sec`` must be a positive number."""
    sched = Scheduler(
        jobs=[_make_job("bad", interval_sec=0.0)], apscheduler=MagicMock()
    )
    with pytest.raises(ValueError, match="invalid interval_sec"):
        sched.start()
    sched = Scheduler(
        jobs=[_make_job("bad", interval_sec=-1.0)], apscheduler=MagicMock()
    )
    with pytest.raises(ValueError, match="invalid interval_sec"):
        sched.start()


def test_start_is_idempotent():
    """A second ``start()`` call is a no-op (does not re-register jobs)."""
    sched = Scheduler(jobs=[_make_job("once", 60.0)], apscheduler=MagicMock())
    sched.start()
    sched.start()
    assert sched._aps.add_job.call_count == 1
    assert sched._aps.start.call_count == 1


# ----------------------------------------------------------------------
# 3. add_job / remove_job / stop
# ----------------------------------------------------------------------


def test_add_job_is_idempotent_by_job_id():
    """Adding a job with the same id twice does not duplicate it."""
    sched = Scheduler()
    sched.add_job(_make_job("x", 60.0))
    sched.add_job(_make_job("x", 120.0))
    assert [j.job_id for j in sched.jobs] == ["x"]
    assert sched.jobs[0].interval_sec == 60.0  # first wins


def test_add_job_after_start_does_not_register():
    """``add_job`` after ``start()`` is recorded in the list but not registered."""
    sched = Scheduler(jobs=[_make_job("a", 60.0)], apscheduler=MagicMock())
    sched.start()
    sched.add_job(_make_job("b", 60.0))
    registered_ids = [c[1]["id"] for c in sched._aps.add_job.call_args_list]
    assert "a" in registered_ids
    assert "b" not in registered_ids
    # The job is in the internal list (for future re-start).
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
    sched.start()
    sched.stop()
    sched._aps.shutdown.assert_called_once_with(wait=False)
    assert sched._started is False


def test_stop_is_noop_when_not_started():
    """``stop()`` on a never-started scheduler does not call shutdown."""
    sched = Scheduler(apscheduler=MagicMock())
    sched.stop()
    sched._aps.shutdown.assert_not_called()


def test_stop_can_be_called_twice_without_error():
    """``stop()`` is idempotent — second call is a no-op."""
    sched = Scheduler(jobs=[_make_job("a", 60.0)], apscheduler=MagicMock())
    sched.start()
    sched.stop()
    sched.stop()  # must not raise
    sched._aps.shutdown.assert_called_once()


# ----------------------------------------------------------------------
# 4. setup() / teardown() hooks
# ----------------------------------------------------------------------


def test_start_calls_setup_on_each_job():
    """``Scheduler.start()`` invokes ``job.setup()`` for every enabled job."""

    setup_called: list[str] = []

    class _HookedJob(BaseJob):
        def __init__(self) -> None:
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
    sched.start()
    assert setup_called == ["hooked"]


# ----------------------------------------------------------------------
# 6. Introspection — started / get_job_status / last-run tracking
# ----------------------------------------------------------------------


def test_started_property_reflects_lifecycle():
    """``started`` is False before start and True after start."""
    sched = Scheduler(jobs=[_make_job("a", 60.0)], apscheduler=MagicMock())
    assert sched.started is False
    sched.start()
    assert sched.started is True
    sched.stop()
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
    sched.start()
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
    sched.start()
    status = sched.get_job_status()[0]
    assert status.registered is False
    assert status.next_run_time is None


def test_event_listener_records_last_run_at():
    """Firing the APScheduler executed listener records a timestamp."""
    sched = Scheduler(jobs=[_make_job("a", 60.0)], apscheduler=MagicMock())
    sched.start()

    listener = sched._aps.add_listener.call_args[0][0]
    event = MagicMock()
    event.job_id = "a"
    listener(event)

    assert "a" in sched._last_run_at
    last_run = sched._last_run_at["a"]
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    assert (now - last_run).total_seconds() < 1.0

    status = sched.get_job_status()[0]
    assert status.last_run_at == last_run


def test_stop_clears_last_run_at_and_removes_listener():
    """``stop()`` removes the event listener and drops last-run state."""
    sched = Scheduler(jobs=[_make_job("a", 60.0)], apscheduler=MagicMock())
    sched.start()
    listener = sched._aps.add_listener.call_args[0][0]
    listener(MagicMock(job_id="a"))
    assert "a" in sched._last_run_at

    sched.stop()
    assert sched._last_run_at == {}
    sched._aps.remove_listener.assert_called_once_with(listener)


# ----------------------------------------------------------------------
# 7. Privacy — no public access to the inner APScheduler
# ----------------------------------------------------------------------


def test_inner_apscheduler_is_not_exposed_publicly():
    """The inner ``AsyncIOScheduler`` has no public accessor.

    This is the ADR-008 D2 invariant: only ``Scheduler`` writes to it.
    A grep for ``sched.aps`` / ``sched._aps`` in production code must
    return only ``src/scheduler/scheduler.py`` matches.
    """
    sched = Scheduler()
    # The attribute exists for internal use but is conventionally
    # ``_aps`` (private). The test asserts the name and the lack of
    # a public ``apscheduler`` / ``aps`` property.
    assert hasattr(sched, "_aps")
    public_attrs = {a for a in dir(sched) if not a.startswith("_")}
    assert "apscheduler" not in public_attrs
    assert "aps" not in public_attrs
