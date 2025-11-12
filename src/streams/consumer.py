"""Stream consumers for event processing.

Provides consumers for Redis Streams and asyncio queues.
"""

import asyncio
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, Optional

from loguru import logger

from src.infra.redis_client import RedisClient, get_redis_client


class BaseConsumer(ABC):
    """Abstract base class for stream consumers."""

    @abstractmethod
    async def consume(
        self,
        stream: str,
        callback: Callable[[Dict[str, Any]], None],
        last_id: str = "$",
    ) -> None:
        """Consume events from a stream.

        Args:
            stream: Stream identifier
            callback: Async callback function to process events
            last_id: Starting position ("$" for new messages, "0" for all)
        """
        pass


class RedisConsumer(BaseConsumer):
    """Consumer for Redis Streams with consumer group support."""

    def __init__(
        self,
        consumer_group: str = "default",
        consumer_id: Optional[str] = None,
        redis_client: Optional[RedisClient] = None,
    ):
        """Initialize Redis consumer.

        Args:
            consumer_group: Consumer group name for multiple consumers
            consumer_id: Unique consumer ID (auto-generated if not provided)
            redis_client: Optional Redis client instance (uses global if not provided)
        """
        self.redis_client = redis_client
        self.consumer_group = consumer_group
        self.consumer_id = consumer_id or f"consumer-{id(self)}"

    async def consume(
        self,
        stream: str,
        callback: Callable[[Dict[str, Any]], None],
        last_id: str = "$",
        block_ms: int = 1000,
        count: int = 10,
    ) -> None:
        """Consume events from Redis Stream with consumer group.

        Multiple consumers with the same group will share messages.
        Each consumer gets a subset of messages.

        Args:
            stream: Redis stream key
            callback: Async callback function to process events
            last_id: Starting position (ignored when using consumer groups)
            block_ms: Block timeout in milliseconds
            count: Number of messages to read per batch
        """
        client = self.redis_client or await get_redis_client()
        if not client:
            logger.error("Redis client not available for consuming")
            return

        logger.info(
            f"Starting to consume Redis stream: {stream} "
            f"(group={self.consumer_group}, id={self.consumer_id})"
        )

        try:
            # Create consumer group if it doesn't exist
            try:
                await client.client.xgroup_create(stream, self.consumer_group, id="0")
            except Exception as e:
                # Group already exists or other error
                if "BUSYGROUP" not in str(e):
                    logger.warning(f"Could not create consumer group: {e}")

            while True:
                # Read from stream using consumer group
                try:
                    result = await client.client.xreadgroup(
                        groupname=self.consumer_group,
                        consumername=self.consumer_id,
                        streams={stream: ">"},
                        count=count,
                        block=block_ms,
                    )

                    if result:
                        # result is list of [stream_key, messages]
                        for stream_key, messages in result:
                            for message_id, data in messages:
                                try:
                                    # Convert bytes to dict if needed
                                    if isinstance(data, dict):
                                        event_data = data
                                    else:
                                        event_data = dict(data)

                                    # Call callback with event data
                                    await callback(event_data)

                                    # Mark message as processed
                                    await client.client.xack(
                                        stream, self.consumer_group, message_id
                                    )

                                except Exception as e:
                                    logger.error(
                                        f"Error processing message {message_id}: {e}"
                                    )

                except asyncio.TimeoutError:
                    # No messages available, continue waiting
                    continue
                except Exception as e:
                    logger.error(f"Error reading from stream {stream}: {e}")
                    await asyncio.sleep(0.1)  # Back off before retrying

        except Exception as e:
            logger.error(f"Error consuming from Redis stream {stream}: {e}")
        finally:
            logger.info(
                f"Stopped consuming Redis stream: {stream} "
                f"(group={self.consumer_group}, id={self.consumer_id})"
            )


