"""Unified scheduler abstraction (T-025; see ADR-008).

Public surface:
    BaseJob            — the contract every scheduled concern implements.
    Scheduler          — owns the shared AsyncIOScheduler privately; the
                         only writer to it in the project.
    SchedulerJobStatus — read-only snapshot returned by
                         :meth:`Scheduler.get_job_status`.

New scheduled work subclasses :class:`BaseJob` and is registered with
a :class:`Scheduler` instance. The runner builds the jobs and the
scheduler in :meth:`src.runner.Runner._setup`; no other code in the
project calls ``apscheduler.add_job`` or ``apscheduler.remove_job``
directly. Bypassing :class:`Scheduler` to write to ``AsyncIOScheduler``
directly is forbidden by the AGENTS.md anti-pattern rules (ADR-008
D2).
"""

from src.scheduler.base import BaseJob
from src.scheduler.scheduler import Scheduler, SchedulerJobStatus

__all__ = ["BaseJob", "Scheduler", "SchedulerJobStatus"]
