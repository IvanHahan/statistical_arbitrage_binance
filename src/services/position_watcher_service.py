"""Watches position lifecycle events and drives the risk manager."""

from __future__ import annotations

from src.position_manager.base import BasePositionManager
from src.services.event_bus import EventType
from src.services.event_bus.in_memory import Listener
from src.services.event_bus.service import RedisEventBusService
from src.services.risk_manager_service import RiskManagerService
from src.services.service import Service
from src.utils.logging import logger

SERVICE_ID = "position_watcher"


class PositionWatcherService(Service):
    """Start/stop and refresh :class:`RiskManagerService` from position events.

    Listens for ``POSITION_OPENED`` and ``POSITION_CLOSED`` on the event bus.
    When at least one position is open the risk manager is started (if enabled)
    and its symbol set is synced to the open-position universe. When the last
    position closes the risk manager is stopped.
    """

    def __init__(
        self,
        *,
        position_manager: BasePositionManager,
        risk_manager_service: RiskManagerService,
        event_bus_service: RedisEventBusService,
    ) -> None:
        super().__init__(service_id=SERVICE_ID, name="Position Watcher")
        self.depends_on(event_bus_service)
        self.position_manager = position_manager
        self._risk_manager = risk_manager_service
        self._event_bus_service = event_bus_service
        self._listeners: list[Listener] = []

    async def should_start(self) -> bool:
        return True

    async def on_start(self) -> None:
        for event_type in (EventType.POSITION_OPENED, EventType.POSITION_CLOSED):
            self._listeners.append(
                self._event_bus_service.add_listener(
                    self.name,
                    event_type,
                    self._on_position_lifecycle_event,
                )
            )
        await self.refresh_risk_manager()
        self._mark_running()
        logger.info("PositionWatcherService started")

    async def on_stop(self) -> None:
        for listener in list(self._listeners):
            self._event_bus_service.remove_listener(listener)
        self._listeners.clear()
        logger.info("PositionWatcherService stopped")

    async def _on_position_lifecycle_event(self, payload: dict) -> None:
        await self.refresh_risk_manager()

    async def refresh_risk_manager(self) -> None:
        """Sync risk-manager lifecycle and symbols to current open positions."""
        if not self._risk_manager.config.enabled:
            logger.debug("Risk manager disabled; skipping refresh")
            return

        has_open = await self.position_manager.has_active_positions()
        if not has_open:
            if self._risk_manager.is_running:
                logger.info(
                    "No open positions; stopping RiskManagerService"
                )
                await self._risk_manager.stop()
            return

        symbols = await self.position_manager.get_active_symbols()
        if not self._risk_manager.is_running:
            logger.info(
                "Open positions detected; starting RiskManagerService "
                f"for symbols={sorted(symbols)}"
            )
            await self._risk_manager.start()

        self._risk_manager.sync_symbols(symbols)
        await self._risk_manager.prune_stale_position_state()
        logger.debug(
            "RiskManagerService refreshed: symbols={}",
            sorted(self._risk_manager.symbols),
        )


__all__ = ["SERVICE_ID", "PositionWatcherService"]
