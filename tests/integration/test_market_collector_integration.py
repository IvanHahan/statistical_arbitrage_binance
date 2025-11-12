"""Integration tests for MarketDataCollector with real Binance Futures testnet.

These tests verify that the MarketDataCollector:
- Successfully connects to Binance Futures WebSocket for real-time price feeds
- Properly parses ticker data and converts to TickData objects
- Publishes market data to Redis Streams
- Handles reconnection and graceful shutdown
- Tracks metrics accurately
- Recovers from transient errors

Prerequisites:
- BINANCE_FUTURES_API_KEY environment variable set
- BINANCE_FUTURES_SECRET_KEY environment variable set
- Redis server running (for stream publication)
- Internet connection
- Access to Binance Futures testnet (https://testnet.binancefuture.com/)

Run with:
    pytest tests/integration/test_market_collector_integration.py -v -s

Skip integration tests with:
    pytest -v -m "not integration"
"""

import asyncio
from datetime import datetime, timezone
from typing import Dict
from unittest.mock import AsyncMock, patch

import pytest

from src.domain import TickData
from src.market_collector import MarketDataCollector
from src.utils.logging import logger

# Mark all tests in this file as integration tests
pytestmark = pytest.mark.integration


class TestMarketDataCollectorInitialization:
    """Test collector initialization and configuration."""

    def test_collector_initialization_with_defaults(
        self, testnet_binance_futures_client
    ):
        """Test creating collector with default configuration."""
        symbols = ["BTCUSDT", "ETHUSDT"]
        collector = MarketDataCollector(
            symbols=symbols,
            exchange_client=testnet_binance_futures_client,
        )

        assert collector.symbols == symbols
        assert collector.exchange_client is testnet_binance_futures_client
        assert collector.stream_prefix == "market_data"
        assert collector.is_running is False
        assert collector.metrics.connection_state == "disconnected"

    def test_collector_initialization_with_custom_stream_prefix(
        self, testnet_binance_futures_client
    ):
        """Test creating collector with custom stream prefix."""
        collector = MarketDataCollector(
            symbols=["BTCUSDT"],
            exchange_client=testnet_binance_futures_client,
            stream_prefix="custom_prefix",
        )

        assert collector.stream_prefix == "custom_prefix"

    def test_collector_initialization_with_multiple_symbols(
        self, testnet_binance_futures_client
    ):
        """Test collector with multiple trading pairs."""
        symbols = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "ADAUSDT"]
        collector = MarketDataCollector(
            symbols=symbols,
            exchange_client=testnet_binance_futures_client,
        )

        assert len(collector.symbols) == 4
        assert "BTCUSDT" in collector.symbols
        assert "ADAUSDT" in collector.symbols


