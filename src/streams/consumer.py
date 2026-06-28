"""Stream consumers for event processing.

Provides consumers for Redis Streams and asyncio queues.
"""

import asyncio
import uuid
from abc import ABC
from collections import defaultdict
from collections.abc import Awaitable
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar, cast

from loguru import logger

from src.infra.redis_client import RedisClient

# Each callback entry is (callback, optional_parser)
# Callbacks are async (return Awaitable[None]),
# matching the await callback(...) pattern.
CallbackEntry = Tuple[
    Callable[[Any], Awaitable[None]], Optional[Callable[[Any], Any]]
]


class BaseConsumer(ABC):
    """Abstract base class for stream consumers."""

    def __init__(
        self,
        process_latest_only: bool = True,
    ):
        super().__init__()
        self.process_latest_only = process_latest_only
        self._callbacks: Dict[str, List[CallbackEntry]] = defaultdict(list)
        self._consume_task: Optional[asyncio.Task] = None
        self.is_running = False

    def register_callback(
        self,
        stream_key: str,
        callback: Callable[[Any], Awaitable[Any]],
        parser: Optional[Callable[[Any], Any]] = None,
    ) -> None:
        """Register a callback to be invoked on each consumed event.

        Args:
            stream_key: Stream key to listen on
            callback: Async callback function accepting parsed event data
            parser: Optional function to parse raw stream data before passing
                    to the callback
        """
        self._callbacks[stream_key].append((callback, parser))
        logger.debug(f"Registered callback: {callback.__name__}")

    def unregister_callback(
        self, stream_key: str, callback: Callable[[Any], Awaitable[Any]]
    ) -> None:
        """Remove a previously registered callback for a stream.

        Args:
            stream_key: Stream key to remove callback from
            callback: Callback function to remove
        """
        if stream_key in self._callbacks:
            try:
                self._callbacks[stream_key] = [
                    entry
                    for entry in self._callbacks[stream_key]
                    if entry[0] is not callback
                ]
                logger.debug(
                    f"Unregistered callback: {callback.__name__} from {stream_key}"
                )
                if not self._callbacks[stream_key]:
                    del self._callbacks[stream_key]
            except ValueError:
                logger.debug(f"Callback {callback.__name__} not found for {stream_key}")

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
    """Generic consumer for Redis Streams."""

    def __init__(
        self,
        redis_client: RedisClient,
        consumer_group: Optional[str] = None,
        consumer_name: Optional[str] = None,
        process_latest_only: bool = True,
    ):
        """Initialize stream consumer.

        Args:
            redis_client: RedisClient instance
            consumer_group: Optional consumer group name for load balancing
            consumer_name: Optional consumer name within group
            process_latest_only: If True, only process latest
                message per batch (default: True)
        """
        super().__init__(process_latest_only=process_latest_only)
        self.redis_client = redis_client
        self.stream_keys: dict[str, str] = {}
        self.consumer_group = consumer_group or f"group-{uuid.uuid4().hex}"
        self.consumer_name = consumer_name or f"consumer-{uuid.uuid4().hex}"

        if consumer_group:
            logger.info(
                f"Using consumer group: {consumer_group}, name: {consumer_name}"
            )

    def register_callback(
        self,
        stream_key: str,
        callback: Callable[[Any], Awaitable[None]],
        parser: Optional[Callable[[Any], Any]] = None,
    ) -> None:
        """Register a callback to be invoked on each consumed event.

        Args:
            stream_key: Stream key to listen on
            callback: Async callback function accepting parsed event data
            parser: Optional function to parse raw stream data before passing
                    to the callback
        """
        self.stream_keys[stream_key] = ">"  # Start from new messages in consumer group
        super().register_callback(stream_key, callback, parser=parser)

    def unregister_callback(
        self, stream_key: str, callback: Callable[[Any], Awaitable[None]]
    ) -> None:
        """Remove a previously registered callback and clean up stream key if empty."""
        super().unregister_callback(stream_key, callback)
        # Only remove stream key if no callbacks remain for this stream
        if stream_key not in self._callbacks and stream_key in self.stream_keys:
            del self.stream_keys[stream_key]
            logger.info(f"Removed stream key from consumption: {stream_key}")

    def ensure_stream_registered(self, stream_key: str) -> None:
        """Ensure a stream key is registered for consumption.

        Adds the stream key to self.stream_keys if not already present.
        This is used when new streams need to be consumed at runtime.
        """
        if stream_key not in self.stream_keys:
            self.stream_keys[stream_key] = ">"
            logger.info(f"Registered new stream for consumption: {stream_key}")

    def start(self) -> None:
        """Start consuming from streams with auto-restart on failure."""
        if self.is_running:
            logger.warning("Stream consumer already running")
            return

        self.is_running = True
        self._consume_task = asyncio.create_task(self._run_with_restart())
        logger.info("Started stream consumer with auto-restart")

    async def _run_with_restart(self) -> None:
        """Run the consume loop, restarting on failure with backoff."""
        backoff = 1
        max_backoff = 30
        while self.is_running:
            try:
                await self._consume_loop()
            except asyncio.CancelledError:
                logger.info("Consume loop cancelled, stopping restart loop.")
                break
            except Exception as e:
                logger.error(f"RedisStreamConsumer crashed: {e}", exc_info=True)
                logger.info(f"Restarting consumer in {backoff} seconds...")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, max_backoff)
            else:
                # If _consume_loop exits cleanly, reset backoff
                backoff = 1

    async def _create_consumer_groups(self) -> None:
        """Create consumer groups for all streams.

        Sets consumer group to start from the latest message ($),
        ignoring all previous messages.
        """
        if self.redis_client.client is None:
            logger.warning("Redis client not connected; cannot create consumer groups")
            return
        for stream_key in list(self.stream_keys):
            try:
                # Try to create group starting from latest message ($)
                # This ensures we only consume new messages from this point forward
                await self.redis_client.client.xgroup_create(
                    stream_key,
                    self.consumer_group,
                    id="$",
                    mkstream=True,
                )
                logger.info(
                    "Created consumer group "
                    f"'{self.consumer_group}' for stream '{stream_key}' "
                    "(starting from latest message)"
                )
            except Exception as e:
                # Group likely already exists, which is fine
                logger.debug(
                    "Consumer group "
                    f"'{self.consumer_group}' already exists for "
                    f"'{stream_key}': {e}"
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
                    if self.process_latest_only:
                        await self._process_messages_latest_only(result)
                    else:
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
        if self.redis_client.client is None:
            logger.error("Redis client not connected for group read")
            return None
        try:
            # Read messages for this consumer in the group
            result = await self.redis_client.client.xreadgroup(
                self.consumer_group,
                self.consumer_name,
                self.stream_keys,
                count=100,
                block=1000,
            )
            return cast(Optional[list], result)
        except Exception as e:
            error_msg = str(e)
            if "NOGROUP" in error_msg:
                logger.warning(
                    f"Consumer group missing for stream(s), recreating: {error_msg}"
                )
                try:
                    await self._create_consumer_groups()
                    result = await self.redis_client.client.xreadgroup(
                        self.consumer_group,
                        self.consumer_name,
                        self.stream_keys,
                        count=100,
                        block=1000,
                    )
                    return cast(Optional[list], result)
                except Exception as e2:
                    logger.error(f"Still failed after recreating groups: {str(e2)}")
                    return None
            logger.error(f"Error reading from consumer group: {str(e)}")
            return None

    async def _process_messages_latest_only(self, messages: list) -> None:
        """Process only the latest message per stream, discarding stale ones.

        This ensures the strategy always works with fresh market data,
        preventing processing delays from accumulating stale ticks.

        Args:
            messages: List of [stream_key, [(entry_id, data), ...]] tuples
        """
        for stream_key, entries in messages:
            if not entries:
                continue

            # Count stale messages
            stale_count = len(entries) - 1
            if stale_count > 0:
                logger.debug(
                    f"Discarding {stale_count} stale message(s) from {stream_key}, "
                    f"processing only latest"
                )

            # Process only the latest entry
            latest_entry_id, latest_data = entries[-1]

            # Invoke callbacks — each gets data parsed by its own parser
            for callback, parser in self._callbacks[stream_key]:
                try:
                    parsed_data = parser(latest_data) if parser else latest_data
                    await callback(parsed_data)
                except Exception as e:
                    logger.error(
                        f"Error in stream callback for {stream_key}: {str(e)}",
                        exc_info=True,
                    )

            # Acknowledge ALL messages including stale ones if using consumer group
            if self.consumer_group and self.redis_client.client is not None:
                for entry_id, _ in entries:
                    try:
                        await self.redis_client.client.xack(
                            stream_key, self.consumer_group, entry_id
                        )
                    except Exception as e:
                        logger.error(
                            "Error acking message "
                            f"{entry_id} on {stream_key}: {str(e)}",
                            exc_info=True,
                        )

    async def _process_messages(self, messages: list) -> None:
        """Process messages from streams.

        Args:
            messages: List of [stream_key, [(entry_id, data), ...]] tuples
        """
        for stream_key, entries in messages:
            for entry_id, data in entries:
                # Invoke callbacks — each gets data parsed by its own parser
                for callback, parser in self._callbacks[stream_key]:
                    try:
                        parsed_data = parser(data) if parser else data
                        await callback(parsed_data)
                    except Exception as e:
                        logger.error(
                            f"Error in stream callback: {str(e)}",
                            exc_info=True,
                        )

                # Acknowledge message if using consumer group
                if self.consumer_group and self.redis_client.client is not None:
                    await self.redis_client.client.xack(
                        stream_key, self.consumer_group, entry_id
                    )


class AsyncQueueConsumer(BaseConsumer):
    """Consumer for asyncio queues with multi-consumer support.

    Uses a simple fan-out pattern: one consumer task per stream reads from
    the shared queue and invokes all registered callbacks for that stream.
    """

    def __init__(
        self,
        queues: Dict[str, asyncio.Queue],
        process_latest_only: bool = True,
    ):
        """Initialize queue consumer.

        Args:
            queues: Dict of {stream_key: asyncio.Queue} to consume from
            process_latest_only: If True, only process latest
                message per batch (default: True)
        """
        super().__init__(process_latest_only=process_latest_only)
        self.queues = queues
        self._stream_tasks: Dict[str, asyncio.Task] = {}

    def start(self) -> None:
        """Start consuming from queues."""
        if self.is_running:
            logger.warning("Queue consumer already running")
            return

        self.is_running = True

        # Start one consumer task per stream
        self._stream_tasks["main_loop"] = asyncio.create_task(self.start_async())

    async def start_async(self) -> None:
        while self.is_running:
            for stream_key, queue in self.queues.items():
                if stream_key not in self._stream_tasks:
                    task = asyncio.create_task(self._consume_stream(stream_key, queue))
                    self._stream_tasks[stream_key] = task
                    logger.info(f"Started consumer for stream: {stream_key}")
            await asyncio.sleep(1)

    async def _consume_stream(self, stream_key: str, queue: asyncio.Queue) -> None:
        """Consume from a single stream and invoke all callbacks.

        Only processes the latest message, discarding stale ones to ensure
        the strategy always works with fresh market data.

        Args:
            stream_key: Stream identifier
            queue: Queue to consume from
        """
        logger.info(f"Starting to consume from stream: {stream_key}")

        try:
            while self.is_running:
                try:
                    # Get first event from queue with timeout
                    event = await asyncio.wait_for(queue.get(), timeout=1.0)
                    queue.task_done()

                    # Optionally drain all pending messages, keeping only the latest
                    stale_count = 0
                    if self.process_latest_only:
                        while not queue.empty():
                            try:
                                event = queue.get_nowait()
                                queue.task_done()
                                stale_count += 1
                            except asyncio.QueueEmpty:
                                break

                        if stale_count > 0:
                            logger.debug(
                                "Discarded "
                                f"{stale_count} stale message(s) from "
                                f"{stream_key}, processing only latest"
                            )

                    try:
                        # Extract raw data from event
                        event_data = event.get("data", {})

                        # Invoke all callbacks registered for this stream
                        # Each callback gets data parsed by its own parser
                        for callback, parser in self._callbacks.get(stream_key, []):
                            try:
                                parsed_data = (
                                    parser(event_data) if parser else event_data
                                )
                                await callback(parsed_data)
                            except Exception as e:
                                logger.error(
                                    "Error in callback "
                                    f"{callback.__name__} for stream "
                                    f"{stream_key}: {e}",
                                    exc_info=True,
                                )

                    except Exception as e:
                        logger.error(
                            f"Error processing event from {stream_key}: {e}",
                            exc_info=True,
                        )

                except asyncio.TimeoutError:
                    # No message available, continue
                    continue
                except asyncio.CancelledError:
                    # Task cancelled, exit gracefully
                    break

        except Exception as e:
            logger.error(
                f"Error in consumer for stream {stream_key}: {e}", exc_info=True
            )
        finally:
            logger.info(f"Stopped consuming from stream: {stream_key}")

    def stop(self) -> None:
        """Stop all consuming tasks."""
        logger.info("Stopping queue consumer")
        self.is_running = False

        # Cancel all stream tasks
        for stream_key, task in self._stream_tasks.items():
            task.cancel()
            logger.debug(f"Cancelled task for stream: {stream_key}")

        self._stream_tasks.clear()
        logger.info("Queue consumer stopped")
