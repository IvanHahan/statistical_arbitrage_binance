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

from src.scheduler.base import BaseJob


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


def test_subclass_missing_job_id_raises_typeerror():
    """A subclass without ``job_id`` fails at class-definition time."""
    with pytest.raises(TypeError, match="job_id"):

        class _BadJobNoId(BaseJob):
            interval_sec: float = 60.0

            async def run(self) -> None:
                return None


def test_subclass_missing_interval_sec_raises_typeerror():
    """A subclass without ``interval_sec`` fails at class-definition time."""
    with pytest.raises(TypeError, match="interval_sec"):

        class _BadJobNoInterval(BaseJob):
            job_id: str = "x"

            async def run(self) -> None:
                return None


# ----------------------------------------------------------------------
# 3. Subclasses that satisfy the contract
# ----------------------------------------------------------------------


def test_minimal_subclass_is_constructible_and_runnable():
    """A subclass with the three required attrs is constructible + tickable."""
    import asyncio

    class _GoodJob(BaseJob):
        job_id: str = "good"
        interval_sec: float = 60.0

        def __init__(self) -> None:
            self.ticks: int = 0

        async def run(self) -> None:
            self.ticks += 1

    job = _GoodJob()
    assert job.enabled is True
    assert job.job_id == "good"
    assert job.interval_sec == 60.0
    assert job.ticks == 0
    asyncio.run(job.run())
    assert job.ticks == 1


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
    """``enabled`` defaults to ``True`` per the ADR-008 D1 contract."""

    class _DefaultEnabledJob(BaseJob):
        job_id: str = "x"
        interval_sec: float = 1.0

        async def run(self) -> None:
            return None

    assert _DefaultEnabledJob().enabled is True


def test_enabled_flag_can_be_overridden_on_instance():
    """Subclasses can flip ``enabled`` per instance (e.g. config-driven)."""

    class _ToggleableJob(BaseJob):
        job_id: str = "x"
        interval_sec: float = 1.0

        def __init__(self, enabled: bool) -> None:
            self.enabled = enabled

        async def run(self) -> None:
            return None

    assert _ToggleableJob(enabled=True).enabled is True
    assert _ToggleableJob(enabled=False).enabled is False


def test_setup_and_teardown_are_noop_defaults():
    """``setup()`` and ``teardown()`` are no-ops by default."""

    class _NoOpJob(BaseJob):
        job_id: str = "x"
        interval_sec: float = 1.0

        async def run(self) -> None:
            return None

    job = _NoOpJob()
    job.setup()
    job.teardown()
