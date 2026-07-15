"""Redis client for pub/sub and caching.

Provides async interface to Redis Streams for event publishing
and pub/sub functionality.
"""

from typing import Any, Callable, Dict, Optional

import redis.asyncio as redis
from loguru import logger
from pydantic import Field
from pydantic_settings import BaseSettings as PydanticBaseSettings


class RedisConfig(PydanticBaseSettings):
    """Redis configuration settings.

    Per ADR-011: the two-image deployment model means the active
    connection is selected at image build time (env var ``MODE=testnet|live``
    on the ``Settings`` root); the config carries a single direct set of
    host/port fields, not a per-mode pair. Env-var binding:

    - Standalone construction: ``REDIS_HOST`` / ``REDIS_PORT``
      (prefix ``redis_``).
    - Nested in ``Settings``: ``REDIS__HOST`` / ``REDIS__PORT``
      (``env_nested_delimiter = "__"``).

    The ``db`` field is a within-mode logical db number (not a
    cross-mode identifier) and stays a regular field. The
    ``trading_testnet`` / ``trading_live`` cross-mode db-index split
    was rejected by ADR-006 § Decision 1; the topology is the identity.

    The image's connection is fixed at build time — there is no
    runtime mode flag flip on the config (T-034c deleted the prior
    shim under ADR-011).
    """

    host: str = Field(
        default="localhost", description="Redis host (set at image build)"
    )
    port: int = Field(default=6379, description="Redis port (set at image build)")

    db: int = Field(
        default=0, description="Redis logical database number (within-mode)"
    )
    password: Optional[str] = Field(default=None, description="Redis password")

    # Connection settings
    socket_timeout: int = Field(default=5, description="Socket timeout in seconds")
    socket_connect_timeout: int = Field(
        default=5, description="Socket connect timeout in seconds"
    )
    retry_on_timeout: bool = Field(default=True, description="Retry on timeout")
    decode_responses: bool = Field(
        default=True, description="Decode responses to strings"
    )
    max_pool_size: int = Field(
        default=50,
        description=(
            "Maximum Redis connection pool size. Must exceed the number of "
            "concurrent blocked XREADGROUP consumers plus headroom for "
            "publishes and cache reads."
        ),
    )
    pool_timeout: float = Field(
        default=20.0,
        description=(
            "Seconds to wait for a free pooled connection before failing "
            "(BlockingConnectionPool timeout)"
        ),
    )

    @property
    def url(self) -> str:
        """Get Redis connection URL for the active mode."""
        auth = f":{self.password}@" if self.password else ""
        return f"redis://{auth}{self.host}:{self.port}/{self.db}"

    class Config:
        env_prefix = "redis_"
        env_nested_delimiter = "__"


