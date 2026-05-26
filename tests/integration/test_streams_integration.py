"""Integration tests for stream publishers and consumers.

Tests both Redis and AsyncQueue implementations with shared test cases.
"""

import asyncio
from typing import Any, Dict, List

import pytest
import pytest_asyncio

from src.infra.redis_client import RedisClient, RedisConfig
from src.streams.consumer import AsyncQueueConsumer, RedisStreamConsumer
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

    async def register_callback(self, stream: str, callback) -> None:
        """Register callback for stream."""
        pass

    def start(self) -> None:
        """Start consuming."""
        pass

    def stop(self) -> None:
        """Stop consuming."""
        for task in self.consuming_tasks:
            if not task.done():
                task.cancel()
        self.consuming_tasks.clear()


class RedisStreamBackend(StreamTestBackend):
    """Redis-based stream backend for testing."""

    def __init__(self):
        super().__init__()
        self.redis_client: RedisClient = None
        self.publisher: RedisPublisher = None
        self.consumer: RedisStreamConsumer = None
        self.active_streams: Dict[str, str] = {}  # stream -> last_id

    async def setup(self) -> None:
        """Setup Redis backend."""
        self.redis_client = RedisClient(
            RedisConfig(host="localhost", port=6379, db=0, decode_responses=True)
        )
        connected = await self.redis_client.connect()
        if not connected:
            pytest.skip("Redis not available")

        self.publisher = RedisPublisher(redis_client=self.redis_client)

        # Simple parser that returns the data dict
        def parser(data: Dict[str, str]):
            return data

        self.consumer = RedisStreamConsumer(
            redis_client=self.redis_client,
            stream_keys={"test_stream": ">", "stream_a": ">", "stream_b": ">"},
            parser=parser,
            consumer_group="test-group",
            consumer_name=f"test-consumer-{id(self)}",
        )

    async def teardown(self) -> None:
        """Teardown Redis backend."""
        super().stop()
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

    def register_callback(self, stream: str, callback) -> None:
        """Register callback for stream."""
        self.consumer.register_callback(stream, callback)

    def start(self) -> None:
        """Start consuming."""
        self.consumer.start()

    def stop(self) -> None:
        """Stop consuming."""
        self.consumer.stop()


