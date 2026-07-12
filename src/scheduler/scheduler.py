"""Global scheduler for the statistical-arbitrage trading engine.

Manages a registry of domain :class:`BaseJob` objects and uses
:class:`apscheduler.schedulers.asyncio.AsyncIOScheduler` as the
underlying trigger engine. Provides in-memory pause/resume per job,
execution status snapshots, and module-level singleton accessors so
other parts of the process (e.g. the Telegram operator bot) can
inspect scheduler state without a database table.

See ADR-008 § Decision 2.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional

from apscheduler.events import (  # type: ignore[import-untyped]
    EVENT_JOB_EXECUTED,
    JobExecutionEvent,
)
from apscheduler.jobstores.base import JobLookupError  # type: ignore[import-untyped]
from apscheduler.schedulers.asyncio import (
    AsyncIOScheduler,  # type: ignore[import-untyped]
)

from src.scheduler.base import BaseJob

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class JobSnapshot:
    """Read-only snapshot of a job's scheduler state."""

    job_id: str
    name: str
    interval_sec: float
    enabled: bool
    is_paused: bool
    registered: bool
    next_run_time: Optional[datetime]
    last_run_at: Optional[datetime]


# Backward-compatible alias used by Telegram status and tests.
SchedulerJobStatus = JobSnapshot


