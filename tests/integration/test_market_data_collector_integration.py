"""Integration tests for MarketDataCollector with real/mock infrastructure.

These tests verify end-to-end functionality including:
- Real WebSocket connections to Binance (or mock)
- Database persistence (TimescaleDB)
- Redis event publishing
- Strategy callback integration
- Collector lifecycle management
- Metrics accumulation
- Error handling and recovery

Marks: @pytest.mark.integration
"""

import asyncio
from datetime import datetime, timedelta
from typing import Dict
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

from src.collectors.market_data_collector import (
    DataValidator,
    MarketDataCollector,
    TickData,
)
from src.execution.binance_future_client import BinanceFuturesClient

# Mark all tests in this file as integration tests
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


# ============================================================================
# Fixtures
# ============================================================================


@pytest_asyncio.fixture
async def mock_binance_client():
    """Create a mock BinanceFuturesClient for testing."""
    client = AsyncMock(spec=BinanceFuturesClient)
    client.watch_ticker = AsyncMock()
    client.close = AsyncMock()
    yield client
    await client.close()


@pytest_asyncio.fixture
async def collector_with_mock_client(mock_binance_client, sample_symbols, validator):
    """Create a collector instance for testing."""
    collector = MarketDataCollector(
        symbols=sample_symbols,
        binance_client=mock_binance_client,
        validator=validator,
    )
    yield collector
    # Cleanup
    if collector.is_running:
        await collector.stop()


@pytest_asyncio.fixture
async def mock_redis_client():
    """Create a mock Redis client."""
    return AsyncMock()


@pytest_asyncio.fixture
async def mock_db_pool():
    """Create a mock database pool."""
    pool = AsyncMock()
    pool.execute = AsyncMock()
    return pool


@pytest_asyncio.fixture
async def mock_strategy():
    """Create a mock trading strategy."""
    strategy = AsyncMock()
    strategy.on_tick = AsyncMock()
    return strategy


@pytest.fixture
def sample_symbols():
    """Standard set of test symbols."""
    return ["BTCUSDT", "ETHUSDT", "BNBUSDT"]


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
def sample_ticker_data():
    """Generate sample ticker data in CCXT format."""

    def _generate_ticker(symbol: str, price: float = 45000.0) -> Dict:
        return {
            "symbol": symbol,
            "timestamp": int(datetime.utcnow().timestamp() * 1000),
            "c": price,  # Close price
            "v": 100.0,  # Volume
            "b": price - 1.0,  # Bid
            "a": price + 1.0,  # Ask
            "B": 50.0,  # Bid volume
            "A": 50.0,  # Ask volume
        }

    return _generate_ticker


# ============================================================================
# Integration Tests - Collector Lifecycle
# ============================================================================


