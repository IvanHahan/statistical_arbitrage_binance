"""RedisService — owns the shared Redis connection pool lifecycle."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.infra.redis_client import RedisClient
from src.services.service import Service, ServiceStatus

if TYPE_CHECKING:
    from redis.asyncio import ConnectionPool


class RedisService(Service):
    """Owns the shared :class:`~src.infra.redis_client.RedisClient` lifecycle.

    Not a loop-owner — overrides :meth:`start` / :meth:`stop` directly
    since opening and closing a pool is a point-in-time action.

    The client wrapper is constructed earlier (by ``Runner`` via
    :func:`~src.infra.redis_client.init_redis`); this service opens and
    closes the underlying :class:`redis.asyncio.ConnectionPool` via
    :meth:`~src.infra.redis_client.RedisClient.connect` and
    :meth:`~src.infra.redis_client.RedisClient.disconnect`.
    """

    def __init__(self, client: RedisClient) -> None:
        """Initialize the service with an existing client handle.

        Args:
            client: The shared :class:`RedisClient` instance (typically
                ``runner.redis``).
        """
        super().__init__(service_id="redis", name="Redis")
        self._client = client

    @property
    def client(self) -> RedisClient:
        """The shared Redis client wrapper."""
        return self._client

    @property
    def pool(self) -> "ConnectionPool":
        """The underlying Redis connection pool."""
        return self._client.pool

    def require_client(self) -> RedisClient:
        """Return the connected client wrapper.

        Raises:
            RuntimeError: If the service is not running or Redis is
                disconnected.
        """
        if self.status != ServiceStatus.RUNNING:
            raise RuntimeError("Redis service not running")
        if not self._client.is_connected:
            raise RuntimeError("Redis client not connected")
        return self._client

    async def _run(self) -> None:
        """Unused — RedisService uses start/stop overrides."""
        raise NotImplementedError("RedisService uses start/stop overrides")

    async def start(self) -> None:
        """Open the connection pool. Idempotent."""
        if self.status in (ServiceStatus.RUNNING, ServiceStatus.STARTING):
            return
        self._mark_starting()
        if not await self._client.connect():
            raise RuntimeError("Failed to connect to Redis")
        self._mark_running()

    async def stop(self) -> None:
        """Close the connection pool. Idempotent."""
        if self.status in (ServiceStatus.STOPPED, ServiceStatus.PAUSED):
            return
        await self._client.disconnect()
        self._mark_stopped()


__all__ = ["RedisService"]
