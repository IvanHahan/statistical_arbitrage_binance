"""Stream consumers for event processing.

Provides consumers for Redis Streams and asyncio queues.
"""

import asyncio
import uuid
from abc import ABC
from collections import defaultdict
from typing import Any, Callable, Dict, Generic, List, Optional, TypeVar

from loguru import logger

from src.infra.redis_client import RedisClient

T = TypeVar("T")


class BaseConsumer(ABC, Generic[T]):
    """Abstract base class for stream consumers."""

    def __init__(self, parser: Optional[Callable[[Dict[str, Any]], T]] = None):
        super().__init__()
        self.parser = parser
        self._callbacks: Dict[str, List[Callable[[Dict[str, Any]], None]]] = (
            defaultdict(list)
        )
        self._consume_task: Optional[asyncio.Task] = None
        self.is_running = False

    def register_callback(
        self, stream_key: str, callback: Callable[[Dict[str, Any]], None]
    ) -> None:
        """Register a callback to be invoked on each consumed event.

        Args:
            callback: Async callback function accepting event data
        """
        self._callbacks[stream_key].append(callback)
        logger.debug(f"Registered callback: {callback.__name__}")

    def start(self) -> None:
        """Start consuming from streams."""
        raise NotImplementedError("start method must be implemented by subclasses")

    def stop(self) -> None:
        """Stop consuming from streams."""
        logger.info("Stopping stream consumer")
        self.is_running = False

        if self._consume_task:
            self._consume_task.cancel()

        logger.info("Stream consumer stopped")


class RedisStreamConsumer(BaseConsumer):
    """Generic consumer for Redis Streams.

    Type parameter T should be the parsed data type returned by the parser.
    """

    def __init__(
        self,
        redis_client: RedisClient,
        stream_keys: Dict[str, str],
        parser: Optional[Callable[[str, Dict[str, str]], T]] = None,
        consumer_group: Optional[str] = None,
        consumer_name: Optional[str] = None,
    ):
        """Initialize stream consumer.

        Args:
            redis_client: RedisClient instance
            stream_keys: Dict of {stream_key: last_id} to consume from
            parser: Function to parse stream entry (entry_id, data) -> T
            consumer_group: Optional consumer group name for load balancing
            consumer_name: Optional consumer name within group
        """
        super().__init__(parser=parser)
        self.redis_client = redis_client
        self.stream_keys = stream_keys
        self.parser = parser or (lambda data: data)  # type: ignore
        self.consumer_group = consumer_group or f"group-{uuid.uuid4().hex}"
        self.consumer_name = consumer_name or f"consumer-{uuid.uuid4().hex}"

        logger.info(f"RedisStreamConsumer initialized for {len(stream_keys)} stream(s)")
        if consumer_group:
            logger.info(
                f"Using consumer group: {consumer_group}, name: {consumer_name}"
            )

    def register_callback(
        self, stream_key: str, callback: Callable[[Dict[str, Any]], None]
    ) -> None:
        """Register a callback to be invoked on each consumed event.

        Args:
            callback: Async callback function accepting event data
        """
        self.stream_keys[stream_key] = ">"  # Start from new messages in consumer group
        super().register_callback(stream_key, callback)

    def start(self) -> None:
        """Start consuming from streams."""
        if self.is_running:
            logger.warning("Stream consumer already running")
            return

        self.is_running = True

        # Start consuming task
        self._consume_task = asyncio.create_task(self._consume_loop())
        logger.info("Started stream consumer")

    async def _create_consumer_groups(self) -> None:
        """Create consumer groups for all streams."""
        for stream_key in self.stream_keys.keys():
            try:
                # Try to create group (will fail if already exists)
                await self.redis_client.client.xgroup_create(
                    stream_key,
                    self.consumer_group,
                    id="0",
                    mkstream=True,
                )
                logger.info(
                    f"Created consumer group '{self.consumer_group}' for stream '{stream_key}'"
                )
            except Exception as e:
                # Group likely already exists, which is fine
                logger.debug(
                    f"Consumer group '{self.consumer_group}' already exists for '{stream_key}': {e}"
                )

    async def _consume_loop(self) -> None:
        # Create consumer group if specified
        if self.consumer_group:
            await self._create_consumer_groups()

        """Main consumption loop."""
        while self.is_running:
            try:
                # Read from streams
                if self.consumer_group:
                    # Use consumer group for load-balanced consumption
                    result = await self._read_from_group()
                else:
                    # Simple stream reading without groups
                    result = await self.redis_client.xread(
                        self.stream_keys, count=100, block=1000
                    )

                if result:
                    await self._process_messages(result)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in consume loop: {str(e)}", exc_info=True)
                await asyncio.sleep(1)  # Back off on error

    async def _read_from_group(self) -> Optional[list]:
        """Read from streams using consumer group.

        Returns:
            List of stream messages or None
        """
        try:
            # Read messages for this consumer in the group
            result = await self.redis_client.client.xreadgroup(
                self.consumer_group,
                self.consumer_name,
                self.stream_keys,
                count=100,
                block=1000,
            )
            return result
        except Exception as e:
            logger.error(f"Error reading from consumer group: {str(e)}")
            return None

    async def _process_messages(self, messages: list) -> None:
        """Process messages from streams.

        Args:
            messages: List of [stream_key, [(entry_id, data), ...]] tuples
        """
        for stream_key, entries in messages:
            for entry_id, data in entries:
                try:
                    # Parse using the provided parser function
                    parsed_data = self.parser(data)

                    # Update last processed ID for this stream
                    self.stream_keys[stream_key] = entry_id

                    # Invoke callbacks
                    for callback in self._callbacks[stream_key]:
                        try:
                            await callback(parsed_data)
                        except Exception as e:
                            logger.error(
                                f"Error in stream callback: {str(e)}",
                                exc_info=True,
                            )

                    # Acknowledge message if using consumer group
                    if self.consumer_group:
                        await self.redis_client.client.xack(
                            stream_key, self.consumer_group, entry_id
                        )

                except Exception as e:
                    logger.error(
                        f"Error processing stream entry {entry_id}: {str(e)}",
                        exc_info=True,
                    )