class Scheduler:
    """Unified scheduling façade. See ADR-008 § Decision 2."""

    def __init__(
        self,
        jobs: Optional[Iterable[BaseJob]] = None,
        *,
        apscheduler: Optional[AsyncIOScheduler] = None,
    ) -> None:
        self._aps: AsyncIOScheduler = apscheduler or AsyncIOScheduler()
        self._jobs: Dict[str, BaseJob] = {}
        self._started: bool = False
        self._pending_paused: set[str] = set()
        if jobs is not None:
            for job in jobs:
                self.register(job)

    # ------------------------------------------------------------------
    # Job registry
    # ------------------------------------------------------------------

    def register(self, job: BaseJob) -> None:
        """Register *job* with the scheduler.

        Idempotent by ``job_id``. If the scheduler has already started
        and the job is enabled and not paused, it is registered with
        APScheduler immediately.
        """
        if job.job_id in self._jobs:
            return
        if job.job_id in self._pending_paused:
            job.pause()
            self._pending_paused.discard(job.job_id)
        self._jobs[job.job_id] = job
        if self._started and self._should_schedule(job):
            self._schedule_job(job)

    def add_job(self, job: BaseJob) -> None:
        """Backward-compatible alias for :meth:`register`."""
        self.register(job)

    def deregister(self, job_id: str) -> None:
        """Remove a job from the registry and drop its APScheduler trigger."""
        self._remove_trigger(job_id)
        self._jobs.pop(job_id, None)

    @property
    def jobs(self) -> List[BaseJob]:
        """Return registered jobs in insertion order."""
        return list(self._jobs.values())

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @property
    def started(self) -> bool:
        """Return whether the scheduler has been started."""
        return self._started

    @property
    def is_running(self) -> bool:
        """Whether the scheduler engine is active."""
        return self._started and self._aps.running

    def start(self) -> None:
        """Start APScheduler and register every schedulable job.

        Idempotent: subsequent calls are no-ops. Jobs that are disabled
        or paused are skipped with a log line.
        """
        if self._started:
            return
        for job in self._jobs.values():
            if not self._should_schedule(job):
                logger.info(
                    "Scheduler: skipping paused/disabled job '%s'",
                    job.job_id,
                )
                continue
            self._schedule_job(job)
        self._aps.add_listener(self._on_job_executed, EVENT_JOB_EXECUTED)
        self._aps.start()
        self._started = True
        for job in self._jobs.values():
            self._update_next_run(job)
        logger.info("Scheduler started with %s job(s)", len(self._jobs))

    def stop(self) -> None:
        """Shut down APScheduler (one-shot).

        After ``stop()``, construct a new :class:`Scheduler` for a fresh
        start.
        """
        if not self._started:
            return
        try:
            self._aps.remove_listener(self._on_job_executed)
        except Exception:  # noqa: BLE001
            pass
        self._aps.shutdown(wait=False)
        self._started = False
        for job in self._jobs.values():
            job.set_next_run(None)
            try:
                job.teardown()
            except Exception:  # noqa: BLE001
                logger.debug("Scheduler: teardown for job '%s'", job.job_id)

    def remove_job(self, job_id: str) -> None:
        """Remove an APScheduler trigger by id. Idempotent."""
        self._remove_trigger(job_id)

    # ------------------------------------------------------------------
    # Per-job scheduling controls
    # ------------------------------------------------------------------

    def pause_job(self, job_id: str) -> None:
        """Pause scheduling for *job_id* without stopping the scheduler.

        Marks the domain job paused and removes its APScheduler trigger.
        Idempotent.
        """
        job = self._jobs.get(job_id)
        if job is None:
            self._pending_paused.add(job_id)
            return
        if job.is_paused:
            return
        job.pause()
        self._remove_trigger(job_id)
        job.set_next_run(None)
        logger.info("Scheduler: job '%s' paused", job_id)

    def resume_job(self, job_id: str) -> None:
        """Resume scheduling for *job_id*.

        Clears the pause flag and, if the scheduler is started and the
        job is enabled, re-adds the APScheduler trigger.
        """
        job = self._jobs.get(job_id)
        if job is None or not job.is_paused:
            return
        job.resume()
        self._pending_paused.discard(job_id)
        if self._started and self._should_schedule(job):
            self._schedule_job(job)
        logger.info("Scheduler: job '%s' resumed", job_id)

    def run_job_now(self, job_id: str) -> asyncio.Task[None]:
        """Run *job_id* immediately and reset its interval counter.

        Schedules ``job.run()`` as a background :class:`asyncio.Task`.
        When the run finishes, the job's next scheduled APScheduler run
        is pushed to ``now + interval_sec``.

        Raises :class:`KeyError` if *job_id* is not registered.
        """
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(f"Scheduler: no job with id {job_id!r}")
        if job.is_paused:
            logger.info("Scheduler: run_job_now skipped for paused '%s'", job_id)

            async def _noop() -> None:
                return None

            return asyncio.create_task(_noop())

        async def _run_and_reset() -> None:
            try:
                await job.run()
            finally:
                job.record_last_run()
                if self._started and self._aps.get_job(job_id) is not None:
                    next_run = datetime.now(timezone.utc) + timedelta(
                        seconds=float(job.interval_sec)
                    )
                    with contextlib.suppress(JobLookupError):
                        self._aps.modify_job(job_id, next_run_time=next_run)
                        job.set_next_run(next_run)

        return asyncio.create_task(_run_and_reset())

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def get_status(self) -> List[JobSnapshot]:
        """Return a snapshot of every registered job's scheduler state."""
        for job in self._jobs.values():
            self._update_next_run(job)
        return [
            JobSnapshot(
                job_id=job.job_id,
                name=job.name,
                interval_sec=float(job.interval_sec),
                enabled=bool(job.enabled),
                is_paused=job.is_paused,
                registered=(
                    not job.is_paused
                    and self._aps.get_job(job.job_id) is not None
                ),
                next_run_time=job.next_run_at,
                last_run_at=job.last_run_at,
            )
            for job in self._jobs.values()
        ]

    def get_job_status(self) -> List[JobSnapshot]:
        """Backward-compatible alias for :meth:`get_status`."""
        return self.get_status()

    @property
    def next_run_time(self) -> datetime | None:
        """UTC datetime of the next scheduled run, or ``None`` if not running."""
        if not self._started:
            return None
        jobs = self._aps.get_jobs()
        if not jobs:
            return None
        times = [j.next_run_time for j in jobs if j.next_run_time is not None]
        if not times:
            return None
        return min(times)

    # ------------------------------------------------------------------
    # Internal scheduling helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _should_schedule(job: BaseJob) -> bool:
        return bool(job.enabled) and not job.is_paused

    def _schedule_job(self, job: BaseJob) -> None:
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
        self._update_next_run(job)
        logger.info(
            "Scheduler: registered job '%s' every %ss",
            job.job_id,
            interval,
        )

    def _remove_trigger(self, job_id: str) -> None:
        """Remove the APScheduler trigger for *job_id*."""
        with contextlib.suppress(JobLookupError):
            self._aps.remove_job(job_id)

    def _update_next_run(self, job: BaseJob) -> None:
        """Refresh the job's cached next_run from APScheduler."""
        if not self._started:
            return
        aps_job = self._aps.get_job(job.job_id)
        if aps_job is not None and aps_job.next_run_time is not None:
            job.set_next_run(aps_job.next_run_time)
        elif self._aps.get_job(job.job_id) is None:
            job.set_next_run(None)

    def _on_job_executed(self, event: JobExecutionEvent) -> None:
        """Record the last successful execution timestamp per job."""
        job_id = getattr(event, "job_id", None)
        if not isinstance(job_id, str):
            return
        job = self._jobs.get(job_id)
        if job is not None:
            job.record_last_run()
            self._update_next_run(job)
