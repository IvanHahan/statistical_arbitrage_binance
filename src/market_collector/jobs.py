"""Scheduled jobs owned by the market collector (T-025; see ADR-008)."""

from __future__ import annotations

from src.services.market_collector_service import MarketCollectorService
from src.scheduler.base import BaseJob
from src.utils.logging import logger


class MarketCollectorRestartJob(BaseJob):
    """Periodically calls :meth:`MarketCollectorService.restart`."""

    @property
    def job_id(self) -> str:
        return "market_collector_restart"

    def __init__(
        self,
        collector_service: MarketCollectorService,
        interval_sec: float,
    ) -> None:
        super().__init__()
        self._collector_service = collector_service
        self._interval_sec = float(interval_sec)

    @property
    def interval_sec(self) -> float:
        return self._interval_sec

    async def run(self) -> None:
        logger.info(
            f"MarketCollectorRestartJob tick: interval={self._interval_sec}s "
            f"collector_running={self._collector_service.is_collecting} "
            f"collector_symbols={self._collector_service.symbols}"
        )
        try:
            await self._collector_service.restart()
            logger.info("MarketCollectorRestartJob tick completed")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"MarketCollectorRestartJob.run: restart failed: {exc}")
