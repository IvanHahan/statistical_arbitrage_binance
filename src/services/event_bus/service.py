"""RedisEventBusService — installs the durable Redis Streams event bus."""

from __future__ import annotations

from src.services.event_bus.in_memory import reset_bus, set_bus
from src.services.event_bus.redis_backend import RedisEventBus
from src.services.redis_service import RedisService
from src.services.service import Service, ServiceStatus

SERVICE_ID = "event_bus"


class RedisEventBusService(Service):
    """Owns the process-global :class:`RedisEventBus` lifecycle.

    Depends on :class:`RedisService` for the shared ``redis.Redis``
    client. On :meth:`start`, builds the bus and installs it via
    :func:`~src.services.event_bus.in_memory.set_bus` so callers use
    :func:`~src.services.event_bus.in_memory.get_bus`. On :meth:`stop`, drains
    consumer tasks via :meth:`RedisEventBus.aclose` before the Redis
    pool is closed.
    """

    def __init__(self, redis_service: RedisService) -> None:
        """Initialize the service.

        Args:
            redis_service: The running Redis service that owns the
                connection pool.
        """
        super().__init__(service_id=SERVICE_ID, name="Event Bus")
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

    async def _run(self) -> None:
        """Unused — consumer tasks are owned by :class:`RedisEventBus`."""
        raise NotImplementedError("RedisEventBusService uses start/stop overrides")

    async def start(self) -> None:
        """Create the bus and install it as the process-global singleton."""
        if self.status == ServiceStatus.RUNNING:
            return
        self._mark_starting()
        raw_client = self._redis_service.client.client
        if raw_client is None:
            raise RuntimeError("Redis client not connected")
        self._bus = RedisEventBus(raw_client)
        set_bus(self._bus)
        self._mark_running()

    async def stop(self) -> None:
        """Shut down consumer tasks and clear the global bus singleton."""
        if self._bus is not None:
            await self._bus.aclose()
            self._bus = None
        reset_bus()
        self._mark_stopped()


__all__ = ["SERVICE_ID", "RedisEventBusService"]
