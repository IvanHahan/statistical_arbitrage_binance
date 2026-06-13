"""Scheduler — owns the shared AsyncIOScheduler privately.

ADR-008 § Decision 2. The ``AsyncIOScheduler`` is owned as a
**private** attribute; the constructor accepts an optional external
instance via the ``apscheduler`` kwarg for tests that need a real
APScheduler (e.g. the position-reconciler integration test). The
runner never passes one; production paths build the default.

Public API:

  - :meth:`add_job` — append a :class:`BaseJob` to the internal list.
    If the scheduler has already started, the job is registered
    immediately (unless it is paused or disabled).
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
  - :meth:`pause_job` / :meth:`resume_job` — pause and resume an
    individual job without stopping the scheduler.
  - :meth:`run_job_now` — run a job immediately in a background task
    and reset its interval counter when the run finishes.
  - :meth:`remove_job` — idempotent; swallows
    :class:`apscheduler.jobstores.base.JobLookupError`. Useful for
    tests; not on the runner's hot path.
  - :meth:`get_job_status` — introspection: list every configured job
    with its registration state, next run time, and last run time.
  - :attr:`started` — read-only view of the scheduler lifecycle state.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Set

from apscheduler.events import (  # type: ignore[import-untyped]
    EVENT_JOB_EXECUTED,
    JobExecutionEvent,
)
from apscheduler.jobstores.base import JobLookupError  # type: ignore[import-untyped]
from apscheduler.schedulers.asyncio import AsyncIOScheduler  # type: ignore[import-untyped]

from src.scheduler.base import BaseJob

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SchedulerJobStatus:
    """Snapshot of a single configured job for operator introspection."""

    job_id: str
    interval_sec: float
    enabled: bool
    registered: bool
    next_run_time: Optional[datetime]
    last_run_at: Optional[datetime]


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
        self._last_run_at: Dict[str, datetime] = {}
        self._paused: Set[str] = set()

    # ------------------------------------------------------------------
    # Job list
    # ------------------------------------------------------------------

    def add_job(self, job: BaseJob) -> None:
        """Append *job* to the internal list. Idempotent by job_id.

        If the scheduler has already started and the job is enabled and
        not paused, it is registered with the inner
        :class:`AsyncIOScheduler` immediately.
        """
        existing_ids = {j.job_id for j in self._jobs}
        if job.job_id in existing_ids:
            return
        self._jobs.append(job)
        if self._started and job.enabled and job.job_id not in self._paused:
            self._register_job_with_aps(job)

    @property
    def jobs(self) -> List[BaseJob]:
        """Return a copy of the internal job list (for tests / introspection)."""
        return list(self._jobs)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @property
    def started(self) -> bool:
        """Return whether the scheduler has been started."""
        return self._started

    def start(self) -> None:
        """Start the inner ``AsyncIOScheduler`` and register every enabled job.

        Idempotent: subsequent calls are no-ops. Each enabled job is
        registered via ``apscheduler.add_job(job.run, "interval",
        seconds=job.interval_sec, id=job.job_id,
        replace_existing=True)``. Disabled or paused jobs are skipped
        with a log line.
        """
        if self._started:
            return
        for job in self._jobs:
            if job.job_id in self._paused or not job.enabled:
                logger.info(
                    "Scheduler: skipping paused/disabled job '%s'", job.job_id
                )
                continue
            self._register_job_with_aps(job)
        self._aps.add_listener(self._on_job_executed, EVENT_JOB_EXECUTED)
        self._aps.start()
        self._started = True

    def _register_job_with_aps(self, job: BaseJob) -> None:
        """Register a single job with the inner APScheduler."""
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
            "Scheduler: registered job '%s' every %ss", job.job_id, interval
        )

    def stop(self) -> None:
        """Shut down the inner ``AsyncIOScheduler`` (one-shot).

        After ``stop()``, the scheduler cannot be restarted; construct
        a new :class:`Scheduler` for a fresh start.
        """
        if not self._started:
            return
        try:
            self._aps.remove_listener(self._on_job_executed)
        except Exception:  # noqa: BLE001
            # Best-effort: some APScheduler versions raise if the
            # scheduler is already shutting down.
            pass
        self._aps.shutdown(wait=False)
        self._started = False
        self._last_run_at.clear()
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

    # ------------------------------------------------------------------
    # Per-job scheduling controls
    # ------------------------------------------------------------------

    def pause_job(self, job_id: str) -> None:
        """Pause scheduling for *job_id* without stopping the scheduler.

        Idempotent. If the scheduler has already started and the job is
        registered with APScheduler, the APScheduler job is paused.
        Paused jobs are not auto-registered by later calls to
        :meth:`add_job` or :meth:`resume_job` until they are resumed.
        """
        already_paused = job_id in self._paused
        self._paused.add(job_id)
        if not self._started or already_paused:
            return
        try:
            self._aps.pause_job(job_id)
        except JobLookupError:
            pass

    def resume_job(self, job_id: str) -> None:
        """Resume scheduling for *job_id*.

        Idempotent. Unmarks the job as paused and, if the scheduler has
        started, ensures the job is registered with APScheduler (using
        :meth:`_register_job_with_aps`) and then resumes it.
        """
        was_paused = job_id in self._paused
        self._paused.discard(job_id)
        if not self._started:
            return
        job = next((j for j in self._jobs if j.job_id == job_id), None)
        if job is None:
            return
        aps_job = self._aps.get_job(job_id)
        if aps_job is None:
            self._register_job_with_aps(job)
            return
        if was_paused:
            try:
                self._aps.resume_job(job_id)
            except JobLookupError:
                pass

    def run_job_now(self, job_id: str) -> asyncio.Task:
        """Run *job_id* immediately and reset its interval counter.

        Schedules ``job.run()`` as a background :class:`asyncio.Task`.
        When the run finishes, the job's next scheduled APScheduler run
        is pushed to ``now + interval_sec`` so the regular interval does
        not fire immediately after the manual run.

        Raises :class:`KeyError` if *job_id* is not configured.
        """
        job = next((j for j in self._jobs if j.job_id == job_id), None)
        if job is None:
            raise KeyError(f"Scheduler: no job with id {job_id!r}")

        async def _run_and_reset() -> None:
            try:
                await job.run()
            finally:
                if self._started:
                    try:
                        aps_job = self._aps.get_job(job_id)
                        if aps_job is not None:
                            next_run = datetime.now(timezone.utc) + timedelta(
                                seconds=float(job.interval_sec)
                            )
                            self._aps.modify_job(
                                job_id, next_run_time=next_run
                            )
                            logger.debug(
                                "Scheduler: reset next_run for '%s' to %s",
                                job_id,
                                next_run.isoformat(),
                            )
                    except JobLookupError:
                        pass

        return asyncio.create_task(_run_and_reset())

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def get_job_status(self) -> List[SchedulerJobStatus]:
        """Return a status snapshot for every configured job.

        The list follows the order in which jobs were added. For each
        job we report the configured interval, whether it is enabled,
        whether it is currently registered with the inner
        ``AsyncIOScheduler``, its next scheduled run time, and the
        last time APScheduler fired its ``EVENT_JOB_EXECUTED`` event.
        """
        statuses: List[SchedulerJobStatus] = []
        for job in self._jobs:
            aps_job = self._aps.get_job(job.job_id)
            registered = aps_job is not None
            next_run_time: Optional[datetime] = None
            if aps_job is not None:
                next_run_time = aps_job.next_run_time
            statuses.append(
                SchedulerJobStatus(
                    job_id=job.job_id,
                    interval_sec=float(job.interval_sec),
                    enabled=bool(job.enabled),
                    registered=registered,
                    next_run_time=next_run_time,
                    last_run_at=self._last_run_at.get(job.job_id),
                )
            )
        return statuses

    # ------------------------------------------------------------------
    # APScheduler event listeners
    # ------------------------------------------------------------------

    def _on_job_executed(self, event: JobExecutionEvent) -> None:
        """Record the last successful execution timestamp per job."""
        job_id = getattr(event, "job_id", None)
        if not isinstance(job_id, str):
            return
        self._last_run_at[job_id] = datetime.now(timezone.utc)
