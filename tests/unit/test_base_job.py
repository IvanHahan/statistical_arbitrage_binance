"""Unit tests for ``BaseJob`` conformance (ADR-008 § Decision 1).

Covers:
- ``BaseJob`` cannot be instantiated directly (abstract ``run``).
- Subclasses missing ``job_id`` raise ``TypeError`` at class-definition
  time.
- Subclasses missing ``interval_sec`` raise ``TypeError`` at
  class-definition time.
- Subclasses that satisfy the contract can be instantiated and ticked.
- A subclass that uses ``@property`` for ``job_id`` / ``interval_sec``
  is accepted (runtime-derived config).
- ``enabled`` defaults to ``True``; subclasses can override.
- ``setup()`` and ``teardown()`` are no-op defaults.
"""

from __future__ import annotations

import pytest

from src.jobs.base import BaseJob, JobState

# ----------------------------------------------------------------------
# 1. Abstract base
# ----------------------------------------------------------------------


def test_basejob_cannot_be_instantiated_directly():
    """``BaseJob`` is abstract — ``run`` is not implemented."""
    with pytest.raises(TypeError):
        BaseJob()  # type: ignore[abstract]


# ----------------------------------------------------------------------
# 2. Missing required attrs at class-definition time
# ----------------------------------------------------------------------


def test_subclass_missing_job_id_fails_at_instantiation():
    """A subclass without ``job_id`` fails at instantiation time.

    ABC catches the missing abstract property when the subclass is
    instantiated (Python's standard ABC semantics). The
    ``__init_subclass__`` runtime check fires earlier at class
    definition, but ABC's check is the primary enforcement.
    """
    with pytest.raises(TypeError):

        class _BadJobNoId(BaseJob):
            @property
            def interval_sec(self) -> float:
                return 60.0

            async def run(self) -> None:
                return None

        _BadJobNoId()  # instantiation is what fails


def test_subclass_missing_interval_sec_fails_at_instantiation():
    """A subclass without ``interval_sec`` fails at instantiation time."""
    with pytest.raises(TypeError):

        class _BadJobNoInterval(BaseJob):
            @property
            def job_id(self) -> str:
                return "x"

            async def run(self) -> None:
                return None

        _BadJobNoInterval()  # instantiation is what fails


# ----------------------------------------------------------------------
# 3. Subclasses that satisfy the contract
# ----------------------------------------------------------------------


def test_minimal_subclass_is_constructible_and_runnable():
    """A subclass with the three required attrs is constructible + tickable."""
    import asyncio

    class _GoodJob(BaseJob):
        @property
        def job_id(self) -> str:
            return "good"

        @property
        def interval_sec(self) -> float:
            return 60.0

        def __init__(self) -> None:
            self.ticks: int = 0

        async def run(self) -> None:
            self.ticks += 1

    job = _GoodJob()
    assert getattr(job, "enabled", True) is True
    assert job.job_id == "good"
    assert job.interval_sec == 60.0
    assert job.ticks == 0
    asyncio.run(job.run())
    assert job.ticks == 1
    # The subclass also satisfies the abstract BaseJob contract.
    assert isinstance(job, BaseJob)


def test_property_attrs_are_accepted():
    """A subclass using ``@property`` for runtime-derived values is valid."""

    class _RuntimeJob(BaseJob):
        def __init__(self, name: str, secs: float) -> None:
            self._name = name
            self._secs = secs

        @property
        def job_id(self) -> str:
            return self._name

        @property
        def interval_sec(self) -> float:
            return self._secs

        async def run(self) -> None:
            return None

    job = _RuntimeJob("runtime", 120.0)
    assert job.job_id == "runtime"
    assert job.interval_sec == 120.0


# ----------------------------------------------------------------------
# 4. enabled flag and lifecycle hooks
# ----------------------------------------------------------------------


def test_enabled_flag_default_is_true():
    """``BaseJob.enabled`` defaults to ``True`` on the abstract base."""

    class _DefaultEnabledJob(BaseJob):
        @property
        def job_id(self) -> str:
            return "x"

        @property
        def interval_sec(self) -> float:
            return 1.0

        async def run(self) -> None:
            return None

    assert _DefaultEnabledJob().enabled is True


