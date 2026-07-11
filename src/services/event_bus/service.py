"""RedisEventBusService — installs the durable Redis Streams event bus."""

from __future__ import annotations

from typing import Any

from src.services.event_bus.in_memory import (
    EventHandler,
    Listener,
    reset_bus,
    set_bus,
)
from src.services.event_bus.redis_backend import RedisEventBus
from src.services.redis_service import RedisService
from src.services.service import Service

SERVICE_ID = "event_bus"


class RedisEventBusService(Service):
    """Owns the process-global :class:`RedisEventBus` lifecycle."""

    def __init__(self, redis_service: RedisService) -> None:
        super().__init__(service_id=SERVICE_ID, name="Event Bus")
        self.depends_on(redis_service)
        self._redis_service = redis_service
        self._bus: RedisEventBus | None = None

    @property
    def redis_service(self) -> RedisService:
        """The Redis service this bus depends on."""
        return self._redis_service

    @property
    def bus(self) -> RedisEventBus:
        """The Redis-backed event bus instance."""
        if self._bus is None:
            raise RuntimeError("RedisEventBusService.bus accessed while stopped")
        return self._bus

    def add_listener(
        self,
        name: str,
        event_type: str,
        handler: EventHandler,
    ) -> Listener:
        """Register a named subscriber on the running bus."""
        return self.bus.add_listener(name, event_type, handler)

    def remove_listener(self, listener: Listener) -> None:
        """Unsubscribe a previously registered listener."""
        self.bus.remove_listener(listener)

    def get_listeners(self) -> list[Listener]:
        """Return a snapshot of all registered listeners."""
        return self.bus.get_listeners()

    async def publish(self, event_type: str, payload: Any) -> None:  # noqa: ANN401
        """Publish an event and wait for the Redis write to complete."""
        await self.bus.publish(event_type, payload)

    async def on_start(self) -> None:
        self._bus = RedisEventBus(self._redis_service)
        set_bus(self._bus)
        self._mark_running()

    async def on_stop(self) -> None:
        if self._bus is not None:
            await self._bus.aclose()
            self._bus = None
        reset_bus()


__all__ = ["SERVICE_ID", "RedisEventBusService"]
