"""Generic Redis Stream Consumer for consuming events from Redis Streams.

Provides a reusable base class for consuming data from Redis Streams
with support for consumer groups, callbacks, and automatic parsing.
"""

import asyncio
from typing import Callable, Dict, Generic, List, Optional, TypeVar

from src.data.redis_client import RedisClient
from src.utils.logging import logger

# Generic type for stream data
T = TypeVar("T")


class RedisStreamConsumer(Generic[T]):
    """Generic consumer for Redis Streams.

    Type parameter T should be the parsed data type returned by the parser.
    """

    def __init__(
        self,
        redis_client: RedisClient,
        stream_keys: Dict[str, str],
        parser: Callable[[str, Dict[str, str]], T],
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
        self.redis_client = redis_client
        self.stream_keys = stream_keys
        self.parser = parser
        self.consumer_group = consumer_group
        self.consumer_name = consumer_name

        self.is_running = False
        self._consume_task: Optional[asyncio.Task] = None
        self._callbacks: List[Callable[[T], None]] = []

        logger.info(f"RedisStreamConsumer initialized for {len(stream_keys)} stream(s)")
        if consumer_group:
            logger.info(
                f"Using consumer group: {consumer_group}, name: {consumer_name}"
            )

    async def start(self) -> None:
        """Start consuming from streams."""
        if self.is_running:
            logger.warning("Stream consumer already running")
            return

        self.is_running = True

        # Create consumer group if specified
        if self.consumer_group:
            await self._create_consumer_groups()

        # Start consuming task
        self._consume_task = asyncio.create_task(self._consume_loop())
        logger.info("Started stream consumer")

    async def stop(self) -> None:
        """Stop consuming from streams."""
        logger.info("Stopping stream consumer")
        self.is_running = False

        if self._consume_task:
            self._consume_task.cancel()
            try:
                await self._consume_task
            except asyncio.CancelledError:
                pass

        logger.info("Stream consumer stopped")

    def register_callback(self, callback: Callable[[T], None]) -> None:
        """Register callback to be invoked for each message.

        Args:
            callback: Async callback function accepting parsed data of type T
        """
        self._callbacks.append(callback)
        logger.debug(f"Registered callback: {callback.__name__}")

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
                    parsed_data = self.parser(entry_id, data)

                    # Update last processed ID for this stream
                    self.stream_keys[stream_key] = entry_id

                    # Invoke callbacks
                    for callback in self._callbacks:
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

    async def get_latest(self, stream_key: str, count: int = 10) -> List[T]:
        """Get latest entries from a specific stream.

        Args:
            stream_key: Stream key to read from
            count: Number of entries to retrieve

        Returns:
            List of parsed data of type T
        """
        try:
            # Read last N entries from stream
            result = await self.redis_client.client.xrevrange(stream_key, count=count)

            entries = []
            for entry_id, data in result:
                parsed = self.parser(entry_id, data)
                entries.append(parsed)

            return entries

        except Exception as e:
            logger.error(f"Error getting latest entries from {stream_key}: {str(e)}")
            return []
