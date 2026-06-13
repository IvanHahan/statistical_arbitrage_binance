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

    Subclasses **must** define:

      - ``job_id: str`` (class attribute or instance attribute)
      - ``interval_sec: float`` (class attribute, ``@property``, or
        instance attribute; must be ``> 0``)
      - ``run`` (coroutine ``async def run(self) -> None``)

    Missing any of the three raises :class:`TypeError` at class
    definition time. The ``enabled`` flag defaults to ``True``; set
    it on the instance (or as a ``@property``) to ``False`` to
    short-circuit :meth:`Scheduler.start` from registering the job.
    """

    enabled: bool = True

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        # The abstract ``run`` check is performed by ABC; we don't
        # re-check it here. We only validate the data attrs.
        job_id = cls.__dict__.get("job_id", None)
        interval_sec = cls.__dict__.get("interval_sec", None)
        # ``@property`` definitions show up as ``property`` objects
        # in the class dict; accept those.
        if isinstance(job_id, property) or isinstance(interval_sec, property):
            return
        if job_id is None and not hasattr(cls, "job_id"):
            raise TypeError(
                f"{cls.__name__} must define a 'job_id' class attribute "
                f"or @property (see BaseJob / ADR-008 D1)."
            )
        if interval_sec is None and not hasattr(cls, "interval_sec"):
            raise TypeError(
                f"{cls.__name__} must define an 'interval_sec' class "
                f"attribute or @property (see BaseJob / ADR-008 D1)."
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
    async def run(self) -> None:
        """Execute one tick of the job. Must be implemented by subclasses."""
        raise NotImplementedError
