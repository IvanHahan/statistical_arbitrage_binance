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

    Per ADR-006: the config carries an explicit per-mode host/port pair
    (``testnet_*`` / ``live_*``) plus a ``testnet: bool`` flag the runner
    flips on ``Runner.switch_mode``. The legacy single ``host`` / ``port``
    attributes are kept as derived ``@property`` views that read from
    the active pair — same external contract, real per-mode state
    underneath. Env-var binding uses the project-wide
    ``env_nested_delimiter = "__"`` (ADR-005 § Decision 2):

    - ``REDIS__TESTNET_HOST`` / ``REDIS__TESTNET_PORT``
    - ``REDIS__LIVE_HOST`` / ``REDIS__LIVE_PORT``

    The ``db`` field is a within-mode logical db number (not a
    cross-mode identifier) and stays a regular field. The
    ``trading_testnet`` / ``trading_live`` cross-mode db-index split
    was rejected by ADR-006 § Decision 1; the topology is the identity.

    Only the runner should write ``self.testnet``; all other code reads
    the derived properties.
    """

    testnet_host: str = Field(
        default="localhost", description="Redis host (testnet mode)"
    )
    testnet_port: int = Field(
        default=6379, description="Redis port (testnet mode)"
    )
    live_host: str = Field(
        default="localhost", description="Redis host (live mode)"
    )
    live_port: int = Field(
        default=6380, description="Redis port (live mode)"
    )
    testnet: bool = Field(
        default=True,
        description=(
            "Active mode flag. Runner is the only legitimate writer; "
            "all other code reads host/port/url (derived)."
        ),
    )

    db: int = Field(default=0, description="Redis logical database number (within-mode)")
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

    @property
    def host(self) -> str:
        """Active host, derived from the testnet flag (ADR-006)."""
        return self.testnet_host if self.testnet else self.live_host

    @property
    def port(self) -> int:
        """Active port, derived from the testnet flag (ADR-006)."""
        return self.testnet_port if self.testnet else self.live_port

    @property
    def url(self) -> str:
        """Get Redis connection URL for the active mode."""
        auth = f":{self.password}@" if self.password else ""
        return f"redis://{auth}{self.host}:{self.port}/{self.db}"

    class Config:
        env_prefix = "redis_"
        env_nested_delimiter = "__"


class RedisClient:
    """Async Redis client wrapper for pub/sub and event streaming."""

    def __init__(
        self,
        config: RedisConfig,
    ):
        """Initialize Redis client.

        Args:
            host: Redis host
            port: Redis port
            db: Redis database number
            password: Redis password (optional)
            decode_responses: Return strings instead of bytes
        """
        self.config = config
        self.client: Optional[redis.Redis] = None
        self.is_connected = False

    async def connect(self) -> bool:
        """Connect to Redis server.

        Returns:
            True if successful, False otherwise
        """
        try:
            if not self.client:
                self.client = await redis.from_url(
                    (
                        f"redis://:{self.config.password}@{self.config.host}:{self.config.port}/{self.config.db}"
                        if self.config.password
                        else f"redis://{self.config.host}:{self.config.port}/{self.config.db}"
                    ),
                    decode_responses=self.config.decode_responses,
                    socket_connect_timeout=5,
                    socket_keepalive=True,
                )

            # Test connection
            await self.client.ping()
            self.is_connected = True
            logger.info(f"Connected to Redis at {self.config.host}:{self.config.port}")
            return True

        except Exception as e:
            logger.error(f"Failed to connect to Redis: {e}")
            self.is_connected = False
            return False

    async def disconnect(self) -> None:
        """Disconnect from Redis server."""
        if self.client:
            await self.client.close()
            self.is_connected = False
            logger.info("Disconnected from Redis")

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
            entry_id = await self.client.xadd(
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
            result = await self.client.xread(streams, count=count, block=block)
            return result
        except Exception as e:
            logger.error(f"Error reading from Redis streams: {e}")
            return None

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
