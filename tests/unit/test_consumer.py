"""Unit tests for stream consumer callback management."""

from unittest.mock import AsyncMock

import pytest

from src.streams.consumer import BaseConsumer, RedisStreamConsumer


class TestBaseConsumerCallbackManagement:
    """Test callback registration and unregistration."""

    def test_register_callback(self):
        """Test callback is added to _callbacks as (callback, parser) tuple."""
        consumer = BaseConsumer()
        callback = AsyncMock()

        consumer.register_callback("stream:1", callback)

        assert "stream:1" in consumer._callbacks
        assert (callback, None) in consumer._callbacks["stream:1"]

    def test_register_callback_with_parser(self):
        """Test callback with parser is stored correctly."""
        consumer = BaseConsumer()
        callback = AsyncMock()

        def parser(x):
            return x

        consumer.register_callback("stream:1", callback, parser=parser)

        assert (callback, parser) in consumer._callbacks["stream:1"]

    def test_unregister_callback_removes_specific_callback(self):
        """Test unregister_callback removes only the specified callback."""
        consumer = BaseConsumer()
        callback_a = AsyncMock()
        callback_b = AsyncMock()

        consumer.register_callback("stream:1", callback_a)
        consumer.register_callback("stream:1", callback_b)

        consumer.unregister_callback("stream:1", callback_a)

        assert callback_a not in [c for c, _ in consumer._callbacks["stream:1"]]
        assert callback_b in [c for c, _ in consumer._callbacks["stream:1"]]

    def test_unregister_callback_cleans_empty_stream(self):
        """Test stream key is removed when last callback is unregistered."""
        consumer = BaseConsumer()
        callback = AsyncMock()

        consumer.register_callback("stream:1", callback)
        consumer.unregister_callback("stream:1", callback)

        assert "stream:1" not in consumer._callbacks

    def test_unregister_callback_unknown_callback_noop(self):
        """Test unregistering unknown callback does not raise."""
        consumer = BaseConsumer()
        callback = AsyncMock()
        other_callback = AsyncMock()

        consumer.register_callback("stream:1", callback)
        consumer.unregister_callback("stream:1", other_callback)

        assert callback in [c for c, _ in consumer._callbacks["stream:1"]]

    def test_unregister_callback_unknown_stream_noop(self):
        """Test unregistering from unknown stream does not raise."""
        consumer = BaseConsumer()
        callback = AsyncMock()

        consumer.unregister_callback("stream:unknown", callback)

        assert "stream:unknown" not in consumer._callbacks


class TestRedisStreamConsumerCallbackManagement:
    """Test Redis stream consumer callback and stream key management."""

    @pytest.fixture
    def redis_consumer(self):
        """Create a RedisStreamConsumer with a mocked redis client."""
        redis_client = AsyncMock()
        redis_client.is_connected = True
        consumer = RedisStreamConsumer(
            redis_client=redis_client,
            consumer_group="test-group",
            consumer_name="test-consumer",
        )
        return consumer

    def test_register_callback_adds_stream_key(self, redis_consumer):
        """Test register_callback adds stream key for Redis consumer."""
        callback = AsyncMock()

        redis_consumer.register_callback("market_data:BTCUSDT", callback)

        assert "market_data:BTCUSDT" in redis_consumer.stream_keys
        assert (callback, None) in redis_consumer._callbacks["market_data:BTCUSDT"]

    def test_unregister_callback_removes_stream_key_when_empty(self, redis_consumer):
        """Test stream key is removed when last callback is unregistered."""
        callback = AsyncMock()

        redis_consumer.register_callback("market_data:BTCUSDT", callback)
        redis_consumer.unregister_callback("market_data:BTCUSDT", callback)

        assert "market_data:BTCUSDT" not in redis_consumer.stream_keys
        assert "market_data:BTCUSDT" not in redis_consumer._callbacks

    def test_unregister_callback_keeps_stream_key_with_other_callbacks(
        self, redis_consumer
    ):
        """Test stream key is kept when other callbacks remain."""
        callback_a = AsyncMock()
        callback_b = AsyncMock()

        redis_consumer.register_callback("market_data:BTCUSDT", callback_a)
        redis_consumer.register_callback("market_data:BTCUSDT", callback_b)
        redis_consumer.unregister_callback("market_data:BTCUSDT", callback_a)

        assert "market_data:BTCUSDT" in redis_consumer.stream_keys
        assert callback_b in [
            c for c, _ in redis_consumer._callbacks["market_data:BTCUSDT"]
        ]

    def test_multiple_streams_isolated(self, redis_consumer):
        """Test callbacks for different streams are isolated."""
        btc_callback = AsyncMock()
        eth_callback = AsyncMock()

        redis_consumer.register_callback("market_data:BTCUSDT", btc_callback)
        redis_consumer.register_callback("market_data:ETHUSDT", eth_callback)

        redis_consumer.unregister_callback("market_data:BTCUSDT", btc_callback)

        assert "market_data:BTCUSDT" not in redis_consumer.stream_keys
        assert "market_data:ETHUSDT" in redis_consumer.stream_keys
        assert eth_callback in [
            c for c, _ in redis_consumer._callbacks["market_data:ETHUSDT"]
        ]
