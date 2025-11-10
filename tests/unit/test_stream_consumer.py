"""Unit tests for RedisStreamConsumer (generic) and MarketDataStreamConsumer."""

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime

import pytest

from src.consumers.stream_consumer import (
    MarketDataStreamConsumer,
    RedisStreamConsumer,
    StreamTickData,
)


class MockRedisClient:
    """Mock Redis client for testing."""

    def __init__(self):
        self.streams = {}
        self.consumer_groups = {}
        self.client = self

    async def xadd(self, stream_key, data, maxlen=1000):
        """Mock xadd - add entry to stream."""
        if stream_key not in self.streams:
            self.streams[stream_key] = []

        entry_id = f"{int(datetime.now().timestamp() * 1000)}-0"
        self.streams[stream_key].append((entry_id, data))
        return entry_id

    async def xread(self, streams, count=10, block=1000):
        """Mock xread - read from streams."""
        result = []
        for stream_key, last_id in streams.items():
            if stream_key in self.streams:
                entries = self.streams[stream_key]
                result.append((stream_key, entries[-count:] if entries else []))
        return result if result else None

    async def xgroup_create(self, stream_key, group_name, id="0", mkstream=True):
        """Mock xgroup_create."""
        if stream_key not in self.consumer_groups:
            self.consumer_groups[stream_key] = {}
        self.consumer_groups[stream_key][group_name] = id


@pytest.mark.asyncio
async def test_generic_stream_consumer():
    """Test generic RedisStreamConsumer with custom data type."""

    @dataclass
    class CustomData:
        id: str
        value: str

    def custom_parser(entry_id: str, data: dict) -> CustomData:
        return CustomData(id=entry_id, value=data["value"])

    redis_client = MockRedisClient()

    consumer = RedisStreamConsumer[CustomData](
        redis_client=redis_client,
        stream_keys={"custom_stream": "0"},
        parser=custom_parser,
    )

    assert consumer.stream_keys == {"custom_stream": "0"}
    assert not consumer.is_running


@pytest.mark.asyncio
async def test_stream_consumer_initialization():
    """Test stream consumer initialization."""
    redis_client = MockRedisClient()
    symbols = ["BTCUSDT", "ETHUSDT"]

    consumer = MarketDataStreamConsumer(
        redis_client=redis_client,
        symbols=symbols,
        stream_prefix="market_data",
    )

    assert consumer.symbols == symbols
    assert consumer.stream_prefix == "market_data"
    assert not consumer.is_running
    assert len(consumer.stream_keys) == 2
    assert "market_data:BTCUSDT" in consumer.stream_keys
    assert "market_data:ETHUSDT" in consumer.stream_keys


@pytest.mark.asyncio
async def test_stream_consumer_callback():
    """Test stream consumer callback invocation."""
    redis_client = MockRedisClient()
    symbols = ["BTCUSDT"]

    # Add test data to stream
    test_tick = {
        "symbol": "BTCUSDT",
        "timestamp": datetime.now().isoformat(),
        "price": "50000.0",
        "volume": "100.0",
        "bid": "49999.0",
        "ask": "50001.0",
        "bid_volume": "50.0",
        "ask_volume": "50.0",
        "is_valid": "true",
        "anomalies": "[]",
        "quality_flags": json.dumps({"price_valid": True}),
    }

    await redis_client.xadd("market_data:BTCUSDT", test_tick)

    consumer = MarketDataStreamConsumer(
        redis_client=redis_client,
        symbols=symbols,
        stream_prefix="market_data",
    )

    # Track callback invocations
    received_ticks = []

    async def on_tick(tick: StreamTickData):
        received_ticks.append(tick)

    consumer.register_callback(on_tick)

    # Start consumer briefly
    await consumer.start()
    await asyncio.sleep(0.1)  # Give it time to process
    await consumer.stop()

    # Verify callback was invoked
    assert len(received_ticks) > 0
    tick = received_ticks[0]
    assert tick.symbol == "BTCUSDT"
    assert tick.price == 50000.0
    assert tick.is_valid is True


@pytest.mark.asyncio
async def test_parse_stream_data():
    """Test parsing stream data into StreamTickData."""
    redis_client = MockRedisClient()

    consumer = MarketDataStreamConsumer(
        redis_client=redis_client,
        symbols=["BTCUSDT"],
        stream_prefix="market_data",
    )

    entry_id = "1234567890-0"
    data = {
        "symbol": "BTCUSDT",
        "timestamp": "2024-01-01T12:00:00",
        "price": "50000.0",
        "volume": "100.0",
        "bid": "49999.0",
        "ask": "50001.0",
        "bid_volume": "50.0",
        "ask_volume": "50.0",
        "is_valid": "true",
        "anomalies": json.dumps(["price_spike"]),
        "quality_flags": json.dumps({"price_valid": False}),
    }

    tick = consumer._parse_stream_data(entry_id, data)

    assert tick.symbol == "BTCUSDT"
    assert tick.price == 50000.0
    assert tick.volume == 100.0
    assert tick.bid == 49999.0
    assert tick.ask == 50001.0
    assert tick.is_valid is True
    assert tick.anomalies == ["price_spike"]
    assert tick.quality_flags == {"price_valid": False}
    assert tick.stream_id == entry_id


@pytest.mark.asyncio
async def test_consumer_with_consumer_group():
    """Test stream consumer with consumer group."""
    redis_client = MockRedisClient()
    symbols = ["BTCUSDT"]

    consumer = MarketDataStreamConsumer(
        redis_client=redis_client,
        symbols=symbols,
        stream_prefix="market_data",
        consumer_group="test_group",
        consumer_name="consumer_1",
    )

    assert consumer.consumer_group == "test_group"
    assert consumer.consumer_name == "consumer_1"