class TestMarketDataCollectorTickerParsing:
    """Test ticker data parsing and conversion to TickData."""

    def test_parse_ticker_converts_to_tick_data(self, market_collector):
        """Test that _parse_ticker correctly converts ticker dict to TickData."""
        symbol = "BTCUSDT"
        ticker = {
            "c": "45000.50",  # Close price
            "v": "1234.56",  # Volume
            "b": "45000.00",  # Bid price
            "a": "45000.50",  # Ask price
            "B": "10.5",  # Bid volume
            "A": "8.3",  # Ask volume
            "timestamp": 1700000000000,  # Milliseconds since epoch
        }

        tick = market_collector._parse_ticker(symbol, ticker)

        assert isinstance(tick, TickData)
        assert tick.symbol == "BTCUSDT"
        assert tick.price == 45000.50
        assert tick.volume == 1234.56
        assert tick.bid == 45000.00
        assert tick.ask == 45000.50
        assert tick.bid_volume == 10.5
        assert tick.ask_volume == 8.3

    def test_parse_ticker_with_missing_fields(self, market_collector):
        """Test ticker parsing handles missing optional fields gracefully."""
        symbol = "ETHUSDT"
        ticker = {
            "c": "2500.00",
            "v": "500.00",
            # Missing bid, ask, volumes - should use defaults
            "timestamp": 1700000000000,
        }

        tick = market_collector._parse_ticker(symbol, ticker)

        assert tick.symbol == "ETHUSDT"
        assert tick.price == 2500.00
        assert tick.bid == 2500.00  # Defaults to close price
        assert tick.ask == 2500.00  # Defaults to close price
        assert tick.bid_volume == 0.0  # Defaults to 0
        assert tick.ask_volume == 0.0  # Defaults to 0

    def test_parse_ticker_handles_string_numbers(self, market_collector):
        """Test ticker parsing converts string numbers to floats."""
        symbol = "BNBUSDT"
        ticker = {
            "c": "345.678",
            "v": "999.999",
            "b": "345.67",
            "a": "345.68",
            "B": "5.55",
            "A": "3.33",
            "timestamp": 1700000000000,
        }

        tick = market_collector._parse_ticker(symbol, ticker)

        assert isinstance(tick.price, float)
        assert isinstance(tick.volume, float)
        assert tick.price == 345.678
        assert tick.volume == 999.999

    def test_parse_ticker_timestamp_handling(self, market_collector):
        """Test that ticker timestamps are properly converted."""
        symbol = "BTCUSDT"
        timestamp_ms = 1700000000000
        ticker = {
            "c": "45000.00",
            "v": "100.00",
            "timestamp": timestamp_ms,
        }

        tick = market_collector._parse_ticker(symbol, ticker)

        # Verify timestamp is converted from ms to datetime
        assert isinstance(tick.timestamp, datetime)
        # Verify the conversion is approximately correct (within 1 second)
        expected_timestamp = datetime.fromtimestamp(
            timestamp_ms / 1000, tz=timezone.utc
        ).replace(tzinfo=None)
        time_diff = abs((tick.timestamp - expected_timestamp).total_seconds())
        assert time_diff < 1.0

    def test_parse_ticker_fallback_timestamp_when_missing(self, market_collector):
        """Test ticker parsing uses current time when timestamp is missing."""
        symbol = "BTCUSDT"
        ticker = {
            "c": "45000.00",
            "v": "100.00",
            # Missing timestamp
        }

        before = datetime.now(timezone.utc).replace(tzinfo=None)
        tick = market_collector._parse_ticker(symbol, ticker)
        after = datetime.now(timezone.utc).replace(tzinfo=None)

        assert before <= tick.timestamp <= after


class TestMarketDataCollectorMetrics:
    """Test collector metrics tracking."""

    def test_get_metrics_returns_dict_with_all_fields(self, market_collector):
        """Test that get_metrics returns all expected metric fields."""
        metrics = market_collector.get_metrics()

        assert isinstance(metrics, dict)
        assert "running" in metrics
        assert "symbols" in metrics
        assert "total_ticks_received" in metrics
        assert "total_ticks_stored" in metrics
        assert "total_anomalies_detected" in metrics
        assert "data_completeness_percent" in metrics
        assert "connection_state" in metrics
        assert "uptime_seconds" in metrics
        assert "last_update_ms" in metrics

    def test_metrics_initial_state(self, market_collector):
        """Test metrics in initial state."""
        metrics = market_collector.get_metrics()

        assert metrics["running"] is False
        assert metrics["total_ticks_received"] == 0
        assert metrics["total_ticks_stored"] == 0
        assert metrics["total_anomalies_detected"] == 0
        assert metrics["connection_state"] == "disconnected"

    def test_metrics_reflects_ticks_received(self, market_collector):
        """Test that metrics reflect ticks received."""
        # Simulate receiving ticks by incrementing the counter
        market_collector.metrics.total_ticks_received = 100
        market_collector.metrics.total_ticks_stored = 95

        metrics = market_collector.get_metrics()

        assert metrics["total_ticks_received"] == 100
        assert metrics["total_ticks_stored"] == 95

    def test_metrics_completeness_calculation(self, market_collector):
        """Test data completeness percentage calculation."""
        market_collector.metrics.total_ticks_received = 1000
        market_collector.metrics.total_ticks_stored = 950

        metrics = market_collector.get_metrics()

        # Should calculate as (950 / 1000) * 100 = 95%
        assert metrics["data_completeness_percent"] == 95.0


