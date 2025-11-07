"""Tests for market data collector.

Covers:
- Data validation logic (price outliers, volume spikes, timestamp gaps)
- Tick data parsing and storage
- Collector lifecycle (start/stop)
- Event publishing
- Health metrics
"""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from src.collectors.market_data_collector import (
    CollectorMetrics,
    DataValidator,
    MarketDataCollector,
    TickData,
    ValidationResult,
)

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def validator():
    """Create a DataValidator instance."""
    return DataValidator(
        z_score_threshold=3.0,
        volume_spike_threshold=3.0,
        max_price_jump_percent=10.0,
        max_timestamp_gap_seconds=5.0,
    )


@pytest.fixture
def sample_tick():
    """Create a sample TickData."""
    return TickData(
        symbol="BTCUSDT",
        timestamp=datetime.utcnow(),
        price=43500.0,
        volume=100.0,
        bid=43499.0,
        ask=43501.0,
        bid_volume=50.0,
        ask_volume=50.0,
    )


@pytest.fixture
def mock_binance_client():
    """Create a mock BinanceClient."""
    client = AsyncMock()
    client.subscribe_ticker_updates = AsyncMock()
    client.close = AsyncMock()
    return client


@pytest.fixture
def collector(mock_binance_client):
    """Create a MarketDataCollector instance with mocked client."""
    return MarketDataCollector(
        symbols=["BTCUSDT", "ETHUSDT"],
        binance_client=mock_binance_client,
    )


# ============================================================================
# DataValidator Tests
# ============================================================================


