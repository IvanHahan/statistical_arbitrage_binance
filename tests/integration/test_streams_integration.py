"""Integration tests for stream publishers and consumers.

Tests both Redis and AsyncQueue implementations with shared test cases.
"""

import asyncio
from typing import Any, Dict, List

import pytest
import pytest_asyncio

from src.infra.redis_client import RedisClient
from src.streams.consumer import AsyncQueueConsumer, RedisConsumer
from src.streams.publisher import AsyncQueuePublisher, RedisPublisher


class StreamTestBackend:
    """Base class for stream test backends."""

    def __init__(self):
        self.consuming_tasks: List[asyncio.Task] = []

    async def setup(self) -> None:
        """Setup backend."""
        pass

    async def teardown(self) -> None:
        """Teardown backend."""
        pass

    async def publish(self, stream: str, data: Dict[str, Any]) -> None:
        """Publish event to stream."""
        pass

    async def consume(self, stream: str, callback, consumer_id: str = None) -> None:
        """Start consuming from stream."""
        pass

    async def stop(self) -> None:
        """Stop consuming."""
        for task in self.consuming_tasks:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self.consuming_tasks.clear()


class RedisStreamBackend(StreamTestBackend):
    """Redis-based stream backend for testing."""

    def __init__(self):
        super().__init__()
        self.redis_client: RedisClient = None
        self.publisher: RedisPublisher = None
        self.consumer: RedisConsumer = None

    async def setup(self) -> None:
        """Setup Redis backend."""
        self.redis_client = RedisClient(
            host="localhost", port=6379, db=0, decode_responses=True
        )
        connected = await self.redis_client.connect()
        if not connected:
            pytest.skip("Redis not available")

        self.publisher = RedisPublisher(redis_client=self.redis_client)
        self.consumer = RedisConsumer(
            consumer_group="test-group",
            consumer_id=f"test-consumer-{id(self)}",
            redis_client=self.redis_client,
        )

    async def teardown(self) -> None:
        """Teardown Redis backend."""
        await super().stop()
        if self.redis_client:
            try:
                # Delete all test streams to clean up
                streams_to_delete = [
                    "test_stream",
                    "stream_a",
                    "stream_b",
                ]
                await self.redis_client.client.delete(*streams_to_delete)
            except Exception:
                pass
            await self.redis_client.disconnect()

    async def publish(self, stream: str, data: Dict[str, Any]) -> None:
        """Publish event to Redis stream."""
        await self.publisher.publish(stream, data)

    async def consume(self, stream: str, callback, consumer_id: str = None) -> None:
        """Start consuming from Redis stream."""
        await self.consumer.consume(stream, callback)

    async def stop(self) -> None:
        """Stop consuming."""
        pass


class AsyncQueueStreamBackend(StreamTestBackend):
    """AsyncQueue-based stream backend for testing."""

    def __init__(self):
        super().__init__()
        self.queue: asyncio.Queue = None
        self.publisher: AsyncQueuePublisher = None
        self.consumer: AsyncQueueConsumer = None

    async def setup(self) -> None:
        """Setup AsyncQueue backend."""
        self.queue = asyncio.Queue()
        self.publisher = AsyncQueuePublisher()
        self.consumer = AsyncQueueConsumer()

    async def teardown(self) -> None:
        """Teardown AsyncQueue backend."""
        await self.stop()
        await self.consumer.stop_all()

    async def publish(self, stream: str, data: Dict[str, Any]) -> None:
        """Publish event to queue."""
        await self.publisher.publish(stream, data)

    async def consume(self, stream: str, callback, consumer_id: str = None) -> None:
        """Start consuming from queue."""
        # Ensure queue exists for this stream
        if stream not in self.publisher.queues:
            self.publisher.queues[stream] = asyncio.Queue()

        await self.consumer.consume(
            stream,
            callback,
            consumer_id=consumer_id,
            queue=self.publisher.queues[stream],
        )

    async def stop(self) -> None:
        """Stop consuming."""
        await self.consumer.stop_all()


@pytest_asyncio.fixture(
    params=[
        pytest.param("redis", marks=pytest.mark.redis),
        pytest.param("asyncio", marks=pytest.mark.asyncio),
    ]
)
async def stream_backend(request):
    """Fixture that provides both Redis and AsyncQueue backends."""
    import uuid

    test_id = str(uuid.uuid4())[:8]

    if request.param == "redis":
        backend = RedisStreamBackend()
        backend.test_id = test_id
    else:
        backend = AsyncQueueStreamBackend()

    await backend.setup()

    # Set unique consumer group for Redis
    if request.param == "redis":
        backend.consumer.consumer_group = f"test-group-{test_id}"

    yield backend
    await backend.teardown()