class TestCollectorLifecycle:
    """Test collector start/stop and state management."""

    async def test_collector_initialization(self, collector, sample_symbols, validator):
        """Verify collector initializes with correct configuration."""
        assert collector.symbols == sample_symbols
        assert collector.validator is validator
        assert collector.is_running is False
        assert collector.metrics.connection_state == "disconnected"
        assert collector.metrics.total_ticks_received == 0
        assert collector.metrics.total_ticks_stored == 0

    async def test_collector_start_success(
        self, mock_binance_client, sample_symbols, validator
    ):
        """Verify collector starts successfully."""
        collector = MarketDataCollector(
            symbols=sample_symbols,
            binance_client=mock_binance_client,
            validator=validator,
        )

        # Mock the watch_ticker to simulate long-running connection
        # It should set connection state to connected then wait indefinitely
        async def mock_watch(symbols, callback):
            collector.metrics.connection_state = "connected"
            # Simulate a long-running watch task that we'll cancel
            await asyncio.sleep(10)

        mock_binance_client.watch_ticker.side_effect = mock_watch

        # Start collector as a background task
        start_task = asyncio.create_task(collector.start())

        # Give it time to start and set connection state
        await asyncio.sleep(0.05)

        # Verify collector is running and connected
        assert collector.is_running is True
        assert collector.metrics.connection_state == "connected"
        assert collector._start_time is not None

        # Cancel the start task since it's blocking
        start_task.cancel()
        try:
            await start_task
        except asyncio.CancelledError:
            pass

        # Verify collector stopped cleanly
        await collector.stop()
        assert collector.is_running is False

    async def test_collector_stop(self, collector):
        """Verify collector stops cleanly."""
        collector.is_running = True
        collector.metrics.connection_state = "connected"

        await collector.stop()

        assert collector.is_running is False
        assert collector.metrics.connection_state == "disconnected"

    async def test_collector_double_stop_is_safe(self, collector):
        """Verify stopping an already-stopped collector is safe."""
        collector.is_running = False
        await collector.stop()  # Should not raise

        assert collector.is_running is False

    async def test_collector_start_when_already_running(
        self, collector, mock_binance_client
    ):
        """Verify starting an already-running collector is handled."""
        collector.is_running = True

        # Calling start again should just log warning, not crash
        start_task = asyncio.create_task(collector.start())
        await asyncio.sleep(0.05)

        # Should exit early
        assert mock_binance_client.watch_ticker.call_count == 0

        collector.is_running = False

    async def test_lifecycle(
        self,
        collector,
    ):

        # Mock the watch_ticker to simulate long-running connection
        # It should set connection state to connected then wait indefinitely
        async def mock_watch(symbols, callback):
            collector.metrics.connection_state = "connected"
            # Simulate a long-running watch task that we'll cancel
            await asyncio.sleep(10)

        # Start collector as a background task
        start_task = asyncio.create_task(collector.start())

        # Give it time to start and set connection state
        await asyncio.sleep(3)

        # Verify collector is running and connected
        assert collector.is_running is True
        assert collector.metrics.connection_state == "connected"
        assert collector._start_time is not None

        # Cancel the start task since it's blocking
        start_task.cancel()
        try:
            await start_task
        except asyncio.CancelledError:
            pass

        # Verify collector stopped cleanly
        await collector.stop()
        assert collector.is_running is False


# ============================================================================
# Integration Tests - Ticker Processing
# ============================================================================


class TestTickerProcessing:
    """Test ticker data reception, parsing, and processing."""

    async def test_ticker_parsing(self, collector, sample_ticker_data):
        """Verify ticker data is parsed correctly."""
        ticker_data = sample_ticker_data("BTCUSDT", price=45000.0)
        tick = collector._parse_ticker("BTCUSDT", ticker_data)

        assert tick.symbol == "BTCUSDT"
        assert tick.price == 45000.0
        assert tick.volume == 100.0
        assert tick.bid == 44999.0
        assert tick.ask == 45001.0
        assert isinstance(tick.timestamp, datetime)

    async def test_ticker_parsing_with_fallback_timestamp(self, collector):
        """Verify ticker parsing handles missing/invalid timestamps."""
        # Ticker with invalid timestamp (before 2020)
        ticker_data = {
            "symbol": "BTCUSDT",
            "timestamp": 0,  # Invalid
            "c": 45000.0,
            "v": 100.0,
            "b": 44999.0,
            "a": 45001.0,
        }

        tick = collector._parse_ticker("BTCUSDT", ticker_data)

        # Should use current time as fallback
        assert tick.timestamp.year >= 2020
        assert (datetime.utcnow() - tick.timestamp).total_seconds() < 1.0

    async def test_on_ticker_update_success(
        self, collector, mock_binance_client, sample_ticker_data
    ):
        """Verify ticker update is processed successfully."""
        collector.is_running = True
        ticker_data = sample_ticker_data("BTCUSDT", price=45000.0)

        # Mock database operations
        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            await collector._on_ticker_update("BTCUSDT", ticker_data)

            # Verify metrics were updated
            assert collector.metrics.total_ticks_received == 1
            assert collector.metrics.total_ticks_stored == 1
            assert collector.metrics.connection_state == "connected"

            # Verify database was called
            mock_pool.execute.assert_called_once()

    async def test_on_ticker_update_with_invalid_data(
        self, collector, sample_ticker_data
    ):
        """Verify ticker updates with invalid data are handled."""
        collector.is_running = True

        # Create invalid ticker (negative price)
        ticker_data = sample_ticker_data("BTCUSDT", price=-1000.0)

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            await collector._on_ticker_update("BTCUSDT", ticker_data)

            # Tick should still be stored and counted, but anomalies noted
            assert collector.metrics.total_ticks_received == 1
            assert collector.metrics.total_anomalies_detected == 1

    async def test_on_ticker_update_multiple_symbols(
        self, collector, sample_ticker_data
    ):
        """Verify collector handles ticks from multiple symbols."""
        collector.is_running = True

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            # Send ticks for different symbols
            for symbol in ["BTCUSDT", "ETHUSDT", "BNBUSDT"]:
                ticker_data = sample_ticker_data(symbol)
                await collector._on_ticker_update(symbol, ticker_data)

            assert collector.metrics.total_ticks_received == 3
            assert collector.metrics.total_ticks_stored == 3
            assert mock_pool.execute.call_count == 3