class TestDataValidator:
    """Test suite for DataValidator class."""

    def test_validator_initialization(self, validator):
        """Test validator initialization with default parameters."""
        assert validator.z_score_threshold == 3.0
        assert validator.volume_spike_threshold == 3.0
        assert validator.max_price_jump_percent == 10.0
        assert validator.max_timestamp_gap_seconds == 5.0
        assert validator.window_size == 20

    def test_validate_normal_tick(self, validator, sample_tick):
        """Test validation of a normal, valid tick."""
        # Add some baseline data to the validator windows
        validator.price_window[sample_tick.symbol] = [43500.0, 43505.0, 43495.0]
        validator.volume_window[sample_tick.symbol] = [100.0, 105.0, 95.0]
        validator.timestamp_window[sample_tick.symbol] = [
            sample_tick.timestamp - timedelta(seconds=2),
            sample_tick.timestamp - timedelta(seconds=1),
        ]

        result = validator.validate(sample_tick)

        assert result.is_valid is True
        assert len(result.anomalies) == 0
        assert all(result.quality_flags.values())

    def test_validate_negative_price(self, validator):
        """Test validation rejects negative prices."""
        tick = TickData(
            symbol="BTCUSDT",
            timestamp=datetime.utcnow(),
            price=-100.0,
            volume=100.0,
            bid=43499.0,
            ask=43501.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        result = validator.validate(tick)

        assert result.is_valid is False
        assert "negative_or_zero_price" in result.anomalies
        assert result.quality_flags["price_valid"] is False

    def test_validate_negative_volume(self, validator):
        """Test validation rejects negative volume."""
        tick = TickData(
            symbol="BTCUSDT",
            timestamp=datetime.utcnow(),
            price=43500.0,
            volume=-100.0,
            bid=43499.0,
            ask=43501.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        result = validator.validate(tick)

        assert result.is_valid is False
        assert "negative_volume" in result.anomalies
        assert result.quality_flags["volume_valid"] is False

    def test_validate_invalid_bid_ask(self, validator):
        """Test validation detects invalid bid/ask spreads."""
        tick = TickData(
            symbol="BTCUSDT",
            timestamp=datetime.utcnow(),
            price=43500.0,
            volume=100.0,
            bid=43501.0,  # Bid > ask is invalid
            ask=43499.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        result = validator.validate(tick)

        assert result.is_valid is False
        assert "invalid_bid_ask_spread" in result.anomalies
        assert result.quality_flags["bid_ask_valid"] is False

    def test_validate_price_outlier_zscore(self, validator):
        """Test detection of price outliers via z-score."""
        # Build baseline prices
        baseline_prices = [43500.0] * 5 + [43502.0, 43498.0, 43501.0, 43499.0]

        # Initialize windows first
        validator.price_window["BTCUSDT"] = validator.price_window.get(
            "BTCUSDT", __import__("collections").deque(maxlen=validator.window_size)
        )
        validator.volume_window["BTCUSDT"] = validator.volume_window.get(
            "BTCUSDT", __import__("collections").deque(maxlen=validator.window_size)
        )
        validator.timestamp_window["BTCUSDT"] = validator.timestamp_window.get(
            "BTCUSDT", __import__("collections").deque(maxlen=validator.window_size)
        )

        for p in baseline_prices:
            validator.price_window["BTCUSDT"].append(p)

        # Extreme outlier
        tick = TickData(
            symbol="BTCUSDT",
            timestamp=datetime.utcnow(),
            price=45000.0,  # 3.5% jump
            volume=100.0,
            bid=45000.0,
            ask=45001.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        result = validator.validate(tick)

        assert result.is_valid is False
        assert any(
            "price_outlier" in a or "excessive_price_jump" in a
            for a in result.anomalies
        )
        assert result.quality_flags["price_valid"] is False

    def test_validate_volume_spike(self, validator):
        """Test detection of volume spikes."""
        # Build baseline volumes
        baseline_volumes = [100.0] * 10

        # Initialize windows first
        validator.price_window["BTCUSDT"] = validator.price_window.get(
            "BTCUSDT", __import__("collections").deque(maxlen=validator.window_size)
        )
        validator.volume_window["BTCUSDT"] = validator.volume_window.get(
            "BTCUSDT", __import__("collections").deque(maxlen=validator.window_size)
        )
        validator.timestamp_window["BTCUSDT"] = validator.timestamp_window.get(
            "BTCUSDT", __import__("collections").deque(maxlen=validator.window_size)
        )

        for v in baseline_volumes:
            validator.volume_window["BTCUSDT"].append(v)

        # Volume spike (4x normal)
        tick = TickData(
            symbol="BTCUSDT",
            timestamp=datetime.utcnow(),
            price=43500.0,
            volume=400.0,
            bid=43499.0,
            ask=43501.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        result = validator.validate(tick)

        assert result.is_valid is False
        assert any("volume_spike" in a for a in result.anomalies)
        assert result.quality_flags["volume_valid"] is False

    def test_validate_timestamp_gap(self, validator):
        """Test detection of timestamp gaps."""
        base_time = datetime.utcnow()

        # Initialize windows first
        validator.price_window["BTCUSDT"] = validator.price_window.get(
            "BTCUSDT", __import__("collections").deque(maxlen=validator.window_size)
        )
        validator.volume_window["BTCUSDT"] = validator.volume_window.get(
            "BTCUSDT", __import__("collections").deque(maxlen=validator.window_size)
        )
        validator.timestamp_window["BTCUSDT"] = validator.timestamp_window.get(
            "BTCUSDT", __import__("collections").deque(maxlen=validator.window_size)
        )

        # Set baseline timestamps
        validator.timestamp_window["BTCUSDT"].append(base_time - timedelta(seconds=6))

        # Create tick with large gap
        tick = TickData(
            symbol="BTCUSDT",
            timestamp=base_time,
            price=43500.0,
            volume=100.0,
            bid=43499.0,
            ask=43501.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        result = validator.validate(tick)

        assert result.is_valid is False
        assert any("timestamp_gap" in a for a in result.anomalies)
        assert result.quality_flags["timestamp_valid"] is False

    def test_validate_backwards_timestamp(self, validator):
        """Test detection of backwards timestamps."""
        base_time = datetime.utcnow()

        # Initialize windows first
        validator.price_window["BTCUSDT"] = validator.price_window.get(
            "BTCUSDT", __import__("collections").deque(maxlen=validator.window_size)
        )
        validator.volume_window["BTCUSDT"] = validator.volume_window.get(
            "BTCUSDT", __import__("collections").deque(maxlen=validator.window_size)
        )
        validator.timestamp_window["BTCUSDT"] = validator.timestamp_window.get(
            "BTCUSDT", __import__("collections").deque(maxlen=validator.window_size)
        )

        # Set baseline timestamp
        validator.timestamp_window["BTCUSDT"].append(base_time)

        # Create tick with earlier timestamp
        tick = TickData(
            symbol="BTCUSDT",
            timestamp=base_time - timedelta(seconds=1),
            price=43500.0,
            volume=100.0,
            bid=43499.0,
            ask=43501.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        result = validator.validate(tick)

        assert result.is_valid is False
        assert "backwards_timestamp" in result.anomalies
        assert result.quality_flags["timestamp_valid"] is False

    def test_validator_maintains_rolling_window(self, validator):
        """Test that validator maintains rolling windows for statistics."""
        tick1 = TickData(
            symbol="BTCUSDT",
            timestamp=datetime.utcnow(),
            price=43500.0,
            volume=100.0,
            bid=43499.0,
            ask=43501.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        validator.validate(tick1)

        assert len(validator.price_window["BTCUSDT"]) == 1
        assert len(validator.volume_window["BTCUSDT"]) == 1
        assert len(validator.timestamp_window["BTCUSDT"]) == 1

        # Second tick should increase window
        tick2 = TickData(
            symbol="BTCUSDT",
            timestamp=datetime.utcnow() + timedelta(seconds=1),
            price=43505.0,
            volume=105.0,
            bid=43504.0,
            ask=43506.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        validator.validate(tick2)

        assert len(validator.price_window["BTCUSDT"]) == 2
        assert validator.price_window["BTCUSDT"][-1] == 43505.0


# ============================================================================
# TickData Tests
# ============================================================================


class TestTickData:
    """Test suite for TickData dataclass."""

    def test_tick_data_creation(self):
        """Test creating a TickData instance."""
        tick = TickData(
            symbol="BTCUSDT",
            timestamp=datetime.utcnow(),
            price=43500.0,
            volume=100.0,
            bid=43499.0,
            ask=43501.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        assert tick.symbol == "BTCUSDT"
        assert tick.price == 43500.0
        assert tick.volume == 100.0
        assert tick.bid == 43499.0
        assert tick.ask == 43501.0

    def test_tick_data_timestamp(self):
        """Test TickData timestamp handling."""
        now = datetime.utcnow()
        tick = TickData(
            symbol="BTCUSDT",
            timestamp=now,
            price=43500.0,
            volume=100.0,
            bid=43499.0,
            ask=43501.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        assert tick.timestamp == now


# ============================================================================
# MarketDataCollector Tests
# ============================================================================


class TestMarketDataCollector:
    """Test suite for MarketDataCollector class."""

    def test_collector_initialization(self, collector, mock_binance_client):
        """Test collector initialization."""
        assert collector.symbols == ["BTCUSDT", "ETHUSDT"]
        assert collector.is_running is False
        assert collector.binance_client == mock_binance_client
        assert collector.validator is not None
        assert len(collector._on_data_callbacks) == 0

    def test_collector_initialization_with_custom_validator(self, mock_binance_client):
        """Test collector initialization with custom validator."""
        custom_validator = DataValidator(z_score_threshold=2.0)
        collector = MarketDataCollector(
            symbols=["BTCUSDT"],
            binance_client=mock_binance_client,
            validator=custom_validator,
        )

        assert collector.validator == custom_validator

    def test_get_metrics_initial_state(self, collector):
        """Test get_metrics returns correct initial state."""
        metrics = collector.get_metrics()

        assert metrics["running"] is False
        assert metrics["symbols"] == ["BTCUSDT", "ETHUSDT"]
        assert metrics["total_ticks_received"] == 0
        assert metrics["total_ticks_stored"] == 0
        assert metrics["total_anomalies_detected"] == 0
        assert metrics["connection_state"] == "disconnected"

    def test_register_callback(self, collector):
        """Test registering a callback."""

        async def dummy_callback(tick):
            pass

        collector.register_callback(dummy_callback)

        assert len(collector._on_data_callbacks) == 1
        assert collector._on_data_callbacks[0] == dummy_callback

    def test_parse_ticker_valid(self, collector):
        """Test parsing a valid Binance WebSocket ticker."""
        ticker = {
            "timestamp": int(datetime.utcnow().timestamp() * 1000),
            "c": 43500.0,  # Last trade price
            "v": 100.0,  # Total traded base asset volume
            "b": 43499.0,  # Best bid price
            "a": 43501.0,  # Best ask price
            "B": 50.0,  # Best bid quantity
            "A": 50.0,  # Best ask quantity
        }

        tick = collector._parse_ticker("BTCUSDT", ticker)

        assert tick.symbol == "BTCUSDT"
        assert tick.price == 43500.0
        assert tick.volume == 100.0
        assert tick.bid == 43499.0
        assert tick.ask == 43501.0

    def test_parse_ticker_with_invalid_timestamp(self, collector):
        """Test parsing ticker with invalid timestamp."""
        ticker = {
            "timestamp": 0,  # Invalid timestamp
            "last": 43500.0,
            "quoteVolume": 100.0,
            "bid": 43499.0,
            "ask": 43501.0,
            "bidVolume": 50.0,
            "askVolume": 50.0,
        }

        tick = collector._parse_ticker("BTCUSDT", ticker)

        # Should use current time
        assert tick.symbol == "BTCUSDT"
        assert tick.timestamp.year >= 2025

    def test_parse_ticker_missing_fields(self, collector):
        """Test parsing ticker with missing optional fields."""
        ticker = {
            "timestamp": int(datetime.utcnow().timestamp() * 1000),
            "c": 43500.0,  # Last trade price
            "v": 100.0,  # Total traded base asset volume
            # Missing b, a, B, A (bid, ask, bidVolume, askVolume)
        }

        tick = collector._parse_ticker("BTCUSDT", ticker)

        assert tick.symbol == "BTCUSDT"
        assert tick.price == 43500.0
        assert tick.bid == 43500.0  # Falls back to price
        assert tick.ask == 43500.0  # Falls back to price

    @pytest.mark.asyncio
    async def test_store_tick_success(self, collector):
        """Test storing a tick in database."""
        tick = TickData(
            symbol="BTCUSDT",
            timestamp=datetime.utcnow(),
            price=43500.0,
            volume=100.0,
            bid=43499.0,
            ask=43501.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        validation_result = ValidationResult(
            is_valid=True, anomalies=[], quality_flags={}
        )

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_pool_fn:
            mock_pool = AsyncMock()
            mock_pool_fn.return_value = mock_pool

            await collector._store_tick(tick, validation_result)

            mock_pool.execute.assert_called_once()
            assert collector.metrics.total_ticks_stored == 1

    @pytest.mark.asyncio
    async def test_publish_event_to_redis(self, collector):
        """Test publishing event to Redis Streams."""
        tick = TickData(
            symbol="BTCUSDT",
            timestamp=datetime.utcnow(),
            price=43500.0,
            volume=100.0,
            bid=43499.0,
            ask=43501.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        validation_result = ValidationResult(
            is_valid=True, anomalies=[], quality_flags={"price_valid": True}
        )

        # Mock Redis client
        mock_redis = AsyncMock()
        collector.redis_client = mock_redis

        await collector._publish_event(tick, validation_result)

        mock_redis.xadd.assert_called_once()
        call_args = mock_redis.xadd.call_args
        stream_key = call_args[0][0]
        event_data = call_args[0][1]

        assert stream_key == "market_data:BTCUSDT"
        assert event_data["symbol"] == "BTCUSDT"
        assert event_data["price"] == "43500.0"
        assert event_data["is_valid"] == "True"

    @pytest.mark.asyncio
    async def test_publish_event_redis_unavailable(self, collector):
        """Test graceful handling when Redis is unavailable."""
        tick = TickData(
            symbol="BTCUSDT",
            timestamp=datetime.utcnow(),
            price=43500.0,
            volume=100.0,
            bid=43499.0,
            ask=43501.0,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        validation_result = ValidationResult(
            is_valid=True, anomalies=[], quality_flags={}
        )

        # Mock Redis client that raises error
        mock_redis = AsyncMock()
        mock_redis.xadd.side_effect = Exception("Redis connection error")
        collector.redis_client = mock_redis

        # Should not raise, just log warning
        await collector._publish_event(tick, validation_result)

    @pytest.mark.asyncio
    async def test_on_ticker_update_callback_invoked(self, collector):
        """Test that callbacks are invoked on ticker update."""
        callback_called = []

        async def test_callback(tick):
            callback_called.append(tick)

        collector.register_callback(test_callback)

        ticker = {
            "timestamp": int(datetime.utcnow().timestamp() * 1000),
            "last": 43500.0,
            "quoteVolume": 100.0,
            "bid": 43499.0,
            "ask": 43501.0,
            "bidVolume": 50.0,
            "askVolume": 50.0,
        }

        with patch("src.collectors.market_data_collector.get_db_pool"):
            await collector._on_ticker_update("BTCUSDT", ticker)

        assert len(callback_called) == 1
        assert callback_called[0].symbol == "BTCUSDT"
        assert collector.metrics.total_ticks_received == 1

    @pytest.mark.asyncio
    async def test_metrics_update_on_tick(self, collector):
        """Test that metrics are updated on each tick."""
        assert collector.metrics.total_ticks_received == 0
        assert collector.metrics.connection_state == "disconnected"

        ticker = {
            "timestamp": int(datetime.utcnow().timestamp() * 1000),
            "last": 43500.0,
            "quoteVolume": 100.0,
            "bid": 43499.0,
            "ask": 43501.0,
            "bidVolume": 50.0,
            "askVolume": 50.0,
        }

        with patch("src.collectors.market_data_collector.get_db_pool"):
            await collector._on_ticker_update("BTCUSDT", ticker)

        assert collector.metrics.total_ticks_received == 1
        assert collector.metrics.connection_state == "connected"
        assert collector.metrics.last_update_timestamp is not None

    def test_get_metrics_calculates_completeness(self, collector):
        """Test that get_metrics calculates data completeness."""
        collector.metrics.total_ticks_received = 100
        collector.metrics.total_ticks_stored = 99

        metrics = collector.get_metrics()

        assert metrics["data_completeness_percent"] == 99.0

    def test_get_metrics_calculates_uptime(self, collector):
        """Test that get_metrics calculates uptime."""
        collector._start_time = datetime.utcnow() - timedelta(seconds=10)

        metrics = collector.get_metrics()

        assert 9 <= metrics["uptime_seconds"] <= 11  # Allow 1s tolerance


# ============================================================================
# Integration Tests
# ============================================================================


class TestMarketDataCollectorIntegration:
    """Integration tests for market data collector."""

    @pytest.mark.asyncio
    async def test_collector_startup_and_shutdown(self, collector, mock_binance_client):
        """Test collector start/stop lifecycle."""

        # Mock the subscribe method to not actually start
        async def mock_subscribe(*args, **kwargs):
            # Simulate startup
            collector.is_running = True
            await asyncio.sleep(0.1)
            collector.is_running = False

        mock_binance_client.subscribe_ticker_updates.side_effect = mock_subscribe

        # Start collector
        await collector.start()

        # Should have called subscribe on binance client
        mock_binance_client.subscribe_ticker_updates.assert_called_once()

        # Stop collector
        await collector.stop()

        assert collector.is_running is False


# ============================================================================
# ValidationResult Tests
# ============================================================================


class TestValidationResult:
    """Test suite for ValidationResult dataclass."""

    def test_validation_result_valid(self):
        """Test creating a valid ValidationResult."""
        result = ValidationResult(
            is_valid=True, anomalies=[], quality_flags={"price_valid": True}
        )

        assert result.is_valid is True
        assert len(result.anomalies) == 0

    def test_validation_result_invalid(self):
        """Test creating an invalid ValidationResult."""
        result = ValidationResult(
            is_valid=False,
            anomalies=["price_outlier", "volume_spike"],
            quality_flags={"price_valid": False, "volume_valid": False},
        )

        assert result.is_valid is False
        assert len(result.anomalies) == 2
        assert "price_outlier" in result.anomalies


# ============================================================================
# CollectorMetrics Tests
# ============================================================================


class TestCollectorMetrics:
    """Test suite for CollectorMetrics dataclass."""

    def test_metrics_initialization(self):
        """Test creating a CollectorMetrics instance."""
        metrics = CollectorMetrics()

        assert metrics.total_ticks_received == 0
        assert metrics.total_ticks_stored == 0
        assert metrics.total_anomalies_detected == 0
        assert metrics.connection_state == "disconnected"
        assert metrics.uptime_seconds == 0.0

    def test_metrics_updates(self):
        """Test updating metrics."""
        metrics = CollectorMetrics()

        metrics.total_ticks_received = 100
        metrics.total_ticks_stored = 99
        metrics.total_anomalies_detected = 5
        metrics.connection_state = "connected"

        assert metrics.total_ticks_received == 100
        assert metrics.total_ticks_stored == 99
