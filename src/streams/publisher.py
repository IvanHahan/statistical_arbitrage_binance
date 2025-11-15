"""Redis stream publisher for event-driven architecture.

Provides interface for publishing events to Redis Streams.
"""

import asyncio
import uuid
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

from loguru import logger

from src.infra.redis_client import RedisClient, get_redis_client


class BasePublisher(ABC):
    """Abstract base class for stream publishers."""

    @abstractmethod
    async def publish(
        self,
        stream: str,
        data: Dict[str, Any],
    ) -> Optional[str]:
        """Publish event to a stream.

        Args:
            stream: Stream identifier
            data: Dictionary of event data

        Returns:
            Entry ID if successful, None otherwise
        """
        pass


class RedisPublisher(BasePublisher):
    """Publisher for Redis Streams."""

    def __init__(self, redis_client: Optional[RedisClient] = None):
        """Initialize stream publisher.

        Args:
            redis_client: Optional Redis client instance (uses global if not provided)
        """
        self.redis_client = redis_client

    async def publish(
        self,
        stream: str,
        data: Dict[str, Any] | str,
    ) -> Optional[str]:
        """Publish event to a Redis stream.

        Args:
            stream: Redis stream key
            data: Dictionary of event data (all values converted to strings)

        Returns:
            Stream entry ID if successful, None otherwise
        """
        client = self.redis_client or await get_redis_client()
        if not client:
            logger.error(f"Redis client not available for stream {stream}")
            return None

        # Convert all values to strings for Redis
        if isinstance(data, str):
            data = {"data": data}
        return await client.xadd(stream, data)


class AsyncQueuePublisher(BasePublisher):
    """Publisher for asyncio queues."""

    def __init__(self):
        """Initialize queue publisher.

        Creates a dictionary of queues indexed by stream name.
        """
        self.queues: Dict[str, asyncio.Queue] = {}

    async def publish(
        self,
        stream: str,
        data: Dict[str, Any],
    ) -> Optional[str]:
        """Publish event to an asyncio queue.

        Args:
            stream: Queue identifier
            data: Dictionary of event data

        Returns:
            Generated entry ID, None if queue operation fails
        """
        try:
            # Create queue if it doesn't exist
            if stream not in self.queues:
                self.queues[stream] = asyncio.Queue()

            # Generate a unique entry ID
            entry_id = str(uuid.uuid4())

            # Put data on the queue
            await self.queues[stream].put({"id": entry_id, "data": data})
            return entry_id

        except Exception as e:
            logger.error(f"Error publishing to queue {stream}: {e}")
            return None

    async def get_queue(self, stream: str) -> Optional[asyncio.Queue]:
        """Get queue for a stream.

        Args:
            stream: Stream identifier

        Returns:
            asyncio.Queue or None if doesn't exist
        """
        return self.queues.get(stream)