# ============================================================================
# Integration Tests - Strategy Callbacks
# ============================================================================


class TestStrategyIntegration:
    """Test integration with trading strategy."""

    async def test_strategy_on_tick_called(
        self,
        mock_binance_client,
        sample_symbols,
        validator,
        mock_strategy,
        sample_ticker_data,
    ):
        """Verify strategy.on_tick is called with tick data."""
        collector = MarketDataCollector(
            symbols=sample_symbols,
            binance_client=mock_binance_client,
            validator=validator,
            strategy=mock_strategy,
        )
        collector.is_running = True

        ticker_data = sample_ticker_data("BTCUSDT", price=45000.0)

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            await collector._on_ticker_update("BTCUSDT", ticker_data)

            # Verify strategy was called
            mock_strategy.on_tick.assert_called_once()
            call_args = mock_strategy.on_tick.call_args

            # Verify call signature
            assert call_args[0][0] == "BTCUSDT"  # symbol
            assert isinstance(call_args[0][1], dict)  # tick data dict
            assert call_args[0][1]["price"] == 45000.0

        await collector.stop()

    async def test_strategy_exception_handling(
        self,
        mock_binance_client,
        sample_symbols,
        validator,
        mock_strategy,
        sample_ticker_data,
    ):
        """Verify collector continues if strategy raises exception."""
        collector = MarketDataCollector(
            symbols=sample_symbols,
            binance_client=mock_binance_client,
            validator=validator,
            strategy=mock_strategy,
        )
        collector.is_running = True

        # Strategy raises exception
        mock_strategy.on_tick.side_effect = RuntimeError("Strategy error")

        ticker_data = sample_ticker_data("BTCUSDT")

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            # Should not raise
            await collector._on_ticker_update("BTCUSDT", ticker_data)

            # Tick should still be processed
            assert collector.metrics.total_ticks_received == 1
            assert collector.metrics.total_ticks_stored == 1

        await collector.stop()


# ============================================================================
# Integration Tests - Callbacks
# ============================================================================


class TestCallbackIntegration:
    """Test custom callback registration and invocation."""

    async def test_register_and_invoke_callback(self, collector, sample_ticker_data):
        """Verify registered callbacks are invoked on ticks."""
        collector.is_running = True
        callback = AsyncMock()
        collector.register_callback(callback)

        ticker_data = sample_ticker_data("BTCUSDT")

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            await collector._on_ticker_update("BTCUSDT", ticker_data)

            # Verify callback was invoked
            callback.assert_called_once()
            called_tick = callback.call_args[0][0]
            assert isinstance(called_tick, TickData)
            assert called_tick.symbol == "BTCUSDT"

    async def test_multiple_callbacks(self, collector, sample_ticker_data):
        """Verify multiple callbacks are all invoked."""
        collector.is_running = True
        callbacks = [AsyncMock() for _ in range(3)]

        for callback in callbacks:
            collector.register_callback(callback)

        ticker_data = sample_ticker_data("BTCUSDT")

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            await collector._on_ticker_update("BTCUSDT", ticker_data)

            # All callbacks should be called
            for callback in callbacks:
                callback.assert_called_once()

    async def test_callback_exception_handling(self, collector, sample_ticker_data):
        """Verify collector continues if callback raises exception."""
        collector.is_running = True

        callback_ok = AsyncMock()
        callback_error = AsyncMock()
        callback_error.side_effect = RuntimeError("Callback error")
        callback_ok2 = AsyncMock()

        collector.register_callback(callback_ok)
        collector.register_callback(callback_error)
        collector.register_callback(callback_ok2)

        ticker_data = sample_ticker_data("BTCUSDT")

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            # Should not raise
            await collector._on_ticker_update("BTCUSDT", ticker_data)

            # First callback should be called
            callback_ok.assert_called_once()

            # Error callback was called (but raised)
            callback_error.assert_called_once()

            # Second callback should be called despite error in first
            callback_ok2.assert_called_once()


