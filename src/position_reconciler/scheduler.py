"""Position reconciler scheduler.

Thin APScheduler wrapper that registers :class:`PositionReconcilerJob`
on the shared :class:`apscheduler.schedulers.asyncio.AsyncIOScheduler`.
The runner owns the shared scheduler; this module only adds/removes
the reconciler job. It is the moral equivalent of
``pair_discovery.scheduler.DiscoveryScheduler`` but for a single job.

Lifecycle:
    sched = AsyncIOScheduler()
    sched.start()
    rec_sched = PositionReconcilerScheduler(sched, job, config)
    rec_sched.start()
    # ...
    rec_sched.stop()
"""

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from src.position_reconciler.config import PositionReconcilerConfig
from src.position_reconciler.job import PositionReconcilerJob
from src.utils.logging import logger

_JOB_ID = "position_reconciler"


class PositionReconcilerScheduler:
    """Schedules :class:`PositionReconcilerJob` on a shared APScheduler."""

    def __init__(
        self,
        scheduler: AsyncIOScheduler,
        job: PositionReconcilerJob,
        config: PositionReconcilerConfig,
    ) -> None:
        self._scheduler = scheduler
        self._job = job
        self._config = config

    @property
    def job(self) -> PositionReconcilerJob:
        return self._job

    @property
    def config(self) -> PositionReconcilerConfig:
        return self._config

    def start(self) -> None:
        """Register the interval job on the shared scheduler.

        ``start()`` is idempotent: ``replace_existing=True`` makes a
        second call a no-op.
        """
        if not self._config.enabled:
            logger.info("PositionReconcilerScheduler: disabled; not scheduling")
            return
        self._scheduler.add_job(
            self._job.check,
            trigger="interval",
            seconds=self._config.interval_sec,
            id=_JOB_ID,
            replace_existing=True,
        )
        logger.info(
            f"Scheduled PositionReconcilerJob every {self._config.interval_sec}s"
        )

    def stop(self) -> None:
        """Remove the interval job. Idempotent."""
        try:
            self._scheduler.remove_job(_JOB_ID)
            logger.info("Removed PositionReconcilerJob from scheduler")
        except Exception:
            pass
