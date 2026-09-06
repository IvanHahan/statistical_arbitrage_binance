"""JobStrategy — scheduled Strategy host (ADR-025)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.jobs.base import BaseJob, JobState
from src.strategies.strategy import (
    RUNNING_MODE_EXIT_ONLY,
    RUNNING_MODE_FULL,
    ArmingState,
    Strategy,
)
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.services.scheduler_service import SchedulerService


class JobStrategy(BaseJob, Strategy):
    """Scheduled strategy: one class owns arming and the interval tick body.

    Registers paused by default; Telegram Start resumes the scheduler job.
    """

    def __init__(self, strategy_name: str) -> None:
        BaseJob.__init__(self)
        self._strategy_name = strategy_name
        self._arming = ArmingState()
        self._scheduler: SchedulerService | None = None
        # Boot idle until operator Start.
        self.pause()

    def bind_scheduler(self, scheduler: "SchedulerService") -> None:
        """Attach scheduler so arming can pause/resume this job."""
        self._scheduler = scheduler

    @property
    def strategy_name(self) -> str:
        return self._strategy_name

    @property
    def is_running(self) -> bool:
        return self._arming.is_running

    @property
    def can_open_positions(self) -> bool:
        return self._arming.can_open_positions

    @property
    def can_close_positions(self) -> bool:
        return self._arming.can_close_positions

    @property
    def running_mode(self) -> str:
        return self._arming.running_mode

    def start_listening(self) -> None:
        """Arm full mode and resume the scheduler job."""
        self._arming.mark_running_full()
        if self._scheduler is not None:
            self._scheduler.resume_job(self.job_id)
        logger.info(f"{self.strategy_name} armed (full); job resumed")

    def stop_listening(self) -> None:
        """Fully shut and pause the scheduler job."""
        self._arming.mark_stopped()
        if self._scheduler is not None:
            self._scheduler.pause_job(self.job_id)
        logger.info(f"{self.strategy_name} shut; job paused")

    def run_full(self) -> None:
        if not self.is_running:
            return
        previous = self.running_mode
        self._arming.mark_running_full()
        if previous != RUNNING_MODE_FULL:
            logger.info(f"{self.strategy_name} running mode: Full")

    def run_exit_only(self) -> None:
        if not self.is_running:
            return
        previous = self.running_mode
        self._arming.mark_running_exit_only()
        if previous != RUNNING_MODE_EXIT_ONLY:
            logger.info(f"{self.strategy_name} running mode: Exit only")

    async def skip_state(self) -> JobState | None:
        """Block when disarmed or exit-only; subclasses add capacity gates."""
        if not self.is_running or not self.can_open_positions:
            return JobState.BLOCKED_STRATEGY
        return None


__all__ = ["JobStrategy"]
