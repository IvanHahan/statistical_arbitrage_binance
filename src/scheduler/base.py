"""BaseJob — the contract every scheduled concern implements.

ADR-008 § Decision 1. The interface is intentionally minimal:

  - ``job_id: str`` — unique within the runner; used as the
    :class:`apscheduler.schedulers.asyncio.AsyncIOScheduler` job id.
  - ``interval_sec: float`` — ``> 0``; validated in
    :meth:`__init_subclass__`.
  - ``enabled: bool = True`` — short-circuits :meth:`SchedulerService.start_engine`
    from registering the job. Subclasses can override as an instance
    attribute or a ``@property`` (e.g. ``PositionReconcilerJob`` reads
    from its config).
  - ``is_paused`` — in-memory pause flag; :meth:`SchedulerService.pause_job`
    / :meth:`SchedulerService.resume_job` toggle it and add/remove APScheduler
    triggers.
  - ``async def run(self) -> None`` — abstract; the tick body.

Adding a new scheduled concern is a 1-class change: subclass
``BaseJob``, set the three class attrs (or override as ``@property``
for runtime-derived values), implement ``run()``, register with
:meth:`SchedulerService.register`. No new scheduler module. No new
wrapper class. See ADR-008 § Decision 4 — ``MarketCollectorRestartJob``
is the canonical example.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any


class BaseJob(ABC):
    """Abstract base for all scheduled work in the runner.

    Subclasses **must** override the four properties below and
    implement :meth:`run`:

      - :attr:`job_id` — unique id used as the APScheduler job id.
      - :attr:`interval_sec` — the ``seconds=`` value; must be ``> 0``.
      - :attr:`enabled` — whether the Scheduler should register this
        job (default ``True`` on the base).
      - :attr:`run` — the tick coroutine.

    Subclasses can override the properties as either a ``@property``
    (runtime-derived value, e.g. reading from a Pydantic config) or
    as a plain method (the ``@property`` decorator is the default
    shape on the base). The runtime conformance check in
    ``__init_subclass__`` is the source of truth; mypy's static
    check is best-effort.
    """

    def __init__(self) -> None:
        self._is_paused = False
        self._last_run_at: datetime | None = None
        self._next_run_at: datetime | None = None

    # ------------------------------------------------------------------
    # Required properties (abstract; subclasses must override)
    # ------------------------------------------------------------------

    @property
    @abstractmethod
    def job_id(self) -> str:
        """Unique id used as the APScheduler job id."""
        raise NotImplementedError

    @property
    def name(self) -> str:
        """Human-readable job name (defaults to :attr:`job_id`)."""
        return self.job_id

    @property
    @abstractmethod
    def interval_sec(self) -> float:
        """The APScheduler ``seconds=`` value; must be ``> 0``."""
        raise NotImplementedError

    @property
    def enabled(self) -> bool:
        """Whether the Scheduler should register this job.

        Default ``True``. Override the ``@property`` getter to gate
        the job on runtime state (e.g. config flag, late-bound
        strategy). The default implementation returns a class-level
        flag (set in ``__init_subclass__`` or via an explicit
        subclass override).
        """
        return getattr(self, "_enabled", True)

    @property
    def is_paused(self) -> bool:
        """Whether the scheduler has paused this job's triggers."""
        return self._is_paused

    @property
    def last_run_at(self) -> datetime | None:
        """UTC timestamp of the last successful execution, if any."""
        return self._last_run_at

    @property
    def next_run_at(self) -> datetime | None:
        """UTC timestamp of the next scheduled run, if known."""
        return self._next_run_at

    # ------------------------------------------------------------------
    # Pause / resume (owned by the job; scheduler adds/removes triggers)
    # ------------------------------------------------------------------

    def pause(self) -> None:
        """Mark this job paused (scheduler removes APScheduler triggers)."""
        self._is_paused = True

    def resume(self) -> None:
        """Mark this job active (scheduler may re-add APScheduler triggers)."""
        self._is_paused = False

    def set_next_run(self, value: datetime | None) -> None:
        """Update the cached next-run timestamp."""
        self._next_run_at = value

    def record_last_run(self, when: datetime | None = None) -> None:
        """Record a successful execution timestamp."""
        self._last_run_at = when or datetime.now(timezone.utc)

    # ------------------------------------------------------------------
    # Runtime conformance check
    # ------------------------------------------------------------------

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for attr in ("job_id", "interval_sec"):
            if attr not in cls.__dict__:
                for base in cls.__mro__:
                    if attr in base.__dict__:
                        break
                else:
                    raise TypeError(
                        f"{cls.__name__} must override the '{attr}' "
                        f"property from BaseJob (see ADR-008 D1)."
                    )

    # ------------------------------------------------------------------
    # Lifecycle hooks (no-op defaults; override as needed)
    # ------------------------------------------------------------------

    def setup(self) -> None:
        """Optional one-shot resource allocation at registration time."""

    def teardown(self) -> None:
        """Optional one-shot resource cleanup at scheduler stop time."""

    # ------------------------------------------------------------------
    # Tick
    # ------------------------------------------------------------------

    @abstractmethod
    async def run(self) -> Any:
        """Execute one tick of the job. Must be implemented by subclasses."""
        raise NotImplementedError