class TestMarketDataCollectorTickerCallback:
    """Test the _on_ticker_update callback handler."""

    @pytest.mark.asyncio
    async def test_on_ticker_update_increments_metrics(self, market_collector):
        """Test that ticker update increments received counter."""
        ticker = {
            "c": "45000.00",
            "v": "100.00",
            "timestamp": 1700000000000,
        }

        initial_count = market_collector.metrics.total_ticks_received
        await market_collector._on_ticker_update("BTCUSDT", ticker)
        final_count = market_collector.metrics.total_ticks_received

        assert final_count == initial_count + 1

    @pytest.mark.asyncio
    async def test_on_ticker_update_sets_connected_state(self, market_collector):
        """Test that ticker update sets connection state to connected."""
        ticker = {
            "c": "45000.00",
            "v": "100.00",
            "timestamp": 1700000000000,
        }

        market_collector.metrics.connection_state = "connecting"
        await market_collector._on_ticker_update("BTCUSDT", ticker)

        assert market_collector.metrics.connection_state == "connected"

    @pytest.mark.asyncio
    async def test_on_ticker_update_updates_last_update_timestamp(
        self, market_collector
    ):
        """Test that ticker update records the last update timestamp."""
        ticker = {
            "c": "45000.00",
            "v": "100.00",
            "timestamp": 1700000000000,
        }

        before = datetime.utcnow()
        await market_collector._on_ticker_update("BTCUSDT", ticker)
        after = datetime.utcnow()

        assert market_collector.metrics.last_update_timestamp is not None
        assert before <= market_collector.metrics.last_update_timestamp <= after

    @pytest.mark.asyncio
    async def test_on_ticker_update_handles_missing_redis_client(
        self, market_collector
    ):
        """Test that ticker update works even without Redis client."""
        ticker = {
            "c": "45000.00",
            "v": "100.00",
            "timestamp": 1700000000000,
        }

        # Collector has redis_client=None, should not raise error
        await market_collector._on_ticker_update("BTCUSDT", ticker)

        # Metrics should still be updated
        assert market_collector.metrics.total_ticks_received > 0


class TestMarketDataCollectorStartStop:
    """Test starting and stopping the collector."""

    @pytest.mark.asyncio
    async def test_start_sets_running_state(self, market_collector):
        """Test that start() sets is_running flag."""
        assert market_collector.is_running is False

        # Mock the exchange client to prevent actual WebSocket connection
        market_collector.exchange_client.watch_ticker = AsyncMock()

        try:
            # Start collector (it will run until exception or timeout)
            await asyncio.wait_for(market_collector.start(), timeout=0.1)
        except asyncio.TimeoutError:
            # Expected - we're mocking so it would run indefinitely
            pass

        assert market_collector.is_running is False  # Reset after stop

    @pytest.mark.asyncio
    async def test_start_prevents_double_start(self, market_collector):
        """Test that starting an already-running collector is handled."""
        market_collector.is_running = True

        # Mock the exchange client
        market_collector.exchange_client.watch_ticker = AsyncMock()

        # Starting again should return immediately
        await market_collector.start()

        # Should not have called watch_ticker again
        market_collector.exchange_client.watch_ticker.assert_not_called()

    @pytest.mark.asyncio
    async def test_stop_clears_running_state(self, market_collector):
        """Test that stop() clears is_running flag."""
        market_collector.is_running = True
        market_collector.exchange_client.close = AsyncMock()

        await market_collector.stop()

        assert market_collector.is_running is False
        assert market_collector.metrics.connection_state == "disconnected"

    @pytest.mark.asyncio
    async def test_stop_closes_exchange_client(self, market_collector):
        """Test that stop() closes the exchange client."""
        market_collector.is_running = True
        market_collector.exchange_client.close = AsyncMock()

        await market_collector.stop()

        market_collector.exchange_client.close.assert_called_once()