# ============================================================================
# Integration Tests - Database Persistence
# ============================================================================


class TestDatabasePersistence:
    """Test tick data storage to database."""

    async def test_tick_storage_success(self, collector, sample_ticker_data):
        """Verify tick data is stored successfully."""
        collector.is_running = True
        ticker_data = sample_ticker_data("BTCUSDT", price=45000.0)

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            await collector._on_ticker_update("BTCUSDT", ticker_data)

            # Verify database insert was called
            mock_pool.execute.assert_called_once()
            call_args = mock_pool.execute.call_args

            # Verify query structure
            query = call_args[0][0]
            assert "INSERT INTO trading.market_data" in query

            # Verify parameters
            params = call_args[0][1:]
            assert params[1] == "BTCUSDT"  # symbol
            assert params[3] == 45000.0  # price

    async def test_tick_storage_failure_handling(self, collector, sample_ticker_data):
        """Verify collector handles database storage failures gracefully."""
        collector.is_running = True
        ticker_data = sample_ticker_data("BTCUSDT")

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock(side_effect=RuntimeError("DB error"))
            mock_get_pool.return_value = mock_pool

            # Should not raise
            await collector._on_ticker_update("BTCUSDT", ticker_data)

            # Tick count should still increase
            assert collector.metrics.total_ticks_received == 1
            # But stored count should not
            assert collector.metrics.total_ticks_stored == 0

    async def test_batch_tick_storage(self, collector, sample_ticker_data):
        """Verify multiple ticks are stored correctly."""
        collector.is_running = True

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            # Store ticks for multiple symbols
            for i, symbol in enumerate(["BTCUSDT", "ETHUSDT", "BNBUSDT"]):
                ticker_data = sample_ticker_data(symbol, price=45000.0 + (i * 1000))
                await collector._on_ticker_update(symbol, ticker_data)

            assert collector.metrics.total_ticks_stored == 3
            assert mock_pool.execute.call_count == 3


# ============================================================================
# Integration Tests - Metrics
# ============================================================================


