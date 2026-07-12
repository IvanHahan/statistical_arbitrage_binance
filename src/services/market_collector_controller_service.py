"""Orchestrates :class:`~src.services.market_collector_service.MarketCollectorService`."""

from __future__ import annotations

import asyncio
from typing import Any

from src.data_operations.positions import PositionCRUD
from src.services.market_collector_service import (
    MarketCollectorConfig,
    MarketCollectorService,
)
from src.services.postgres_service import PostgresService
from src.services.service import Service
from src.utils.logging import logger

SERVICE_ID = "market_collector_controller"


class MarketCollectorControllerService(Service):
    """Loads active-position symbols and drives the market collector.

    The collector itself only holds a symbol list and runs the WebSocket;
    this controller queries :class:`~src.data_operations.positions.PositionCRUD`,
    syncs symbols, and runs periodic rediscovery.
    """

    def __init__(
        self,
        config: MarketCollectorConfig,
        *,
        market_collector_service: MarketCollectorService,
        postgres_service: PostgresService,
    ) -> None:
        super().__init__(service_id=SERVICE_ID, name="Market Collector Controller")
        self._config = config
        self._collector = market_collector_service
        self._position_crud = PositionCRUD(postgres_service.pool)
        self.depends_on(market_collector_service)
        self.depends_on(postgres_service)
        self._rediscovery_task: asyncio.Task[None] | None = None

    @property
    def market_collector(self) -> MarketCollectorService:
        """The collector instance this controller manages."""
        return self._collector

    @property
    def position_crud(self) -> PositionCRUD:
        """CRUD used for active-position symbol discovery."""
        return self._position_crud

    async def should_start(self) -> bool:
        return await self._position_crud.has_active_positions()

    async def on_start(self) -> None:
        await self.restart()
        self._rediscovery_task = asyncio.create_task(
            self._rediscovery_loop(),
            name=f"{self.service_id}:rediscovery",
        )
        self._mark_running()

    async def on_stop(self) -> None:
        await self._cancel_task(self._rediscovery_task)
        self._rediscovery_task = None
        await self._collector.stop_collection()

    async def get_active_symbols(self) -> set[str]:
        """Return symbols from legs of all OPEN positions."""
        try:
            pm_symbols = await self._position_crud.get_symbols_for_active_positions()
            symbols = set(pm_symbols)
            logger.info(
                f"MarketCollectorController active-position symbols: "
                f"{sorted(symbols) if symbols else 'none'}"
            )
            return symbols
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Failed to query active position symbols: {exc}")
            return set()

    async def restart(self) -> None:
        """Reload symbols from open positions and restart the collector if changed."""
        new_symbols = sorted(await self.get_active_symbols())
        current_symbols = sorted(self._collector.symbols)

        logger.info(
            f"MarketCollectorController.restart: current={current_symbols or 'none'} "
            f"new={new_symbols or 'none'} "
            f"changed={new_symbols != current_symbols}"
        )

        if new_symbols != current_symbols:
            logger.info(
                f"Symbol restart: {current_symbols or 'none'} → "
                f"{new_symbols or 'none'}"
            )
            await self._collector.update_symbols(new_symbols)
        else:
            logger.debug("Symbol restart: no change")

        self._collector.evict_stale_cache_symbols(set(new_symbols))

    async def _rediscovery_loop(self) -> None:
        interval = float(self._config.rediscover_interval_sec)
        try:
            while True:
                await asyncio.sleep(interval)
                try:
                    await self.restart()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "MarketCollectorController rediscovery tick failed: {}", exc
                    )
        except asyncio.CancelledError:
            raise

    @staticmethod
    async def _cancel_task(task: asyncio.Task[Any] | None) -> None:
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


__all__ = ["SERVICE_ID", "MarketCollectorControllerService"]