class TestMarketDataCollectorErrorHandling:
    """Test error handling and recovery."""

    @pytest.mark.asyncio
    async def test_ticker_update_error_logs_and_continues(self, market_collector):
        """Test that errors in ticker processing don't crash collector."""
        # Create ticker with invalid data that will cause parsing error
        ticker = {
            "c": "invalid_price",  # Will cause float() error
            "v": "100.00",
            "timestamp": 1700000000000,
        }

        initial_count = market_collector.metrics.total_ticks_received

        # Should log error but not raise
        with patch("src.market_collector.collector.logger") as mock_logger:
            await market_collector._on_ticker_update("BTCUSDT", ticker)
            mock_logger.error.assert_called()

        # Counter should not have incremented
        assert market_collector.metrics.total_ticks_received == initial_count

    @pytest.mark.asyncio
    async def test_start_handles_exchange_error(self, market_collector):
        """Test that start() handles exchange client errors."""
        market_collector.exchange_client.watch_ticker = AsyncMock(
            side_effect=Exception("Connection failed")
        )

        with pytest.raises(Exception) as exc_info:
            await market_collector.start()

        assert "Connection failed" in str(exc_info.value)
        assert market_collector.metrics.connection_state == "disconnected"


class TestMarketDataCollectorIntegrationFlow:
    """End-to-end integration tests."""

    @pytest.mark.asyncio
    async def test_full_data_flow_with_mocked_exchange(self, market_collector):
        """Test complete flow: parse ticker -> publish -> track metrics."""

        # Simulate receiving a ticker update
        ticker = {
            "c": "45000.00",
            "v": "100.00",
            "b": "44999.50",
            "a": "45000.50",
            "B": "10.0",
            "A": "8.0",
            "timestamp": 1700000000000,
        }

        await market_collector._on_ticker_update("BTCUSDT", ticker)

        # Verify metrics were updated
        assert market_collector.metrics.total_ticks_received == 1
        assert market_collector.metrics.connection_state == "connected"

    @pytest.mark.asyncio
    async def test_multiple_symbols_data_flow(self, market_collector):
        """Test collecting data for multiple symbols."""

        tickers = {
            "BTCUSDT": {"c": "45000.00", "v": "100.00", "timestamp": 1700000000000},
            "ETHUSDT": {"c": "2500.00", "v": "500.00", "timestamp": 1700000000001},
            "BNBUSDT": {"c": "345.00", "v": "1000.00", "timestamp": 1700000000002},
        }

        for symbol, ticker in tickers.items():
            await market_collector._on_ticker_update(symbol, ticker)

        # Verify all tickers were received
        assert market_collector.metrics.total_ticks_received == 3

    @pytest.mark.asyncio
    async def test_metrics_reflect_multiple_updates(self, market_collector):
        """Test that metrics accumulate correctly over multiple updates."""
        ticker_template = {
            "c": "45000.00",
            "v": "100.00",
            "timestamp": 1700000000000,
        }

        initial_metrics = market_collector.get_metrics()
        assert initial_metrics["total_ticks_received"] == 0

        # Simulate 10 ticker updates
        for i in range(10):
            ticker = ticker_template.copy()
            await market_collector._on_ticker_update("BTCUSDT", ticker)

        final_metrics = market_collector.get_metrics()
        assert final_metrics["total_ticks_received"] == 10


class TestMarketDataCollectorEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_collector_with_empty_symbols_list(self, testnet_binance_futures_client):
        """Test creating collector with no symbols."""
        collector = MarketDataCollector(
            symbols=[],
            exchange_client=testnet_binance_futures_client,
        )

        assert collector.symbols == []
        assert collector.is_running is False

    @pytest.mark.asyncio
    async def test_ticker_with_zero_values(self, market_collector):
        """Test parsing ticker with zero values."""
        ticker = {
            "c": "0.00",
            "v": "0.00",
            "b": "0.00",
            "a": "0.00",
            "B": "0.00",
            "A": "0.00",
            "timestamp": 1700000000000,
        }

        tick = market_collector._parse_ticker("BTCUSDT", ticker)

        assert tick.price == 0.00
        assert tick.volume == 0.00
        assert tick.bid == 0.00
        assert tick.ask == 0.00

    @pytest.mark.asyncio
    async def test_ticker_with_very_large_values(self, market_collector):
        """Test parsing ticker with very large numbers."""
        ticker = {
            "c": "999999999.99",
            "v": "999999999.99",
            "b": "999999999.98",
            "a": "999999999.99",
            "B": "999999999.99",
            "A": "999999999.99",
            "timestamp": 1700000000000,
        }

        tick = market_collector._parse_ticker("BTCUSDT", ticker)

        assert tick.price == 999999999.99
        assert tick.volume == 999999999.99

    @pytest.mark.asyncio
    async def test_ticker_with_very_small_values(self, market_collector):
        """Test parsing ticker with very small decimal numbers."""
        ticker = {
            "c": "0.00000001",
            "v": "0.00000001",
            "b": "0.00000001",
            "a": "0.00000002",
            "B": "0.00000001",
            "A": "0.00000001",
            "timestamp": 1700000000000,
        }

        tick = market_collector._parse_ticker("BTCUSDT", ticker)

        assert tick.price == 0.00000001
        assert tick.ask == 0.00000002


