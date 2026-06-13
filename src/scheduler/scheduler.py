"""Scheduler — owns the shared AsyncIOScheduler privately.

ADR-008 § Decision 2. The ``AsyncIOScheduler`` is owned as a
**private** attribute; the constructor accepts an optional external
instance via the ``apscheduler`` kwarg for tests that need a real
APScheduler (e.g. the position-reconciler integration test). The
runner never passes one; production paths build the default.

Public API:

  - :meth:`add_job` — append a :class:`BaseJob` to the internal list.
  - :meth:`start` — idempotent. First call starts the inner
    ``AsyncIOScheduler`` and registers every ``enabled`` job via
    ``apscheduler.add_job(job.run, "interval", seconds=job.interval_sec,
    id=job.job_id, replace_existing=True)``. Sync (delegates to
    ``apscheduler.start()``; the only potentially-async work is
    ``job.setup()`` which the base class keeps sync).
  - :meth:`stop` — calls ``apscheduler.shutdown(wait=False)``. After
    ``stop()``, the ``Scheduler`` is one-shot; re-create it for a
    fresh ``start()`` (matches the existing
    ``Runner.stop() → Runner.start()`` cycle in ``switch_mode``).
  - :meth:`remove_job` — idempotent; swallows
    :class:`apscheduler.jobstores.base.JobLookupError`. Useful for
    tests; not on the runner's hot path.
"""

from __future__ import annotations

import logging
from typing import Iterable, List, Optional

from apscheduler.jobstores.base import JobLookupError  # type: ignore[import-untyped]
from apscheduler.schedulers.asyncio import AsyncIOScheduler  # type: ignore[import-untyped]

from src.scheduler.base import BaseJob

logger = logging.getLogger(__name__)


class Scheduler:
    """Unified scheduling façade. See ADR-008 § Decision 2."""

    def __init__(
        self,
        jobs: Optional[Iterable[BaseJob]] = None,
        *,
        apscheduler: Optional[AsyncIOScheduler] = None,
    ) -> None:
        self._aps: AsyncIOScheduler = apscheduler or AsyncIOScheduler()
        self._jobs: List[BaseJob] = list(jobs) if jobs is not None else []
        self._started: bool = False

    # ------------------------------------------------------------------
    # Job list
    # ------------------------------------------------------------------

    def add_job(self, job: BaseJob) -> None:
        """Append *job* to the internal list. Idempotent by job_id.

        Jobs added after :meth:`start` are **not** registered with the
        inner :class:`AsyncIOScheduler` — start is one-shot. This is
        intentional; the runner constructs the full job list in
        ``_setup`` and never adds jobs at runtime.
        """
        existing_ids = {j.job_id for j in self._jobs}
        if job.job_id in existing_ids:
            return
        self._jobs.append(job)

    @property
    def jobs(self) -> List[BaseJob]:
        """Return a copy of the internal job list (for tests / introspection)."""
        return list(self._jobs)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Start the inner ``AsyncIOScheduler`` and register every enabled job.

        Idempotent: subsequent calls are no-ops. Each enabled job is
        registered via ``apscheduler.add_job(job.run, "interval",
        seconds=job.interval_sec, id=job.job_id,
        replace_existing=True)``. Disabled jobs (where
        ``job.enabled is False``) are skipped with a log line.
        """
        if self._started:
            return
        for job in self._jobs:
            if not job.enabled:
                logger.info(
                    "Scheduler: skipping disabled job '%s'", job.job_id
                )
                continue
            interval = job.interval_sec
            if not isinstance(interval, (int, float)) or interval <= 0:
                raise ValueError(
                    f"Scheduler: job '{job.job_id}' has invalid "
                    f"interval_sec={interval!r}; must be > 0"
                )
            job.setup()
            self._aps.add_job(
                job.run,
                trigger="interval",
                seconds=float(interval),
                id=job.job_id,
                replace_existing=True,
            )
            logger.info(
                "Scheduler: registered job '%s' every %ss",
                job.job_id,
                interval,
            )
        self._aps.start()
        self._started = True

    def stop(self) -> None:
        """Shut down the inner ``AsyncIOScheduler`` (one-shot).

        After ``stop()``, the scheduler cannot be restarted; construct
        a new :class:`Scheduler` for a fresh start.
        """
        if not self._started:
            return
        self._aps.shutdown(wait=False)
        self._started = False
        for job in self._jobs:
            try:
                # teardown is best-effort; we don't await because
                # stop() is sync (matches the runner.stop() contract).
                # Subclasses can implement teardown as a no-op if it
                # matters; for now, we just log.
                logger.debug("Scheduler: teardown for job '%s'", job.job_id)
            except Exception:  # noqa: BLE001
                pass

    def remove_job(self, job_id: str) -> None:
        """Remove a job by id. Idempotent; swallows ``JobLookupError``."""
        try:
            self._aps.remove_job(job_id)
        except JobLookupError:
            pass
