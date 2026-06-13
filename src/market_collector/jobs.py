"""Scheduled jobs owned by the market collector (T-025; see ADR-008).

The :class:`MarketCollectorRestartJob` is the canonical "add a new
job" example referenced by ADR-008 § Decision 4. The pre-T-025 code
scheduled ``MarketDataCollector.restart`` via an inline
``apscheduler.add_job(...)`` call in ``Runner._schedule()``; that
call is replaced by registering this job with the unified
:class:`src.scheduler.Scheduler`.
"""

from __future__ import annotations

import logging

from src.market_collector.collector import MarketDataCollector
from src.scheduler.base import BaseJob

logger = logging.getLogger(__name__)


class MarketCollectorRestartJob(BaseJob):
    """Periodically calls :meth:`MarketDataCollector.restart`.

    The restart rediscovers the active symbol set (positions +
    strategies) and resubscribes the WebSocket only when the set
    changes. See ``MarketDataCollector.restart`` for the full
    contract. ADR-008 § Decision 4 makes this the canonical
    "add a new scheduled job" example — the only thing the runner
    learns about the job is its ``job_id`` and ``interval_sec``.

    Attributes:
        job_id: ``"market_collector_restart"`` (used as the
            :class:`apscheduler.schedulers.asyncio.AsyncIOScheduler`
            job id; see ADR-008 § Decision 1).
        interval_sec: read from
            ``config.market_collector.rediscover_interval_sec``.
    """

    @property
    def job_id(self) -> str:
        return "market_collector_restart"

    def __init__(
        self,
        collector: MarketDataCollector,
        interval_sec: float,
    ) -> None:
        super().__init__()
        self._collector = collector
        self._interval_sec = float(interval_sec)

    @property
    def interval_sec(self) -> float:
        return self._interval_sec

    async def run(self) -> None:
        """Run one restart tick. Delegates to ``MarketDataCollector.restart``."""
        try:
            await self._collector.restart()
        except Exception as exc:  # noqa: BLE001
            # Restart failures are transient (Redis blip, WS reconnect
            # storm). Log and let the next tick retry. The collector
            # itself handles its own reconnect loop on the WS side;
            # we just want the scheduled discovery to keep going.
            logger.warning(
                "MarketCollectorRestartJob.run: restart failed: %s", exc
            )
