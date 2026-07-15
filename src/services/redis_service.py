"""RedisService — owns the shared Redis connection pool lifecycle."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.infra.redis_client import RedisClient
from src.services.service import Service

if TYPE_CHECKING:
    from redis.asyncio import BlockingConnectionPool


class RedisService(Service):
    """Owns the shared :class:`~src.infra.redis_client.RedisClient` lifecycle."""

    def __init__(self, client: RedisClient) -> None:
        super().__init__(service_id="redis", name="Redis")
        self._client = client

    @property
    def client(self) -> RedisClient:
        """The shared Redis client wrapper."""
        return self._client

    @property
    def pool(self) -> "BlockingConnectionPool":
        """The underlying Redis connection pool."""
        return self._client.pool

    def require_client(self) -> RedisClient:
        """Return the connected client wrapper."""
        if self.state != self.State.RUNNING:
            raise RuntimeError("Redis service not running")
        if not self._client.is_connected:
            raise RuntimeError("Redis client not connected")
        return self._client

    async def on_start(self) -> None:
        if not await self._client.connect():
            raise RuntimeError("Failed to connect to Redis")
        self._mark_running()

    async def on_stop(self) -> None:
        await self._client.disconnect()


__all__ = ["RedisService"]