class AsyncQueueConsumer(BaseConsumer):
    """Consumer for asyncio queues with multi-consumer support."""

    def __init__(self):
        """Initialize queue consumer."""
        # Shared queues indexed by stream
        self.queues: Dict[str, asyncio.Queue] = {}
        # Consumer queues indexed by (stream, consumer_id)
        self.consumer_queues: Dict[tuple, asyncio.Queue] = {}
        self.tasks: Dict[str, asyncio.Task] = {}

    async def consume(
        self,
        stream: str,
        callback: Callable[[Dict[str, Any]], None],
        last_id: str = "$",
        consumer_id: Optional[str] = None,
        queue: Optional[asyncio.Queue] = None,
    ) -> None:
        """Consume events from asyncio queue.

        Compatible API with RedisConsumer for easy switching.

        Args:
            stream: Queue identifier
            callback: Async callback function to process events
            last_id: Starting position (ignored for queue consumer)
            consumer_id: Unique consumer ID (auto-generated if not provided)
            queue: asyncio.Queue to consume from (required for async queue)
        """
        if queue is None:
            # If queue not provided, check if it's already registered
            if stream not in self.queues:
                logger.error(
                    f"No queue provided and none registered for stream {stream}"
                )
                return
            queue = self.queues[stream]

        await self.start_consuming(queue, stream, callback, consumer_id)

    async def start_consuming(
        self,
        queue: asyncio.Queue,
        stream: str,
        callback: Callable[[Dict[str, Any]], None],
        consumer_id: Optional[str] = None,
    ) -> str:
        """Start consuming from a queue.

        Multiple consumers can consume from the same stream queue.
        Each consumer gets a copy of each message.

        Args:
            queue: asyncio.Queue to consume from
            stream: Stream identifier (for logging)
            callback: Async callback function to process events
            consumer_id: Unique consumer ID (auto-generated if not provided)

        Returns:
            Consumer ID
        """
        cid = consumer_id or f"consumer-{id(self)}-{len(self.consumer_queues)}"

        # Store the shared queue
        if stream not in self.queues:
            self.queues[stream] = queue

        # Create a personal queue for this consumer
        consumer_key = (stream, cid)
        self.consumer_queues[consumer_key] = asyncio.Queue()

        # Start consuming in background
        task_id = f"{stream}:{cid}"
        task = asyncio.create_task(
            self._consume_queue(
                self.consumer_queues[consumer_key],
                stream,
                callback,
                cid,
            )
        )
        self.tasks[task_id] = task

        # Start a broadcaster task if not already running
        broadcaster_id = f"{stream}:broadcaster"
        if broadcaster_id not in self.tasks:
            broadcaster_task = asyncio.create_task(self._broadcast_queue(queue, stream))
            self.tasks[broadcaster_id] = broadcaster_task

        logger.info(f"Started consuming queue {stream} with consumer {cid}")
        return cid

    async def _broadcast_queue(
        self,
        shared_queue: asyncio.Queue,
        stream: str,
    ) -> None:
        """Broadcast messages from shared queue to all consumers.

        Args:
            shared_queue: The shared queue to read from
            stream: Stream identifier (for logging)
        """
        logger.info(f"Started broadcaster for stream: {stream}")

        try:
            while True:
                try:
                    # Get event from shared queue with timeout
                    event = await asyncio.wait_for(shared_queue.get(), timeout=1.0)

                    # Broadcast to all consumers
                    for (s, cid), consumer_queue in self.consumer_queues.items():
                        if s == stream:
                            try:
                                await consumer_queue.put(event)
                            except Exception as e:
                                logger.error(
                                    f"Error broadcasting to consumer {cid}: {e}"
                                )

                    shared_queue.task_done()

                except asyncio.TimeoutError:
                    continue

        except Exception as e:
            logger.error(f"Error in broadcaster for stream {stream}: {e}")
        finally:
            logger.info(f"Stopped broadcaster for stream: {stream}")

    async def _consume_queue(
        self,
        consumer_queue: asyncio.Queue,
        stream: str,
        callback: Callable[[Dict[str, Any]], None],
        consumer_id: str,
    ) -> None:
        """Internal method to consume from consumer queue.

        Args:
            consumer_queue: Personal queue for this consumer
            stream: Stream identifier (for logging)
            callback: Async callback function to process events
            consumer_id: Consumer identifier
        """
        logger.info(f"Starting to consume queue {stream} (consumer: {consumer_id})")

        try:
            while True:
                try:
                    # Get event from consumer queue with timeout
                    event = await asyncio.wait_for(consumer_queue.get(), timeout=1.0)

                    try:
                        # Extract data from event
                        event_data = event.get("data", {})
                        await callback(event_data)

                    except Exception as e:
                        logger.error(
                            f"Error processing event from {stream} (consumer: {consumer_id}): {e}"
                        )
                    finally:
                        consumer_queue.task_done()

                except asyncio.TimeoutError:
                    continue

        except Exception as e:
            logger.error(
                f"Error consuming from queue {stream} (consumer: {consumer_id}): {e}"
            )
        finally:
            logger.info(f"Stopped consuming queue {stream} (consumer: {consumer_id})")

    async def stop_consuming(self, stream: str, consumer_id: str) -> None:
        """Stop consuming from a stream.

        Args:
            stream: Stream identifier
            consumer_id: Consumer identifier
        """
        # Stop consumer task
        task_id = f"{stream}:{consumer_id}"
        if task_id in self.tasks:
            self.tasks[task_id].cancel()
            try:
                await self.tasks[task_id]
            except asyncio.CancelledError:
                pass
            del self.tasks[task_id]

        # Remove consumer queue
        consumer_key = (stream, consumer_id)
        if consumer_key in self.consumer_queues:
            del self.consumer_queues[consumer_key]

        logger.info(f"Stopped consuming queue {stream} (consumer: {consumer_id})")

    async def stop_all(self) -> None:
        """Stop all consuming tasks."""
        # Get all task IDs before modifying
        task_ids = list(self.tasks.keys())

        for task_id in task_ids:
            # Only cancel consumer tasks, not broadcasters
            if ":broadcaster" not in task_id:
                stream, consumer_id = task_id.rsplit(":", 1)
                await self.stop_consuming(stream, consumer_id)

        # Stop broadcasters last
        for task_id in list(self.tasks.keys()):
            if ":broadcaster" in task_id:
                self.tasks[task_id].cancel()
                try:
                    await self.tasks[task_id]
                except asyncio.CancelledError:
                    pass
                del self.tasks[task_id]
