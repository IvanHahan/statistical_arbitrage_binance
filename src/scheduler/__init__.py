"""Unified scheduler abstraction (T-025; see ADR-008).

Public surface:
    BaseJob            — the contract every scheduled concern implements.
    SchedulerService   — owns the shared AsyncIOScheduler privately.
    Scheduler          — backward-compatible alias for :class:`SchedulerService`.
    JobSnapshot        — read-only snapshot returned by
                         :meth:`SchedulerService.get_status`.
    SchedulerJobStatus — backward-compatible alias for :class:`JobSnapshot`.

New scheduled work subclasses :class:`BaseJob` and is registered with
:class:`~src.services.scheduler_service.SchedulerService`. The runner
builds the jobs in :meth:`src.runner.Runner._setup`; no other code in
the project calls ``apscheduler.add_job`` or ``apscheduler.remove_job``
directly.
"""

from src.scheduler.base import BaseJob, JobState
from src.services.scheduler_service import (
    JobSnapshot,
    Scheduler,
    SchedulerJobStatus,
    SchedulerService,
)

__all__ = [
    "BaseJob",
    "JobSnapshot",
    "JobState",
    "Scheduler",
    "SchedulerJobStatus",
    "SchedulerService",
]