def test_enabled_flag_can_be_overridden_via_property():
    """Subclasses can flip ``enabled`` per instance via a ``@property``."""

    class _ToggleableJob(BaseJob):
        def __init__(self, en: bool) -> None:
            self._en = en

        @property
        def job_id(self) -> str:
            return "x"

        @property
        def interval_sec(self) -> float:
            return 1.0

        @property
        def enabled(self) -> bool:
            return self._en

        async def run(self) -> None:
            return None

    assert _ToggleableJob(en=True).enabled is True
    assert _ToggleableJob(en=False).enabled is False


def test_enabled_flag_can_be_toggled_via_underlying_attribute():
    """The default ``enabled`` reads from ``self._enabled`` (None → True).

    Subclasses that want a simple toggle can set ``self._enabled``
    in ``__init__`` rather than override the property.
    """

    class _ToggleAttrJob(BaseJob):
        @property
        def job_id(self) -> str:
            return "x"

        @property
        def interval_sec(self) -> float:
            return 1.0

        def __init__(self, en: bool) -> None:
            self._enabled = en

        async def run(self) -> None:
            return None

    assert _ToggleAttrJob(en=True).enabled is True
    assert _ToggleAttrJob(en=False).enabled is False


def test_setup_and_teardown_are_noop_defaults():
    """``setup()`` and ``teardown()`` are no-ops by default."""

    class _NoOpJob(BaseJob):
        @property
        def job_id(self) -> str:
            return "x"

        @property
        def interval_sec(self) -> float:
            return 1.0

        async def run(self) -> None:
            return None

    job = _NoOpJob()
    job.setup()
    job.teardown()


# ----------------------------------------------------------------------
# 5. should_run / tick / JobState
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tick_runs_when_should_run_returns_true():
    """``tick()`` executes ``run()`` and leaves the job idle."""

    class _TickJob(BaseJob):
        @property
        def job_id(self) -> str:
            return "tick"

        @property
        def interval_sec(self) -> float:
            return 1.0

        def __init__(self) -> None:
            super().__init__()
            self.ticks = 0

        async def run(self) -> None:
            self.ticks += 1

    job = _TickJob()
    await job.tick()
    assert job.ticks == 1
    assert job.state == JobState.IDLE
    assert job.last_run_at is not None


@pytest.mark.asyncio
async def test_tick_sets_blocked_when_should_run_returns_false():
    """``tick()`` skips ``run()`` and marks the job blocked."""

    class _BlockedJob(BaseJob):
        @property
        def job_id(self) -> str:
            return "blocked"

        @property
        def interval_sec(self) -> float:
            return 1.0

        def __init__(self) -> None:
            super().__init__()
            self.ticks = 0

        async def should_run(self) -> bool:
            return False

        async def run(self) -> None:
            self.ticks += 1

    job = _BlockedJob()
    await job.tick()
    assert job.ticks == 0
    assert job.state == JobState.BLOCKED
    assert job.last_run_at is None


@pytest.mark.asyncio
async def test_tick_uses_skip_state_when_overridden():
    """``tick()`` applies a custom :meth:`skip_state` value."""

    class _WaitingJob(BaseJob):
        @property
        def job_id(self) -> str:
            return "waiting"

        @property
        def interval_sec(self) -> float:
            return 1.0

        def __init__(self) -> None:
            super().__init__()
            self.ticks = 0

        async def skip_state(self) -> JobState | None:
            return JobState.BLOCKED_ACTIVE

        async def run(self) -> None:
            self.ticks += 1

    job = _WaitingJob()
    await job.tick()
    assert job.ticks == 0
    assert job.state == JobState.BLOCKED_ACTIVE
    assert job.last_run_at is None


def test_pause_and_resume_update_state():
    """``pause()`` / ``resume()`` move the job between paused and idle."""

    class _StateJob(BaseJob):
        @property
        def job_id(self) -> str:
            return "state"

        @property
        def interval_sec(self) -> float:
            return 1.0

        async def run(self) -> None:
            return None

    job = _StateJob()
    assert job.state == JobState.IDLE
    job.pause()
    assert job.state == JobState.PAUSED
    job.resume()
    assert job.state == JobState.IDLE