class TestMetrics:
    """Test metrics collection and reporting."""

    async def test_metrics_accumulation(self, collector, sample_ticker_data):
        """Verify metrics are accumulated correctly."""
        collector.is_running = True

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            # Process several ticks
            for i in range(5):
                ticker_data = sample_ticker_data("BTCUSDT")
                await collector._on_ticker_update("BTCUSDT", ticker_data)

            assert collector.metrics.total_ticks_received == 5
            assert collector.metrics.total_ticks_stored == 5

    async def test_anomaly_tracking(self, collector, sample_ticker_data):
        """Verify anomalies are tracked in metrics."""
        collector.is_running = True

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            # Send some valid ticks
            for _ in range(3):
                ticker_data = sample_ticker_data("BTCUSDT", price=45000.0)
                await collector._on_ticker_update("BTCUSDT", ticker_data)

            # Send invalid tick
            invalid_ticker = sample_ticker_data("BTCUSDT", price=-100.0)
            await collector._on_ticker_update("BTCUSDT", invalid_ticker)

            assert collector.metrics.total_ticks_received == 4
            assert collector.metrics.total_anomalies_detected >= 1

    async def test_get_metrics_dict(self, collector, sample_ticker_data):
        """Verify get_metrics returns correct dictionary format."""
        collector.is_running = True
        collector._start_time = datetime.utcnow() - timedelta(seconds=10)

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            ticker_data = sample_ticker_data("BTCUSDT")
            await collector._on_ticker_update("BTCUSDT", ticker_data)

            metrics = collector.get_metrics()

            assert isinstance(metrics, dict)
            assert "running" in metrics
            assert "symbols" in metrics
            assert "total_ticks_received" in metrics
            assert "total_ticks_stored" in metrics
            assert "total_anomalies_detected" in metrics
            assert "data_completeness_percent" in metrics
            assert "connection_state" in metrics
            assert "uptime_seconds" in metrics

            # Verify values
            assert metrics["running"] is True
            assert metrics["total_ticks_received"] == 1
            assert metrics["total_ticks_stored"] == 1
            assert metrics["uptime_seconds"] >= 10.0
            assert metrics["data_completeness_percent"] == 100.0

    async def test_completeness_calculation(self, collector, sample_ticker_data):
        """Verify data completeness percentage is calculated correctly."""
        collector.is_running = True

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            # Process 10 ticks successfully
            for _ in range(10):
                ticker_data = sample_ticker_data("BTCUSDT")
                await collector._on_ticker_update("BTCUSDT", ticker_data)

            metrics = collector.get_metrics()
            assert metrics["data_completeness_percent"] == 100.0

        # Simulate failed storage
        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock(side_effect=RuntimeError("DB error"))
            mock_get_pool.return_value = mock_pool

            # Process 5 more ticks (will fail)
            for _ in range(5):
                ticker_data = sample_ticker_data("BTCUSDT")
                await collector._on_ticker_update("BTCUSDT", ticker_data)

            metrics = collector.get_metrics()
            # 10 stored / 15 received = 66.67%
            assert 66.0 <= metrics["data_completeness_percent"] <= 67.0


# ============================================================================
# Integration Tests - Validation
# ============================================================================


class TestValidationIntegration:
    """Test data validation integration in collector."""

    async def test_valid_ticks_pass_validation(self, collector, sample_ticker_data):
        """Verify valid ticks pass validation."""
        collector.is_running = True

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            ticker_data = sample_ticker_data("BTCUSDT", price=45000.0)
            await collector._on_ticker_update("BTCUSDT", ticker_data)

            # No anomalies should be detected for valid tick
            assert collector.metrics.total_anomalies_detected == 0

    async def test_price_validation_in_collector(self, collector, sample_ticker_data):
        """Verify price validation is performed in collector."""
        collector.is_running = True

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            # Negative price should be detected
            invalid_ticker = sample_ticker_data("BTCUSDT", price=-100.0)
            await collector._on_ticker_update("BTCUSDT", invalid_ticker)

            assert collector.metrics.total_anomalies_detected > 0

    async def test_volume_validation_in_collector(self, collector, sample_ticker_data):
        """Verify volume validation is performed in collector."""
        collector.is_running = True

        # Build validator and collector with smaller window for spike detection
        custom_validator = DataValidator(volume_spike_threshold=2.0)
        collector.validator = custom_validator
        collector.is_running = True

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            # Send baseline volumes
            for _ in range(3):
                ticker = sample_ticker_data("BTCUSDT", price=45000.0)
                ticker["v"] = 100.0  # Volume
                await collector._on_ticker_update("BTCUSDT", ticker)

            # Clear anomaly count
            collector.metrics.total_anomalies_detected = 0

            # Send spike
            spike_ticker = sample_ticker_data("BTCUSDT", price=45000.0)
            spike_ticker["v"] = 500.0  # Volume spike (5x)
            await collector._on_ticker_update("BTCUSDT", spike_ticker)

            # Spike should be detected
            assert collector.metrics.total_anomalies_detected > 0


# ============================================================================
# Integration Tests - Error Handling
# ============================================================================


