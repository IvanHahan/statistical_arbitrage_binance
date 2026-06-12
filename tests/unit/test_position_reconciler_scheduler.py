"""Unit tests for ``PositionReconcilerScheduler``.

Covers:
- ``start()`` adds a job with the expected id, trigger, and interval.
- ``start()`` is a no-op when ``config.enabled=False``.
- ``start()`` is idempotent (``replace_existing=True``).
- ``stop()`` removes the job and is itself idempotent.
- The scheduler registers ``job.check`` (not ``job.run`` or a wrapper).
"""

from unittest.mock import AsyncMock, MagicMock

from src.position_reconciler.config import PositionReconcilerConfig
from src.position_reconciler.job import PositionReconcilerJob
from src.position_reconciler.scheduler import PositionReconcilerScheduler
from src.streams.publisher import BasePublisher


def _make_scheduler(enabled: bool = True, interval_sec: int = 300):
    aps = MagicMock()
    aps.add_job = MagicMock(return_value=MagicMock(name="aps_job"))

    pm = MagicMock()
    pm.get_all_active_positions = MagicMock()
    exchange = MagicMock()
    publisher = MagicMock(spec=BasePublisher)
    publisher.publish = AsyncMock(return_value="x")

    job = PositionReconcilerJob(
        position_manager=pm,
        exchange_client=exchange,
        config=PositionReconcilerConfig(),
        publisher=publisher,
    )
    cfg = PositionReconcilerConfig(enabled=enabled, interval_sec=interval_sec)
    sched = PositionReconcilerScheduler(scheduler=aps, job=job, config=cfg)
    return sched, aps, job, cfg


def test_start_registers_interval_job():
    """``start()`` must register an interval job on the shared APScheduler."""
    sched, aps, job, cfg = _make_scheduler(enabled=True, interval_sec=300)
    sched.start()
    aps.add_job.assert_called_once()
    call = aps.add_job.call_args
    assert call[0][0] == job.check
    assert call[1]["trigger"] == "interval"
    assert call[1]["seconds"] == 300
    assert call[1]["id"] == "position_reconciler"
    assert call[1]["replace_existing"] is True


def test_start_uses_configured_interval():
    """The interval value flows from the config to APScheduler."""
    sched, aps, _, _ = _make_scheduler(enabled=True, interval_sec=120)
    sched.start()
    assert aps.add_job.call_args[1]["seconds"] == 120


def test_start_disabled_is_no_op():
    """``config.enabled=False`` short-circuits scheduling."""
    sched, aps, _, _ = _make_scheduler(enabled=False)
    result = sched.start()
    aps.add_job.assert_not_called()
    assert result is None


def test_start_is_idempotent():
    """Two ``start()`` calls in a row do not error; second call is a no-op."""
    sched, aps, _, _ = _make_scheduler()
    sched.start()
    sched.start()  # must not raise; replace_existing=True handles it
    assert aps.add_job.call_count == 2
    assert aps.add_job.call_args_list[0][1]["id"] == "position_reconciler"
    assert aps.add_job.call_args_list[1][1]["id"] == "position_reconciler"


def test_stop_removes_job():
    """``stop()`` calls ``remove_job`` with the expected id."""
    sched, aps, _, _ = _make_scheduler()
    sched.stop()
    aps.remove_job.assert_called_once_with("position_reconciler")


def test_stop_is_idempotent():
    """``stop()`` swallows the ``JobNotFoundError`` and is safe to call twice."""
    sched, aps, _, _ = _make_scheduler()
    aps.remove_job = MagicMock(side_effect=Exception("not found"))
    sched.stop()  # must not raise
    sched.stop()  # must not raise
    assert aps.remove_job.call_count == 2


def test_start_then_stop_lifecycle():
    """Smoke test: ``start()`` → ``stop()`` calls the expected APScheduler methods."""
    sched, aps, _, _ = _make_scheduler()
    sched.start()
    sched.stop()
    aps.add_job.assert_called_once()
    aps.remove_job.assert_called_once_with("position_reconciler")


def test_scheduler_exposes_job_and_config():
    """The job and config are readable from the wrapper for tests and debugging."""
    sched, _, job, cfg = _make_scheduler()
    assert sched.job is job
    assert sched.config is cfg