class TestStreamPublisherConsumer:
    """Test suite for stream publisher/consumer."""

    @pytest.mark.asyncio
    async def test_publish_and_consume_single_message(self, stream_backend):
        """Test publishing and consuming a single message."""
        received_events: List[Dict[str, Any]] = []
        stop_event = asyncio.Event()
        stream_name = f"single_msg_{stream_backend.test_id if hasattr(stream_backend, 'test_id') else 'test'}"

        async def callback(data: Dict[str, Any]) -> None:
            received_events.append(data)
            stop_event.set()

        # Publish event
        test_data = {"symbol": "BTCUSDT", "price": 45000.50, "volume": 1000}
        await stream_backend.publish(stream_name, test_data)

        # Consume with timeout
        consume_task = asyncio.create_task(
            stream_backend.consume(stream_name, callback)
        )
        stream_backend.consuming_tasks.append(consume_task)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            pass
        finally:
            await stream_backend.stop()

        # Verify
        assert len(received_events) >= 1
        for event in received_events:
            for key in test_data:
                assert key in event
                # Redis returns strings, queues return original types
                assert str(event[key]) == str(test_data[key])

    @pytest.mark.asyncio
    async def test_publish_multiple_messages(self, stream_backend):
        """Test publishing and consuming multiple messages."""
        received_events: List[Dict[str, Any]] = []
        expected_count = 3
        stop_event = asyncio.Event()
        stream_name = f"multi_msg_{stream_backend.test_id if hasattr(stream_backend, 'test_id') else 'test'}"

        async def callback(data: Dict[str, Any]) -> None:
            received_events.append(data)
            if len(received_events) >= expected_count:
                stop_event.set()

        # Publish multiple events
        for i in range(expected_count):
            test_data = {
                "event_num": i,
                "symbol": f"COIN{i}USDT",
                "price": 1000.0 + i,
            }
            await stream_backend.publish(stream_name, test_data)

        # Consume with timeout
        consume_task = asyncio.create_task(
            stream_backend.consume(stream_name, callback)
        )
        stream_backend.consuming_tasks.append(consume_task)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            pass
        finally:
            await stream_backend.stop()

        # Verify
        assert len(received_events) >= expected_count

    @pytest.mark.asyncio
    async def test_multiple_streams(self, stream_backend):
        """Test publishing and consuming from multiple streams simultaneously."""
        stream_a = f"stream_a_{stream_backend.test_id if hasattr(stream_backend, 'test_id') else 'test'}"
        stream_b = f"stream_b_{stream_backend.test_id if hasattr(stream_backend, 'test_id') else 'test'}"
        messages_a = []
        messages_b = []

        async def callback_a(data):
            messages_a.append(data)

        async def callback_b(data):
            messages_b.append(data)

        # Start consumers on both streams
        task_a = asyncio.create_task(stream_backend.consume(stream_a, callback_a))
        task_b = asyncio.create_task(stream_backend.consume(stream_b, callback_b))
        stream_backend.consuming_tasks.extend([task_a, task_b])

        # Give consumers time to start
        await asyncio.sleep(0.1)

        # Publish to both streams
        for i in range(3):
            await stream_backend.publish(stream_a, {"stream": "a", "num": i})
            await stream_backend.publish(stream_b, {"stream": "b", "num": i})

        # Wait for processing
        try:
            await asyncio.sleep(2.0)
        finally:
            await stream_backend.stop()

        # Verify messages were received on correct streams
        assert len(messages_a) == 3
        assert len(messages_b) == 3
        assert all(m.get("stream") == "a" for m in messages_a)
        assert all(m.get("stream") == "b" for m in messages_b)

    @pytest.mark.asyncio
    async def test_consumer_error_handling(self, stream_backend):
        """Test that consumer handles callback errors gracefully."""
        call_count = 0
        stream_name = f"err_test_{stream_backend.test_id if hasattr(stream_backend, 'test_id') else 'test'}"

        async def failing_callback(data: Dict[str, Any]) -> None:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ValueError(f"Intentional error #{call_count}")

        # Publish events
        for i in range(3):
            await stream_backend.publish(stream_name, {"num": i})

        # Consume - should continue despite errors
        consume_task = asyncio.create_task(
            stream_backend.consume(stream_name, failing_callback)
        )
        stream_backend.consuming_tasks.append(consume_task)

        try:
            await asyncio.sleep(2.0)
        finally:
            await stream_backend.stop()

        # Verify consumer tried to process messages
        assert call_count >= 1

    @pytest.mark.asyncio
    async def test_data_types_preserved(self, stream_backend):
        """Test that various data types are handled correctly."""
        received_events: List[Dict[str, Any]] = []
        stop_event = asyncio.Event()
        stream_name = f"types_test_{stream_backend.test_id if hasattr(stream_backend, 'test_id') else 'test'}"

        async def callback(data: Dict[str, Any]) -> None:
            received_events.append(data)
            if len(received_events) >= 1:
                stop_event.set()

        test_data = {
            "string": "hello",
            "integer": 42,
            "float": 3.14,
            "bool": True,
            "negative": -100,
            "zero": 0,
        }

        await stream_backend.publish(stream_name, test_data)

        consume_task = asyncio.create_task(
            stream_backend.consume(stream_name, callback)
        )
        stream_backend.consuming_tasks.append(consume_task)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=3.0)
        except asyncio.TimeoutError:
            pass
        finally:
            await stream_backend.stop()

        # Verify all fields are present
        assert len(received_events) >= 1
        for key in test_data:
            assert key in received_events[0]