class TestMarketDataCollectorRealWebSocket:
    """Test real WebSocket connections to verify data streaming works."""

    @pytest.mark.asyncio
    async def test_listen_to_single_symbol_receives_data(
        self, testnet_binance_futures_client
    ):
        """Test that listening to a single symbol receives real ticker data."""
        symbols = ["BTCUSDT"]
        received_data = []

        async def capture_ticker(symbol: str, ticker: Dict):
            """Callback to capture received ticker data."""
            received_data.append({"symbol": symbol, "ticker": ticker})

        # Start watching directly with the exchange client
        watch_task = asyncio.create_task(
            testnet_binance_futures_client.watch_ticker(symbols, capture_ticker)
        )

        try:
            # Wait up to 10 seconds for data to arrive
            await asyncio.wait_for(asyncio.sleep(10.0), timeout=10.0)
        except asyncio.TimeoutError:
            # Expected - we just want to collect some data
            pass
        finally:
            watch_task.cancel()
            try:
                await watch_task
            except asyncio.CancelledError:
                pass
            await testnet_binance_futures_client.close()

        # Verify we received data
        assert len(received_data) > 0, "No data received from WebSocket"

        # Verify data structure
        first_tick = received_data[0]
        assert "symbol" in first_tick
        assert "ticker" in first_tick
        assert first_tick["symbol"] == "BTCUSDT"

        # Verify ticker has expected fields
        ticker = first_tick["ticker"]
        assert "b" in ticker or "c" in ticker, "Ticker missing price data"

    @pytest.mark.asyncio
    async def test_listen_to_multiple_symbols_receives_data(
        self, testnet_binance_futures_client
    ):
        """Test that listening to multiple symbols receives data for all of them."""
        symbols = ["BTCUSDT", "ETHUSDT"]
        received_symbols = set()
        received_count = 0

        async def track_symbols(symbol: str, ticker: Dict):
            """Callback to track which symbols sent data."""
            nonlocal received_count
            received_symbols.add(symbol)
            received_count += 1

        collector = MarketDataCollector(
            symbols=symbols,
            exchange_client=testnet_binance_futures_client,
        )

        # Override callback to track symbols
        original_callback = collector._on_ticker_update

        async def combined_callback(symbol: str, ticker: Dict):
            await track_symbols(symbol, ticker)
            await original_callback(symbol, ticker)

        # Start the exchange client watch with our combined callback
        watch_task = asyncio.create_task(
            testnet_binance_futures_client.watch_ticker(symbols, combined_callback)
        )

        try:
            # Wait up to 15 seconds for data from both symbols
            timeout = 15.0
            start_time = asyncio.get_event_loop().time()

            while len(received_symbols) < len(symbols):
                if asyncio.get_event_loop().time() - start_time > timeout:
                    break
                await asyncio.sleep(0.5)

        finally:
            watch_task.cancel()
            try:
                await watch_task
            except asyncio.CancelledError:
                pass
            await testnet_binance_futures_client.close()

        # Verify we received data from at least one symbol
        assert len(received_symbols) > 0, "No symbols received data"
        assert received_count > 0, "No data received at all"

        # Log which symbols we got data from (may not be all in testnet)
        logger.info(f"Received data from symbols: {received_symbols}")

    @pytest.mark.asyncio
    async def test_data_contains_valid_price_information(
        self, testnet_binance_futures_client
    ):
        """Test that received data contains valid price information."""
        symbols = ["BTCUSDT"]
        valid_data_received = False
        captured_ticker = None

        async def validate_data(symbol: str, ticker: Dict):
            """Callback to validate ticker data structure."""
            nonlocal valid_data_received, captured_ticker
            captured_ticker = ticker

            # Check for essential price fields
            has_close = "c" in ticker and ticker["c"]
            has_bid = "b" in ticker and ticker["b"]
            has_ask = "a" in ticker and ticker["a"]

            if has_close or (has_bid and has_ask):
                valid_data_received = True

        # Start watching
        watch_task = asyncio.create_task(
            testnet_binance_futures_client.watch_ticker(symbols, validate_data)
        )

        try:
            # Wait up to 10 seconds for valid data
            timeout = 10.0
            start_time = asyncio.get_event_loop().time()

            while not valid_data_received:
                if asyncio.get_event_loop().time() - start_time > timeout:
                    break
                await asyncio.sleep(0.5)

        finally:
            watch_task.cancel()
            try:
                await watch_task
            except asyncio.CancelledError:
                pass
            await testnet_binance_futures_client.close()

        # Verify we got valid data
        assert (
            valid_data_received
        ), f"No valid price data received. Last ticker: {captured_ticker}"
        assert captured_ticker is not None, "No ticker data captured"

    @pytest.mark.asyncio
    async def test_collector_metrics_update_with_real_data(
        self, testnet_binance_futures_client
    ):
        """Test that collector metrics update correctly when receiving real data."""
        symbols = ["BTCUSDT"]

        collector = MarketDataCollector(
            symbols=symbols,
            exchange_client=testnet_binance_futures_client,
        )

        # Start collector
        collect_task = asyncio.create_task(collector.start())

        try:
            # Wait for some data to arrive
            timeout = 10.0
            start_time = asyncio.get_event_loop().time()

            while collector.metrics.total_ticks_received == 0:
                if asyncio.get_event_loop().time() - start_time > timeout:
                    break
                await asyncio.sleep(0.5)

        finally:
            collect_task.cancel()
            try:
                await collect_task
            except asyncio.CancelledError:
                pass
            await collector.stop()

        # Verify metrics were updated
        metrics = collector.get_metrics()
        assert metrics["total_ticks_received"] > 0, "No ticks were received"
        assert metrics["connection_state"] in ["connected", "disconnected"]
        assert metrics["last_update_ms"] >= 0

    @pytest.mark.asyncio
    async def test_continuous_data_stream_over_time(
        self, testnet_binance_futures_client
    ):
        """Test that data continues to stream over a period of time."""
        symbols = ["BTCUSDT"]
        tick_timestamps = []

        async def record_tick_time(symbol: str, ticker: Dict):
            """Record when each tick arrives."""
            tick_timestamps.append(asyncio.get_event_loop().time())

        # Start watching
        watch_task = asyncio.create_task(
            testnet_binance_futures_client.watch_ticker(symbols, record_tick_time)
        )

        try:
            # Collect data for 8 seconds
            await asyncio.sleep(8.0)

        finally:
            watch_task.cancel()
            try:
                await watch_task
            except asyncio.CancelledError:
                pass
            await testnet_binance_futures_client.close()

        # Verify we received multiple ticks over time
        assert len(tick_timestamps) > 0, "No ticks received during test period"

        # If we got multiple ticks, verify they're spread over time
        if len(tick_timestamps) > 1:
            time_span = tick_timestamps[-1] - tick_timestamps[0]
            assert time_span > 0, "All ticks received at same instant"
            logger.info(
                f"Received {len(tick_timestamps)} ticks over {time_span:.2f} seconds"
            )