class AsyncQueueStreamBackend(StreamTestBackend):
    """AsyncQueue-based stream backend for testing."""

    def __init__(self):
        super().__init__()
        self.queue: asyncio.Queue = None
        self.publisher: AsyncQueuePublisher = None
        self.consumer: AsyncQueueConsumer = None

    async def setup(self) -> None:
        """Setup AsyncQueue backend."""
        self.publisher = AsyncQueuePublisher()
        self.consumer = AsyncQueueConsumer(self.publisher.queues)

    def teardown(self) -> None:
        """Teardown AsyncQueue backend."""
        self.stop()
        self.consumer.stop()

    async def publish(self, stream: str, data: Dict[str, Any]) -> None:
        """Publish event to queue."""
        await self.publisher.publish(stream, data)

    def register_callback(self, stream: str, callback) -> None:
        """Register callback for stream."""
        self.consumer.register_callback(stream, callback)

    def start(self) -> None:
        """Start consuming."""
        self.consumer.start()

    def stop(self) -> None:
        """Stop consuming."""
        self.consumer.stop()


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
    async def test_start_stop(self, stream_backend):
        """Test starting and stopping the consumer."""
        stream_backend.start()
        await asyncio.sleep(1.0)
        stream_backend.stop()

    @pytest.mark.asyncio
    async def test_publish_and_consume_single_message(self, stream_backend):
        """Test publishing and consuming a single message."""
        received_events: List[Dict[str, Any]] = []
        stop_event = asyncio.Event()
        stream_name = f"test_stream"

        async def callback(data: Dict[str, Any]) -> None:
            received_events.append(data)
            stop_event.set()

        # Publish event
        test_data = {"symbol": "BTCUSDT", "price": 45000.50, "volume": 1000}
        await stream_backend.publish(stream_name, test_data)

        # Consume with timeout
        stream_backend.register_callback(stream_name, callback)
        stream_backend.start()

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            pass
        finally:
            stream_backend.stop()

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
        stream_name = f"test_stream"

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

        stream_backend.register_callback(stream_name, callback)
        # Consume with timeout
        stream_backend.start()

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            pass
        finally:
            stream_backend.stop()

        # Verify
        assert len(received_events) >= expected_count

    @pytest.mark.asyncio
    async def test_multiple_streams(self, stream_backend):
        """Test consuming from multiple streams."""
        received_events: Dict[str, List[Dict[str, Any]]] = {
            "stream_a": [],
            "stream_b": [],
        }

        async def callback_a(data: Dict[str, Any]) -> None:
            received_events["stream_a"].append(data)

        async def callback_b(data: Dict[str, Any]) -> None:
            received_events["stream_b"].append(data)

        # Publish to different streams
        await stream_backend.publish("stream_a", {"type": "A", "value": 1})
        await stream_backend.publish("stream_b", {"type": "B", "value": 2})

        stream_backend.register_callback("stream_a", callback_a)
        stream_backend.register_callback("stream_b", callback_b)
        # Start consuming from both streams
        stream_backend.start()
        # Let them consume briefly
        await asyncio.sleep(3.0)

        stream_backend.stop()
        # Verify (at least one event per stream)
        assert len(received_events["stream_a"]) >= 1
        assert len(received_events["stream_b"]) >= 1

    @pytest.mark.asyncio
    async def test_consumer_error_handling(self, stream_backend):
        """Test that consumer handles callback errors gracefully."""
        call_count = 0
        stream_name = f"test_stream"

        async def failing_callback(data: Dict[str, Any]) -> None:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ValueError(f"Intentional error #{call_count}")

        # Publish events
        for i in range(3):
            await stream_backend.publish(stream_name, {"num": i})

        # Consume - should continue despite errors
        stream_backend.register_callback(stream_name, failing_callback)
        stream_backend.start()

        try:
            await asyncio.sleep(2.0)
        finally:
            stream_backend.stop()

        # Verify consumer tried to process messages
        assert call_count >= 1

    @pytest.mark.asyncio
    async def test_data_types_preserved(self, stream_backend):
        """Test that various data types are handled correctly."""
        received_events: List[Dict[str, Any]] = []
        stop_event = asyncio.Event()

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

        await stream_backend.publish("test_stream", test_data)

        stream_backend.register_callback("test_stream", callback)
        stream_backend.start()

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=3.0)
        except asyncio.TimeoutError:
            pass
        finally:
            stream_backend.stop()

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
        def parser(data: Dict[str, str]):
            return data

        consumer1 = RedisStreamConsumer(
            redis_client=redis_backend.redis_client,
            stream_keys={"test_stream": ">"},
            parser=parser,
            consumer_group="group1",
            consumer_name="consumer1",
        )
        consumer2 = RedisStreamConsumer(
            redis_client=redis_backend.redis_client,
            stream_keys={"test_stream": ">"},
            parser=parser,
            consumer_group="group2",
            consumer_name="consumer2",
        )

        # Register callbacks and start both consumers before publishing
        consumer1.register_callback("test_stream", callback1)
        consumer2.register_callback("test_stream", callback2)

        consumer1.start()
        consumer2.start()

        # Publish event after consumers are running so both groups receive it
        await redis_backend.publish("test_stream", {"data": "value"})

        try:
            await asyncio.wait_for(
                asyncio.gather(stop_event1.wait(), stop_event2.wait()), timeout=3.0
            )
        except asyncio.TimeoutError:
            pass
        finally:
            consumer1.stop()
            consumer2.stop()

        # Both groups should have received messages
        assert len(events_group1) >= 1
        assert len(events_group2) >= 1

    @pytest.mark.asyncio
    async def test_runtime_stream_registration(self, redis_backend):
        """Test that registering a new stream at runtime works.

        This reproduces the pair-discovery bug: when new symbols are added
        after the consumer is already running, the new stream's consumer
        group must be created automatically.
        """
        received_events: List[Dict[str, Any]] = []
        stop_event = asyncio.Event()

        async def callback(data: Dict[str, Any]) -> None:
            received_events.append(data)
            stop_event.set()

        def parser(data: Dict[str, str]):
            return data

        consumer = RedisStreamConsumer(
            redis_client=redis_backend.redis_client,
            parser=parser,
            consumer_group="runtime-test-group",
            consumer_name="runtime-consumer",
        )

        # Start with one stream
        consumer.register_callback("stream_a", callback)
        consumer.start()
        await asyncio.sleep(0.3)

        # Publish to initial stream — should work
        await redis_backend.publish("stream_a", {"stream": "a", "value": 1})
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=3.0)
        except asyncio.TimeoutError:
            pass

        assert len(received_events) >= 1, "Should receive event from initial stream"
        stop_event.clear()
        received_events.clear()

        # Register a NEW stream at runtime (simulates pair discovery)
        consumer.register_callback("stream_c", callback)

        # Publish to the new stream — this would fail with NOGROUP before the fix
        await redis_backend.publish("stream_c", {"stream": "c", "value": 3})
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            pass
        finally:
            consumer.stop()

        assert len(received_events) >= 1, (
            "Should receive event from runtime-registered stream. "
            "If this fails, the NOGROUP bug is present."
        )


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

        # Register two callbacks for the same stream
        queue_backend.register_callback("test_stream", callback1)
        queue_backend.register_callback("test_stream", callback2)

        # Publish event
        await queue_backend.publish("test_stream", {"data": "value"})

        # Start consumer
        queue_backend.consumer.start()

        # Wait for messages to be processed
        await asyncio.sleep(0.5)

        # Stop consumer
        queue_backend.consumer.stop()

        # Both consumers should have received messages
        assert len(events1) >= 1
        assert len(events2) >= 1
