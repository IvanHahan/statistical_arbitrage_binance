"""Unit tests for stream-based PairsStrategy."""

from datetime import datetime

import pytest

from src.consumers.stream_consumer import StreamTickData
from src.strategies.pairs_trading import PairsStrategy


class MockRedisClient:
    """Mock Redis client for testing."""

    def __init__(self):
        self.streams = {}
        self.client = self

    async def xadd(self, stream_key, data, maxlen=1000):
        """Mock xadd."""
        entry_id = f"{int(datetime.now().timestamp() * 1000)}-0"
        if stream_key not in self.streams:
            self.streams[stream_key] = []
        self.streams[stream_key].append((entry_id, data))
        return entry_id

    async def xread(self, streams, count=10, block=1000):
        """Mock xread."""
        return None  # Simplified for testing

    async def xgroup_create(self, *args, **kwargs):
        """Mock xgroup_create."""
        pass


@pytest.mark.asyncio
async def test_pairs_strategy_with_redis_client():
    """Test PairsStrategy initialization with Redis client."""
    redis_client = MockRedisClient()

    strategy = PairsStrategy(
        pair=("BTCUSDT", "ETHUSDT"),
        lookback_period=20,
        zscore_entry=2.0,
        zscore_exit=0.5,
        min_correlation=0.7,
        redis_client=redis_client,
    )

    assert strategy.redis_client is not None
    assert strategy._stream_consumer is None  # Not initialized until start()


@pytest.mark.asyncio
async def test_pairs_strategy_without_redis_client():
    """Test PairsStrategy initialization without Redis client."""
    strategy = PairsStrategy(
        pair=("BTCUSDT", "ETHUSDT"),
        lookback_period=20,
        zscore_entry=2.0,
        zscore_exit=0.5,
        min_correlation=0.7,
    )

    assert strategy.redis_client is None
    assert strategy._stream_consumer is None


@pytest.mark.asyncio
async def test_on_stream_tick():
    """Test _on_stream_tick method."""
    strategy = PairsStrategy(
        pair=("BTCUSDT", "ETHUSDT"),
        lookback_period=20,
        zscore_entry=2.0,
        zscore_exit=0.5,
        min_correlation=0.7,
    )

    # Create mock tick data
    tick = StreamTickData(
        symbol="BTCUSDT",
        timestamp=datetime.now(),
        price=50000.0,
        volume=100.0,
        bid=49999.0,
        ask=50001.0,
        bid_volume=50.0,
        ask_volume=50.0,
        is_valid=True,
        anomalies=[],
        quality_flags={"price_valid": True},
        stream_id="1234567890-0",
    )

    # Process tick
    await strategy._on_stream_tick(tick)

    # Verify price was added to buffer
    assert len(strategy.prices["BTCUSDT"]) == 1
    assert strategy.prices["BTCUSDT"][0] == 50000.0


@pytest.mark.asyncio
async def test_on_tick_with_stream_tick_data():
    """Test that on_tick works with StreamTickData format."""
    strategy = PairsStrategy(
        pair=("BTCUSDT", "ETHUSDT"),
        lookback_period=20,
        zscore_entry=2.0,
        zscore_exit=0.5,
        min_correlation=0.7,
    )

    # Simulate tick from stream
    tick_data = {
        "price": 50000.0,
        "volume": 100.0,
        "bid": 49999.0,
        "ask": 50001.0,
        "timestamp": datetime.now().isoformat(),
    }

    await strategy.on_tick("BTCUSDT", tick_data)

    assert len(strategy.prices["BTCUSDT"]) == 1
    assert strategy.prices["BTCUSDT"][0] == 50000.0


@pytest.mark.asyncio
async def test_strategy_metrics_include_stream_consumer_status():
    """Test that get_metrics includes stream consumer status."""
    strategy = PairsStrategy(
        pair=("BTCUSDT", "ETHUSDT"),
        lookback_period=20,
        zscore_entry=2.0,
        zscore_exit=0.5,
        min_correlation=0.7,
    )

    metrics = strategy.get_metrics()

    assert "stream_consumer_active" in metrics
    assert metrics["stream_consumer_active"] is False  # Not started yet
