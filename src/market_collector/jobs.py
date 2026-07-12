"""Scheduled jobs owned by the market collector controller (T-025; see ADR-008)."""

from __future__ import annotations

from src.scheduler.base import BaseJob
from src.services.market_collector_controller_service import (
    MarketCollectorControllerService,
)
from src.utils.logging import logger


class MarketCollectorRestartJob(BaseJob):
    """Periodically calls :meth:`MarketCollectorControllerService.restart`."""

    @property
    def job_id(self) -> str:
        return "market_collector_restart"

    def __init__(
        self,
        controller_service: MarketCollectorControllerService,
        interval_sec: float,
    ) -> None:
        super().__init__()
        self._controller_service = controller_service
        self._interval_sec = float(interval_sec)

    @property
    def interval_sec(self) -> float:
        return self._interval_sec

    async def run(self) -> None:
        collector = self._controller_service.market_collector
        logger.info(
            f"MarketCollectorRestartJob tick: interval={self._interval_sec}s "
            f"collector_running={collector.is_collecting} "
            f"collector_symbols={collector.symbols}"
        )
        try:
            await self._controller_service.restart()
            logger.info("MarketCollectorRestartJob tick completed")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"MarketCollectorRestartJob.run: restart failed: {exc}")