class RedisClient:
    """Async Redis client wrapper backed by a shared connection pool."""

    def __init__(
        self,
        config: RedisConfig,
    ):
        """Initialize Redis client wrapper (pool is opened in :meth:`connect`)."""
        self.config = config
        self._pool: Optional[redis.BlockingConnectionPool] = None
        self.client: Optional[redis.Redis] = None
        self.is_connected = False

    @property
    def pool(self) -> redis.BlockingConnectionPool:
        """The underlying connection pool.

        Raises:
            RuntimeError: If accessed before :meth:`connect` or after
                :meth:`disconnect`.
        """
        if self._pool is None:
            raise RuntimeError("Redis connection pool not initialized")
        return self._pool

    async def connect(self) -> bool:
        """Open the connection pool and verify connectivity.

        Uses :class:`~redis.asyncio.BlockingConnectionPool` so callers wait
        for a free connection when every slot is held by a blocked
        ``XREADGROUP`` consumer, instead of failing immediately with
        ``Too many connections``.

        Returns:
            True if successful, False otherwise
        """
        try:
            if not self._pool:
                self._pool = redis.BlockingConnectionPool.from_url(
                    self.config.url,
                    decode_responses=self.config.decode_responses,
                    max_connections=self.config.max_pool_size,
                    timeout=self.config.pool_timeout,
                    socket_connect_timeout=self.config.socket_connect_timeout,
                    socket_keepalive=True,
                    retry_on_timeout=self.config.retry_on_timeout,
                )
                self.client = redis.Redis(connection_pool=self._pool)

            assert self.client is not None
            await self.client.ping()
            self.is_connected = True
            logger.info(
                "Connected to Redis at {}:{} (pool size={}, timeout={})",
                self.config.host,
                self.config.port,
                self.config.max_pool_size,
                self.config.pool_timeout,
            )
            return True

        except Exception as e:
            logger.error(f"Failed to connect to Redis: {e}")
            await self._teardown()
            return False

    async def disconnect(self) -> None:
        """Close the Redis client and drain the connection pool."""
        await self._teardown()
        logger.info("Disconnected from Redis")

    async def _teardown(self) -> None:
        if self.client is not None:
            await self.client.aclose()
            self.client = None
        if self._pool is not None:
            await self._pool.disconnect()
            self._pool = None
        self.is_connected = False

    async def health_check(self) -> Dict[str, Any]:
        """Check Redis server health.

        Returns:
            Dictionary with health status
        """
        if not self.is_connected or not self.client:
            return {
                "status": "error",
                "message": "Not connected",
                "connected": False,
            }

        try:
            result = await self.client.ping()
            info = await self.client.info()

            return {
                "status": "ok",
                "connected": True,
                "ping": result,
                "version": info.get("redis_version", "unknown"),
                "used_memory_mb": info.get("used_memory", 0) / (1024 * 1024),
                "connected_clients": info.get("connected_clients", 0),
            }
        except Exception as e:
            logger.error(f"Redis health check failed: {e}")
            return {
                "status": "error",
                "message": str(e),
                "connected": False,
            }

    async def xadd(
        self, stream_key: str, data: Dict[str, str], max_len: int = 1000
    ) -> Optional[str]:
        """Add entry to Redis Stream.

        Args:
            stream_key: Stream key (e.g., "market_data:BTCUSDT")
            data: Dictionary of field:value pairs
            max_len: Maximum stream length (older entries trimmed)

        Returns:
            Entry ID if successful, None otherwise
        """
        if not self.is_connected or not self.client:
            logger.warning(f"Redis not connected, cannot add to stream {stream_key}")
            return None

        try:
            entry_id: Optional[str] = await self.client.xadd(
                stream_key, data, maxlen=max_len, approximate=True
            )
            return entry_id
        except Exception as e:
            logger.error(f"Error adding to Redis stream {stream_key}: {e}")
            return None

    async def xread(
        self,
        streams: Dict[str, str],
        count: int = 10,
        block: int = 1000,
    ) -> Optional[list]:
        """Read from Redis Streams.

        Args:
            streams: Dictionary of {stream_key: stream_id}
            count: Number of messages to read
            block: Block timeout in milliseconds (0 = never block)

        Returns:
            List of entries or None on error
        """
        if not self.is_connected or not self.client:
            logger.warning("Redis not connected, cannot read streams")
            return None

        try:
            result: Optional[list] = await self.client.xread(
                streams, count=count, block=block
            )
            return result
        except Exception as e:
            logger.error(f"Error reading from Redis streams: {e}")
            return None

    async def xgroup_create(
        self,
        stream: str,
        group: str,
        *,
        id: str = "0",
        mkstream: bool = True,
    ) -> None:
        """Create a consumer group on a stream."""
        if not self.is_connected or not self.client:
            raise RuntimeError("Redis not connected")
        await self.client.xgroup_create(stream, group, id=id, mkstream=mkstream)

    async def xreadgroup(
        self,
        group: str,
        consumer: str,
        streams: Dict[str, str],
        *,
        count: int = 10,
        block: int = 1000,
    ) -> list:
        """Read from streams via a consumer group."""
        if not self.is_connected or not self.client:
            raise RuntimeError("Redis not connected")
        result: list = await self.client.xreadgroup(
            group, consumer, streams, count=count, block=block
        )
        return result

    async def xack(self, stream: str, group: str, *message_ids: str) -> int:
        """Acknowledge one or more stream messages."""
        if not self.is_connected or not self.client:
            raise RuntimeError("Redis not connected")
        acked: int = await self.client.xack(stream, group, *message_ids)
        return acked

    async def set(self, key: str, value: str, ex: Optional[int] = None) -> bool:
        """Set a key-value pair.

        Args:
            key: Redis key
            value: Value to set
            ex: Expiration time in seconds (optional)

        Returns:
            True if successful
        """
        if not self.is_connected or not self.client:
            logger.warning(f"Redis not connected, cannot set key {key}")
            return False

        try:
            await self.client.set(key, value, ex=ex)
            return True
        except Exception as e:
            logger.error(f"Error setting key {key}: {e}")
            return False

    async def get(self, key: str) -> Optional[str]:
        """Get a key value.

        Args:
            key: Redis key

        Returns:
            Value or None if not found
        """
        if not self.is_connected or not self.client:
            logger.warning(f"Redis not connected, cannot get key {key}")
            return None

        try:
            return await self.client.get(key)
        except Exception as e:
            logger.error(f"Error getting key {key}: {e}")
            return None

    async def publish(self, channel: str, message: str) -> int:
        """Publish message to channel.

        Args:
            channel: Channel name
            message: Message to publish

        Returns:
            Number of subscribers that received the message
        """
        if not self.is_connected or not self.client:
            logger.warning(f"Redis not connected, cannot publish to {channel}")
            return 0

        try:
            return await self.client.publish(channel, message)
        except Exception as e:
            logger.error(f"Error publishing to channel {channel}: {e}")
            return 0

    async def subscribe(self, channels: list, callback: Callable) -> None:
        """Subscribe to channels.

        Args:
            channels: List of channel names to subscribe to
            callback: Async callback function(channel, message)
        """
        if not self.is_connected or not self.client:
            logger.error("Redis not connected, cannot subscribe")
            return

        try:
            pubsub = self.client.pubsub()
            await pubsub.subscribe(*channels)
            logger.info(f"Subscribed to channels: {channels}")

            async for message in pubsub.listen():
                if message["type"] == "message":
                    await callback(message["channel"], message["data"])

        except Exception as e:
            logger.error(f"Error subscribing to channels: {e}")
        finally:
            await pubsub.close()


# Global Redis client instance
_redis_client: Optional[RedisClient] = None


def get_redis_client() -> Optional[RedisClient]:
    """Get the global Redis client instance."""
    return _redis_client


def init_redis(
    config: RedisConfig,
) -> RedisClient:
    """Initialize Redis client.

    Args:
        host: Redis host
        port: Redis port
        db: Redis database
        password: Redis password (optional)

    Returns:
        True if successful
    """
    global _redis_client

    _redis_client = RedisClient(config)
    return _redis_client


async def close_redis() -> None:
    """Close Redis connection."""
    global _redis_client

    if _redis_client:
        await _redis_client.disconnect()
        _redis_client = None