class TestErrorHandling:
    """Test error handling and recovery."""

    async def test_binance_client_error_handling(
        self, collector_with_mock_client, mock_binance_client
    ):
        """Verify collector handles BinanceClient errors."""
        # Set up the mock to raise an error
        mock_binance_client.watch_ticker.side_effect = RuntimeError("Connection error")

        # Start the collector and expect the error to be raised
        with pytest.raises(RuntimeError, match="Connection error"):
            await asyncio.wait_for(collector_with_mock_client.start(), timeout=1.0)

        # Verify the collector is no longer running
        # (connection_state is set to "disconnected" in finally block after error)
        assert collector_with_mock_client.is_running is False
        assert collector_with_mock_client.metrics.connection_state == "disconnected"

    async def test_ticker_processing_error_recovery(
        self, collector, sample_ticker_data
    ):
        """Verify collector recovers from errors in ticker processing."""
        collector.is_running = True

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            # First call raises error
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock(side_effect=RuntimeError("First error"))
            mock_get_pool.return_value = mock_pool

            ticker_data1 = sample_ticker_data("BTCUSDT")
            await collector._on_ticker_update("BTCUSDT", ticker_data1)

            assert collector.metrics.total_ticks_received == 1

            # Second call succeeds
            mock_pool.execute = AsyncMock()
            ticker_data2 = sample_ticker_data("BTCUSDT")
            await collector._on_ticker_update("BTCUSDT", ticker_data2)

            assert collector.metrics.total_ticks_received == 2
            assert collector.metrics.total_ticks_stored == 1

    async def test_malformed_ticker_handling(self, collector):
        """Verify collector handles malformed ticker data."""
        collector.is_running = True

        # Missing required fields
        malformed_ticker = {
            "symbol": "BTCUSDT",
            # Missing timestamp, price, volume
        }

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            # Should not raise
            await collector._on_ticker_update("BTCUSDT", malformed_ticker)

            # Tick should be processed with default values
            assert collector.metrics.total_ticks_received == 1


# ============================================================================
# Integration Tests - Concurrency
# ============================================================================


class TestConcurrency:
    """Test concurrent operations."""

    async def test_concurrent_tickers_from_multiple_symbols(
        self, collector, sample_ticker_data
    ):
        """Verify collector handles concurrent ticks from multiple symbols."""
        collector.is_running = True

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            # Send ticks concurrently for multiple symbols
            tasks = []
            for symbol in ["BTCUSDT", "ETHUSDT", "BNBUSDT"] * 5:
                ticker_data = sample_ticker_data(symbol)
                task = collector._on_ticker_update(symbol, ticker_data)
                tasks.append(task)

            await asyncio.gather(*tasks)

            assert collector.metrics.total_ticks_received == 15
            assert collector.metrics.total_ticks_stored == 15

    async def test_concurrent_callbacks(self, collector, sample_ticker_data):
        """Verify concurrent callback execution."""
        collector.is_running = True

        callbacks = [AsyncMock() for _ in range(5)]
        for callback in callbacks:
            collector.register_callback(callback)

        with patch("src.collectors.market_data_collector.get_db_pool") as mock_get_pool:
            mock_pool = AsyncMock()
            mock_pool.execute = AsyncMock()
            mock_get_pool.return_value = mock_pool

            ticker_data = sample_ticker_data("BTCUSDT")
            await collector._on_ticker_update("BTCUSDT", ticker_data)

            # All callbacks should be called
            for callback in callbacks:
                callback.assert_called_once()


# ============================================================================
# Integration Tests - State Management
# ============================================================================


class TestStateManagement:
    """Test collector state management."""

    async def test_connection_state_transitions(
        self, mock_binance_client, sample_symbols, validator
    ):
        """Verify connection state transitions correctly."""
        collector = MarketDataCollector(
            symbols=sample_symbols,
            binance_client=mock_binance_client,
            validator=validator,
        )

        assert collector.metrics.connection_state == "disconnected"

        # Simulate state change to connecting
        collector.metrics.connection_state = "connecting"
        assert collector.metrics.connection_state == "connecting"

        # Simulate connected state
        collector.metrics.connection_state = "connected"
        assert collector.metrics.connection_state == "connected"

        # Stop should move to disconnected
        await collector.stop()
        assert collector.metrics.connection_state == "disconnected"

    async def test_running_state_consistency(self, collector):
        """Verify running state is consistent with operations."""
        assert collector.is_running is False

        collector.is_running = True
        assert collector.is_running is True

        # Start time should be set when running
        collector._start_time = datetime.utcnow()
        assert collector._start_time is not None

        await collector.stop()
        assert collector.is_running is False


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])
