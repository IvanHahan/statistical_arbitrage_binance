"""Unified scheduler as a long-lived :class:`Service` (ADR-008).

Manages a registry of domain :class:`~src.jobs.base.BaseJob` objects
and uses :class:`apscheduler.schedulers.asyncio.AsyncIOScheduler` as the
underlying trigger engine. Owns the shared
:class:`~concurrent.futures.ProcessPoolExecutor` used by CPU-bound jobs
(e.g. basket discovery). Provides in-memory pause/resume per job and
execution status snapshots for the Telegram operator UI.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import multiprocessing as mp
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, TypeVar

from apscheduler.events import (  # type: ignore[import-untyped]
    EVENT_JOB_EXECUTED,
    JobExecutionEvent,
)
from apscheduler.jobstores.base import JobLookupError  # type: ignore[import-untyped]
from apscheduler.schedulers.asyncio import (
    AsyncIOScheduler,  # type: ignore[import-untyped]
)

from src.jobs.base import BaseJob, JobState
from src.services.service import Service

logger = logging.getLogger(__name__)

SERVICE_ID = "scheduler"
_DEFAULT_PROCESS_POOL_WORKERS = 2

_T = TypeVar("_T")


@dataclass(frozen=True)
class JobSnapshot:
    """Read-only snapshot of a job's scheduler state."""

    job_id: str
    name: str
    interval_sec: float
    enabled: bool
    state: JobState
    is_paused: bool
    registered: bool
    next_run_time: Optional[datetime]
    last_run_at: Optional[datetime]


# Backward-compatible alias used by Telegram status and tests.
SchedulerJobStatus = JobSnapshot