@pytest.mark.redis
class TestRedisStreamBackendSpecific:
    """Redis-specific tests."""

    @pytest_asyncio.fixture
    async def redis_backend(self):
        """Redis backend fixture."""
        backend = RedisStreamBackend()
        await backend.setup()
        yield backend
        await backend.teardown()

    @pytest.mark.asyncio
    async def test_consumer_group_isolation(self, redis_backend):
        """Test that different consumer groups receive all messages."""
        events_group1: List[Dict[str, Any]] = []
        events_group2: List[Dict[str, Any]] = []
        stop_event1 = asyncio.Event()
        stop_event2 = asyncio.Event()

        async def callback1(data: Dict[str, Any]) -> None:
            events_group1.append(data)
            stop_event1.set()

        async def callback2(data: Dict[str, Any]) -> None:
            events_group2.append(data)
            stop_event2.set()

        # Create consumers with different groups
        consumer1 = RedisConsumer(
            consumer_group="group1",
            consumer_id="consumer1",
            redis_client=redis_backend.redis_client,
        )
        consumer2 = RedisConsumer(
            consumer_group="group2",
            consumer_id="consumer2",
            redis_client=redis_backend.redis_client,
        )

        # Publish event
        await redis_backend.publish("test_stream", {"data": "value"})

        # Both consumers should receive the message
        task1 = asyncio.create_task(consumer1.consume("test_stream", callback1))
        task2 = asyncio.create_task(consumer2.consume("test_stream", callback2))

        try:
            await asyncio.wait_for(
                asyncio.gather(stop_event1.wait(), stop_event2.wait()), timeout=3.0
            )
        except asyncio.TimeoutError:
            pass
        finally:
            task1.cancel()
            task2.cancel()
            try:
                await task1
            except asyncio.CancelledError:
                pass
            try:
                await task2
            except asyncio.CancelledError:
                pass

        # Both groups should have received messages
        assert len(events_group1) >= 1
        assert len(events_group2) >= 1


@pytest.mark.asyncio
class TestAsyncQueueStreamBackendSpecific:
    """AsyncQueue-specific tests."""

    @pytest_asyncio.fixture
    async def queue_backend(self):
        """AsyncQueue backend fixture."""
        backend = AsyncQueueStreamBackend()
        await backend.setup()
        yield backend
        await backend.teardown()

    @pytest.mark.asyncio
    async def test_multiple_consumers_same_stream(self, queue_backend):
        """Test that multiple consumers get all messages with AsyncQueue."""
        events1: List[Dict[str, Any]] = []
        events2: List[Dict[str, Any]] = []

        async def callback1(data: Dict[str, Any]) -> None:
            events1.append(data)

        async def callback2(data: Dict[str, Any]) -> None:
            events2.append(data)

        # Publish event
        await queue_backend.publish("test_stream", {"data": "value"})

        # Start two consumers on same stream
        cid1 = await queue_backend.consumer.start_consuming(
            queue_backend.publisher.queues["test_stream"],
            "test_stream",
            callback1,
        )
        cid2 = await queue_backend.consumer.start_consuming(
            queue_backend.publisher.queues["test_stream"],
            "test_stream",
            callback2,
        )

        await asyncio.sleep(0.5)

        # Stop consumers
        await queue_backend.consumer.stop_consuming("test_stream", cid1)
        await queue_backend.consumer.stop_consuming("test_stream", cid2)

        # Both consumers should have received messages
        assert len(events1) >= 1
        assert len(events2) >= 1