class AsyncQueueConsumer(BaseConsumer):
    """Consumer for asyncio queues with multi-consumer support."""

    def __init__(
        self,
        queues: Dict[str, asyncio.Queue],
        parser: Optional[Callable[[Dict[str, Any]], T]] = None,
    ):
        """Initialize queue consumer.

        Args:
            queues: Dict of {stream_key: asyncio.Queue} to consume from
        """
        super().__init__(parser=parser)
        self.queues = queues
        # Consumer queues indexed by (stream, consumer_id)
        self.consumer_queues: Dict[tuple, asyncio.Queue] = {}
        self.tasks: Dict[str, asyncio.Task] = {}

    def start(self) -> None:
        """Start consuming from queues."""
        self.tasks["start_consuming"] = asyncio.create_task(self.start_consuming())

    async def start_consuming(self):
        if self.is_running:
            logger.warning("Queue consumer already running")
            return

        self.is_running = True
        while self.is_running:
            for stream_key, queue in self.queues.items():
                # Start broadcaster if not already running
                broadcaster_id = f"{stream_key}:broadcaster"
                if broadcaster_id not in self.tasks:
                    task = asyncio.create_task(self._broadcast_queue(queue, stream_key))
                    self.tasks[broadcaster_id] = task

                # Start consumers for each registered callback
                for i, callback in enumerate(self._callbacks.get(stream_key, [])):
                    consumer_id = f"consumer-{i}"
                    consumer_key = (stream_key, consumer_id)
                    if consumer_key not in self.consumer_queues:
                        self.consumer_queues[consumer_key] = asyncio.Queue()
                        task_id = f"{stream_key}:{consumer_id}"
                        task = asyncio.create_task(
                            self._consume_queue(
                                self.consumer_queues[consumer_key],
                                stream_key,
                                callback,
                                consumer_id,
                            )
                        )
                        self.tasks[task_id] = task
            await asyncio.sleep(0.1)  # Prevent tight loop

        logger.info("Started queue consumer")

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
                        if self.parser:
                            event_data = self.parser(event_data)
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

            logger.info(f"Stopped consuming queue {stream} (consumer: {consumer_id})")

    def stop(self) -> None:
        """Stop all consuming tasks."""
        super().stop()  # Call base stop to set is_running and cancel _consume_task if any

        # Cancel all tasks
        for task_id, task in self.tasks.items():
            task.cancel()
        self.tasks.clear()
        self.consumer_queues.clear()
        logger.info("Stopped all queue consumer tasks")