class SchedulerService(Service):
    """Unified scheduling façade owned by the service registry."""

    def __init__(
        self,
        jobs: Optional[Iterable[BaseJob]] = None,
        *,
        apscheduler: Optional[AsyncIOScheduler] = None,
        process_pool: Optional[ProcessPoolExecutor] = None,
        process_pool_workers: int = _DEFAULT_PROCESS_POOL_WORKERS,
    ) -> None:
        super().__init__(service_id=SERVICE_ID, name="Scheduler")
        self._aps: AsyncIOScheduler = apscheduler or AsyncIOScheduler()
        self._jobs: Dict[str, BaseJob] = {}
        self._engine_started: bool = False
        self._pending_paused: set[str] = set()
        self._jobs_ready = False
        self._process_pool = process_pool
        self._process_pool_workers = process_pool_workers
        if jobs is not None:
            for job in jobs:
                self.register(job)

    def mark_jobs_ready(self) -> None:
        """Allow :meth:`start` once jobs have been registered by the builder."""
        self._jobs_ready = True

    @property
    def process_pool(self) -> ProcessPoolExecutor:
        """Shared executor for CPU-bound scheduled jobs (created on first use).

        Uses the ``spawn`` start method so worker processes do not fork the
        already-initialized parent. Forking after native libs such as
        ``curl_cffi`` (agent / Yahoo path) segfaults and permanently breaks
        the pool — basket discovery then fails every tick until restart.
        """
        if self._process_pool is None:
            self._process_pool = ProcessPoolExecutor(
                max_workers=self._process_pool_workers,
                mp_context=mp.get_context("spawn"),
            )
        return self._process_pool

    def reset_process_pool(self) -> ProcessPoolExecutor:
        """Replace a broken process pool with a fresh ``spawn`` executor.

        Prefer :meth:`run_in_process_pool`, which calls this on
        ``BrokenProcessPool`` and retries once. Direct use is for tests
        or operators that already caught the break themselves.
        """
        self._shutdown_process_pool(wait=False)
        pool = self.process_pool
        logger.warning(
            "Scheduler process pool recreated "
            f"(workers={self._process_pool_workers}, start_method=spawn)"
        )
        return pool

    async def run_in_process_pool(
        self,
        fn: Callable[..., _T],
        /,
        *args: Any,
    ) -> _T:
        """Run *fn* in the shared process pool; recreate once if broken.

        Owns submit + ``BrokenProcessPool`` recovery so CPU-bound jobs
        (e.g. basket discovery) do not reimplement pool lifecycle.
        """
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(self.process_pool, fn, *args)
        except BrokenProcessPool:
            logger.warning(
                "Process pool broken during CPU job; recreating and retrying once"
            )
            pool = self.reset_process_pool()
            return await loop.run_in_executor(pool, fn, *args)

    async def should_start(self) -> bool:
        return self._jobs_ready

    async def on_start(self) -> None:
        _ = self.process_pool
        self.start_engine()
        self._mark_running()

    async def on_stop(self) -> None:
        self.stop_engine()
        self._shutdown_process_pool()

    def _shutdown_process_pool(self, *, wait: bool = True) -> None:
        if self._process_pool is None:
            return
        self._process_pool.shutdown(wait=wait)
        self._process_pool = None
        logger.info("Scheduler process pool shut down")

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
        if self._engine_started and self._should_schedule(job):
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
    # Engine lifecycle
    # ------------------------------------------------------------------

    @property
    def started(self) -> bool:
        """Return whether the scheduler engine has been started."""
        return self._engine_started

    @property
    def is_running(self) -> bool:
        """Whether the scheduler engine is active."""
        return self._engine_started and self._aps.running

    def start_engine(self) -> None:
        """Start APScheduler and register every schedulable job.

        Idempotent: subsequent calls are no-ops. Jobs that are disabled
        or paused are skipped with a log line.
        """
        if self._engine_started:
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
        self._engine_started = True
        for job in self._jobs.values():
            self._update_next_run(job)
        logger.info("Scheduler started with {} job(s)", len(self._jobs))

    def stop_engine(self) -> None:
        """Shut down APScheduler (one-shot)."""
        if not self._engine_started:
            return
        try:
            self._aps.remove_listener(self._on_job_executed)
        except Exception:  # noqa: BLE001
            pass
        self._aps.shutdown(wait=False)
        self._engine_started = False
        for job in self._jobs.values():
            job.set_next_run(None)
            try:
                job.teardown()
            except Exception:  # noqa: BLE001
                logger.debug("Scheduler: teardown for job '{}'", job.job_id)

    def remove_job(self, job_id: str) -> None:
        """Remove an APScheduler trigger by id. Idempotent."""
        self._remove_trigger(job_id)

    # ------------------------------------------------------------------
    # Per-job scheduling controls
    # ------------------------------------------------------------------

    def pause_job(self, job_id: str) -> None:
        """Pause scheduling for *job_id* without stopping the scheduler."""
        job = self._jobs.get(job_id)
        if job is None:
            self._pending_paused.add(job_id)
            return
        if job.is_paused:
            return
        job.pause()
        self._remove_trigger(job_id)
        job.set_next_run(None)
        logger.info("Scheduler: job '{}' paused", job_id)

    def resume_job(self, job_id: str) -> None:
        """Resume scheduling for *job_id*."""
        job = self._jobs.get(job_id)
        if job is None or not job.is_paused:
            return
        job.resume()
        self._pending_paused.discard(job_id)
        if self._engine_started and self._should_schedule(job):
            self._schedule_job(job)
        logger.info("Scheduler: job '{}' resumed", job_id)

    def run_job_now(self, job_id: str) -> asyncio.Task[None]:
        """Run *job_id* immediately without rewriting cron next-run.

        For interval jobs, resets the interval counter after the tick.
        For cron jobs, leaves APScheduler's next fire unchanged.
        """
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(f"Scheduler: no job with id {job_id!r}")
        if job.is_paused:
            logger.info("Scheduler: run_job_now skipped for paused '{}'", job_id)

            async def _noop() -> None:
                return None

            return asyncio.create_task(_noop())

        async def _run_and_reset() -> None:
            try:
                await job.tick()
            finally:
                if job.schedule_mode == "cron":
                    self._update_next_run(job)
                    return
                if self._engine_started and self._aps.get_job(job_id) is not None:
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
                state=job.state,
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
        if not self._engine_started:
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
        job.setup()
        if job.schedule_mode == "cron":
            cron_kwargs = job.cron_trigger_kwargs or {}
            self._aps.add_job(
                job.tick,
                trigger="cron",
                id=job.job_id,
                replace_existing=True,
                **cron_kwargs,
            )
            self._update_next_run(job)
            logger.info(
                "Scheduler: registered job '%s' cron %s",
                job.job_id,
                cron_kwargs,
            )
            return

        interval = job.interval_sec
        if not isinstance(interval, (int, float)) or interval <= 0:
            raise ValueError(
                f"Scheduler: job '{job.job_id}' has invalid "
                f"interval_sec={interval!r}; must be > 0"
            )
        self._aps.add_job(
            job.tick,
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
        if not self._engine_started:
            return
        aps_job = self._aps.get_job(job.job_id)
        if aps_job is not None and aps_job.next_run_time is not None:
            job.set_next_run(aps_job.next_run_time)
        elif self._aps.get_job(job.job_id) is None:
            job.set_next_run(None)

    def _on_job_executed(self, event: JobExecutionEvent) -> None:
        """Refresh next-run cache after APScheduler fires a job."""
        job_id = getattr(event, "job_id", None)
        if not isinstance(job_id, str):
            return
        job = self._jobs.get(job_id)
        if job is not None:
            self._update_next_run(job)


# Backward-compatible alias for code/tests that still refer to ``Scheduler``.
Scheduler = SchedulerService

__all__ = [
    "SERVICE_ID",
    "JobSnapshot",
    "Scheduler",
    "SchedulerJobStatus",
    "SchedulerService",
]
