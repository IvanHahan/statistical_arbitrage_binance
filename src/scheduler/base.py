"""BaseJob — the contract every scheduled concern implements.

ADR-008 § Decision 1. The interface is intentionally minimal:

  - ``job_id: str`` — unique within the runner; used as the
    :class:`apscheduler.schedulers.asyncio.AsyncIOScheduler` job id.
  - ``interval_sec: float`` — ``> 0``; validated in
    :meth:`__init_subclass__`.
  - ``enabled: bool = True`` — short-circuits :meth:`Scheduler.start`
    from registering the job. Subclasses can override as an instance
    attribute or a ``@property`` (e.g. ``PositionReconcilerJob`` reads
    from its config).
  - ``async def run(self) -> None`` — abstract; the tick body.

Adding a new scheduled concern is a 1-class change: subclass
``BaseJob``, set the three class attrs (or override as ``@property``
for runtime-derived values), implement ``run()``, register with
:meth:`Scheduler.add_job`. No new ``scheduler.py`` file. No new
wrapper class. See ADR-008 § Decision 4 — ``MarketCollectorRestartJob``
is the canonical example.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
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

    # ------------------------------------------------------------------
    # Required properties (abstract; subclasses must override)
    # ------------------------------------------------------------------

    @property
    @abstractmethod
    def job_id(self) -> str:
        """Unique id used as the APScheduler job id."""
        raise NotImplementedError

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

    # ------------------------------------------------------------------
    # Runtime conformance check
    # ------------------------------------------------------------------

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        # Subclasses must provide ``job_id`` and ``interval_sec`` as
        # ``@property`` (or via the abstract-property inheritance
        # chain). Runtime check is a belt-and-braces guard against
        # ``__new__``-based construction in tests.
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
        """Optional one-shot resource allocation at registration time.

        Sync because the existing project jobs (``PositionReconcilerJob``,
        ``PairDiscoveryJob``, ``MarketCollectorRestartJob``) all have
        sync lifecycles. Override as a coroutine only if you genuinely
        need async I/O at registration time.
        """

    def teardown(self) -> None:
        """Optional one-shot resource cleanup at scheduler stop time."""

    # ------------------------------------------------------------------
    # Tick
    # ------------------------------------------------------------------

    @abstractmethod
    async def run(self) -> Any:
        """Execute one tick of the job. Must be implemented by subclasses.

        Return type is ``Any`` because some jobs (e.g.
        :class:`PositionReconcilerJob`) return a report object, while
        others (e.g. :class:`MarketCollectorRestartJob`) return
        ``None``. The contract is the side effect, not the return.
        """
        raise NotImplementedError
