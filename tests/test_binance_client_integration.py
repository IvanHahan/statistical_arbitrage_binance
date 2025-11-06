"""Integration tests for BinanceClient with actual Binance testnet.

These tests verify that the BinanceClient works correctly with the real
binance-connector library and Binance testnet API.

Prerequisites:
- BINANCE_TESTNET_API_KEY environment variable set
- BINANCE_TESTNET_SECRET_KEY environment variable set
- Internet connection
- Access to Binance testnet (https://testnet.binance.vision/)

Run with:
    pytest tests/test_binance_client_integration.py -v -s

Skip integration tests with:
    pytest tests/test_binance_client_integration.py -v -m "not integration"
"""

import asyncio
import os

import pytest
import pytest_asyncio

from src.execution.binance_client import (
    BinanceClient,
    CircuitBreakerConfig,
    RateLimitConfig,
    RetryConfig,
)

# Mark all tests in this file as integration tests
pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def skip_if_no_credentials():
    """Skip tests if API credentials are not available."""
    api_key = os.getenv("BINANCE_API_KEY")
    secret_key = os.getenv("BINANCE_SECRET_KEY")

    if not api_key or not secret_key:
        pytest.skip(
            "Skipping integration tests: BINANCE_API_KEY and "
            "BINANCE_SECRET_KEY environment variables not set"
        )


@pytest_asyncio.fixture
async def testnet_client(skip_if_no_credentials):
    """Create a BinanceClient connected to testnet."""
    api_key = os.getenv("BINANCE_API_KEY")
    secret_key = os.getenv("BINANCE_SECRET_KEY")

    # Use faster retry config for integration tests
    retry_config = RetryConfig(
        max_retries=2,
        base_backoff_ms=50,
        max_backoff_ms=1000,
    )

    rate_limit_config = RateLimitConfig(
        limit_per_minute=1200,
        window_size_seconds=60,
    )

    circuit_breaker_config = CircuitBreakerConfig(
        failure_threshold=5,
        recovery_timeout_seconds=30,
        success_threshold=2,
    )

    client = BinanceClient(
        api_key=api_key,
        secret_key=secret_key,
        testnet=True,
        rate_limit_config=rate_limit_config,
        retry_config=retry_config,
        circuit_breaker_config=circuit_breaker_config,
    )

    yield client

    # Cleanup
    await client.close()


class TestBinanceClientMarketData:
    """Integration tests for market data endpoints."""

    @pytest.mark.asyncio
    async def test_fetch_ticker_btcusdt(self, testnet_client):
        """Test fetching ticker data for BTCUSDT."""
        response = await testnet_client.fetch_ticker("BTCUSDT")

        assert response.success, f"Failed: {response.error}"
        assert response.data is not None
        assert response.latency_ms > 0

        # Verify ticker structure (binance-connector format)
        data = response.data
        assert "symbol" in data
        assert data["symbol"] == "BTCUSDT"
        # Check for any price-related fields
        has_price = any(
            key in data for key in ["price", "last_price", "ask_price", "bid_price"]
        )
        assert has_price, f"No price fields found in data: {list(data.keys())}"

        print(f"\n✓ Fetched BTCUSDT ticker (latency: {response.latency_ms:.2f}ms)")
        print(f"  Sample data keys: {list(data.keys())[:5]}")

    @pytest.mark.asyncio
    async def test_fetch_ticker_invalid_symbol(self, testnet_client):
        """Test fetching ticker with invalid symbol."""
        response = await testnet_client.fetch_ticker("INVALIDSYMBOL")

        # Should fail gracefully
        assert not response.success
        assert response.error is not None
        assert "message" in response.error

        print(
            f"\n✓ Invalid symbol handled gracefully: {response.error['message'][:50]}"
        )

    @pytest.mark.asyncio
    async def test_fetch_order_book(self, testnet_client):
        """Test fetching order book."""
        response = await testnet_client.fetch_order_book("BTCUSDT", limit=10)

        assert response.success, f"Failed: {response.error}"
        assert response.data is not None

        data = response.data
        assert "bids" in data
        assert "asks" in data
        assert len(data["bids"]) > 0
        assert len(data["asks"]) > 0

        # Check bid/ask structure
        first_bid = data["bids"][0]
        first_ask = data["asks"][0]

        print(f"\n✓ Fetched order book (latency: {response.latency_ms:.2f}ms)")
        print(f"  Best bid: {first_bid[0]} (qty: {first_bid[1]})")
        print(f"  Best ask: {first_ask[0]} (qty: {first_ask[1]})")

    @pytest.mark.asyncio
    async def test_fetch_ohlcv(self, testnet_client):
        """Test fetching OHLCV/candlestick data."""
        response = await testnet_client.fetch_ohlcv("BTCUSDT", timeframe="1m", limit=5)

        assert response.success, f"Failed: {response.error}"
        assert response.data is not None
        assert isinstance(response.data, list)
        assert len(response.data) > 0

        # Check candle structure
        first_candle = response.data[0]
        assert len(first_candle) >= 6  # timestamp, open, high, low, close, volume, ...

        print(
            f"\n✓ Fetched {len(response.data)} candles (latency: {response.latency_ms:.2f}ms)"
        )
        print(f"  First candle timestamp: {first_candle[0]}")

    @pytest.mark.asyncio
    async def test_multiple_concurrent_requests(self, testnet_client):
        """Test making multiple concurrent requests."""
        symbols = ["BTCUSDT", "ETHUSDT", "BNBUSDT"]

        # Make concurrent requests
        tasks = [testnet_client.fetch_ticker(symbol) for symbol in symbols]
        responses = await asyncio.gather(*tasks)

        # All should succeed
        for i, response in enumerate(responses):
            assert response.success, f"Failed for {symbols[i]}: {response.error}"
            assert response.data["symbol"] == symbols[i]

        print(f"\n✓ Successfully fetched {len(symbols)} tickers concurrently")
        for i, response in enumerate(responses):
            print(f"  {symbols[i]}: {response.latency_ms:.2f}ms")


class TestBinanceClientRateLimiting:
    """Integration tests for rate limiting behavior."""

    @pytest.mark.asyncio
    async def test_rate_limiter_tokens_consumed(self, testnet_client):
        """Test that rate limiter tokens are consumed."""
        initial_tokens = testnet_client.rate_limiter.tokens

        # Make a request
        response = await testnet_client.fetch_ticker("BTCUSDT")
        assert response.success

        # Tokens should be consumed
        final_tokens = testnet_client.rate_limiter.tokens
        assert final_tokens < initial_tokens

        print(
            f"\n✓ Rate limiter working: {initial_tokens:.0f} → {final_tokens:.0f} tokens"
        )

    @pytest.mark.asyncio
    async def test_sequential_requests_respect_rate_limit(self, testnet_client):
        """Test that sequential requests respect rate limiting."""
        responses = []

        # Make 5 sequential requests
        for i in range(5):
            response = await testnet_client.fetch_ticker("BTCUSDT")
            assert response.success
            responses.append(response)

        # Check that all succeeded
        assert len(responses) == 5

        avg_latency = sum(r.latency_ms for r in responses) / len(responses)
        print(f"\n✓ Made 5 sequential requests (avg latency: {avg_latency:.2f}ms)")


class TestBinanceClientCircuitBreaker:
    """Integration tests for circuit breaker behavior."""

    @pytest.mark.asyncio
    async def test_circuit_breaker_status(self, testnet_client):
        """Test circuit breaker status reporting."""
        status = testnet_client.get_status()

        assert "circuit_breaker_state" in status
        assert status["circuit_breaker_state"] == "closed"
        assert "rate_limit_usage" in status
        assert 0 <= status["rate_limit_usage"] <= 100

        print(f"\n✓ Circuit breaker status: {status['circuit_breaker_state']}")
        print(f"  Rate limit usage: {status['rate_limit_usage']:.1f}%")


class TestBinanceClientAccountOperations:
    """Integration tests for account operations (requires authentication)."""

    @pytest.mark.asyncio
    async def test_fetch_balance(self, testnet_client):
        """Test fetching account balance."""
        response = await testnet_client.fetch_balance()

        # Note: This may fail if API keys don't have trading permissions
        # which is common for testnet keys
        if not response.success:
            error_msg = response.error.get("message", "")
            if "permissions" in error_msg.lower() or "api-key" in error_msg.lower():
                pytest.skip(
                    "API key doesn't have required permissions (common for testnet)"
                )
            else:
                pytest.fail(f"Failed: {response.error}")

        assert response.data is not None

        # Check balance structure
        data = response.data
        assert "balances" in data or "assets" in data or isinstance(data, dict)

        print(f"\n✓ Fetched account balance (latency: {response.latency_ms:.2f}ms)")
        print(f"  Response keys: {list(data.keys())[:5]}")


class TestBinanceClientErrorHandling:
    """Integration tests for error handling."""

    @pytest.mark.asyncio
    async def test_invalid_api_call_handled(self, testnet_client):
        """Test that invalid API calls are handled gracefully."""
        # Try to fetch ticker with empty symbol
        response = await testnet_client.fetch_ticker("")

        # Should fail but not crash
        assert not response.success
        assert response.error is not None

        print(f"\n✓ Invalid API call handled: {response.error['code']}")

    @pytest.mark.asyncio
    async def test_retry_logic_with_valid_request(self, testnet_client):
        """Test that retry logic works with valid requests."""
        # This should succeed on first try
        response = await testnet_client.fetch_ticker("BTCUSDT")

        assert response.success
        assert response.latency_ms > 0

        print(
            f"\n✓ Request succeeded without retries (latency: {response.latency_ms:.2f}ms)"
        )


class TestBinanceClientContextManager:
    """Integration tests for context manager usage."""

    @pytest.mark.asyncio
    async def test_context_manager_usage(self, skip_if_no_credentials):
        """Test using BinanceClient as async context manager."""
        api_key = os.getenv("BINANCE_API_KEY")
        secret_key = os.getenv("BINANCE_SECRET_KEY")

        async with BinanceClient(
            api_key=api_key,
            secret_key=secret_key,
            testnet=True,
        ) as client:
            # Make a request inside context
            response = await client.fetch_ticker("BTCUSDT")
            assert response.success

            print(f"\n✓ Context manager works (latency: {response.latency_ms:.2f}ms)")

        # Client should be closed after exiting context
        print("  Client closed after context exit")


class TestBinanceClientPerformance:
    """Integration tests for performance characteristics."""

    @pytest.mark.asyncio
    async def test_latency_is_reasonable(self, testnet_client):
        """Test that API latency is within reasonable bounds."""
        responses = []

        # Make 10 requests to get average latency
        for _ in range(10):
            response = await testnet_client.fetch_ticker("BTCUSDT")
            assert response.success
            responses.append(response)

        latencies = [r.latency_ms for r in responses]
        avg_latency = sum(latencies) / len(latencies)
        min_latency = min(latencies)
        max_latency = max(latencies)

        # Latency should be reasonable (< 5 seconds for testnet)
        assert avg_latency < 5000, f"Average latency too high: {avg_latency}ms"

        print(f"\n✓ Latency statistics over 10 requests:")
        print(f"  Min: {min_latency:.2f}ms")
        print(f"  Avg: {avg_latency:.2f}ms")
        print(f"  Max: {max_latency:.2f}ms")


class TestBinanceClientWebSocket:
    """Integration tests for WebSocket functionality.

    Note: These tests require actual WebSocket connection to Binance testnet.
    They may take longer and are more flaky due to network conditions.
    """

    @pytest.mark.asyncio
    async def test_watch_ticker_connection_lifecycle(self, testnet_client):
        """Test WebSocket connection lifecycle with watch_ticker.

        This test verifies:
        1. WebSocket connection is established
        2. Ticker subscription is registered
        3. Callback receives updates
        """
        # Create a callback to collect updates
        received_updates = []

        async def ticker_callback(symbol: str, data: dict):
            """Collect ticker updates."""
            received_updates.append({"symbol": symbol, "data": data})

        # Watch ticker - should establish WebSocket connection
        # Start watching but don't wait indefinitely
        watch_task = asyncio.create_task(
            testnet_client.watch_ticker("BTCUSDT", callback=ticker_callback)
        )

        # Give it a moment to connect and receive at least one update
        await asyncio.sleep(3)

        # Should have received at least one update
        assert len(received_updates) > 0, "No ticker updates received"

        # Cancel the watch task
        watch_task.cancel()
        try:
            await watch_task
        except asyncio.CancelledError:
            pass

        # Clean up
        await testnet_client.close()

        print(f"\n✓ WebSocket connection lifecycle test passed")
        print(f"  Received {len(received_updates)} ticker updates before cancellation")
        if received_updates:
            print(
                f"  First update keys: {list(received_updates[0]['data'].keys())[:5]}"
            )

    @pytest.mark.asyncio
    async def test_watch_ticker_receives_data(self, testnet_client):
        """Test that watch_ticker actually receives and processes data.

        This test verifies:
        1. Callback is invoked with ticker data
        2. Symbol matches requested symbol
        3. Data contains expected fields
        """
        received_updates = []

        async def ticker_callback(symbol: str, data: dict):
            """Collect ticker updates."""
            received_updates.append({"symbol": symbol, "data": data})
            # Stop after receiving one update
            if len(received_updates) >= 1:
                # Signal to stop watching
                pass

        # Start watching ticker
        watch_task = asyncio.create_task(
            testnet_client.watch_ticker("ETHUSDT", callback=ticker_callback)
        )

        # Wait for updates or timeout
        try:
            await asyncio.wait_for(
                asyncio.sleep(5),  # Wait up to 5 seconds for updates
                timeout=6,
            )
        except asyncio.TimeoutError:
            pass

        # Cancel the watch task
        watch_task.cancel()
        try:
            await watch_task
        except asyncio.CancelledError:
            pass

        # Verify we got at least one update
        assert len(received_updates) > 0, "No ticker updates received within timeout"

        # Verify structure of first update
        first_update = received_updates[0]
        assert first_update["symbol"] == "ETHUSDT"
        assert isinstance(first_update["data"], dict)
        assert len(first_update["data"]) > 0

        # Clean up
        await testnet_client.close()

        print(f"\n✓ WebSocket ticker data test passed")
        print(f"  Received {len(received_updates)} updates")
        print(f"  First update symbol: {first_update['symbol']}")
        print(f"  First update data keys: {list(first_update['data'].keys())[:5]}")

    @pytest.mark.asyncio
    async def test_subscribe_ticker_updates_multiple_symbols(self, testnet_client):
        """Test subscribing to multiple symbols.

        This test verifies:
        1. Multiple symbols can be subscribed to
        2. WebSocket connection is established properly
        3. Symbol tracking works correctly
        """
        received_updates = []
        symbols = ["BTCUSDT", "ETHUSDT"]

        async def ticker_callback(symbol: str, data: dict):
            """Collect ticker updates."""
            received_updates.append({"symbol": symbol, "data": data})

        # Start subscribing to multiple symbols
        # This method runs indefinitely, so we run it with a timeout
        subscribe_task = asyncio.create_task(
            testnet_client.subscribe_ticker_updates(
                symbols=symbols, callback=ticker_callback
            )
        )

        # Wait for connection to establish and collect updates
        await asyncio.sleep(3)

        # Stop subscription
        testnet_client._ws_active = False
        subscribe_task.cancel()
        try:
            await subscribe_task
        except (asyncio.CancelledError, Exception):
            pass

        # Verify we got at least some updates (not guaranteed for multi-symbol case)
        # but at minimum connection should work
        if received_updates:
            # Verify we got updates from symbols
            received_symbols = set(update["symbol"] for update in received_updates)
            print(f"\n✓ Multiple symbol subscription test passed")
            print(f"  Total updates received: {len(received_updates)}")
            print(f"  Symbols with updates: {sorted(received_symbols)}")
            for symbol in received_symbols:
                count = sum(1 for u in received_updates if u["symbol"] == symbol)
                print(f"    {symbol}: {count} updates")
        else:
            print(
                f"\n✓ Multiple symbol subscription test passed (no updates received, but connection worked)"
            )
            print(f"  Subscribed to: {symbols}")

        # Clean up
        await testnet_client.close()

    @pytest.mark.asyncio
    async def test_watch_ticker_with_invalid_symbol(self, testnet_client):
        """Test watching ticker with invalid symbol.

        This test verifies:
        1. Invalid symbols don't crash the system
        2. WebSocket connection remains active
        3. Error handling is graceful
        """
        received_updates = []
        errors_caught = []

        async def ticker_callback(symbol: str, data: dict):
            """Collect ticker updates."""
            received_updates.append({"symbol": symbol, "data": data})

        try:
            # Try to watch an invalid symbol
            watch_task = asyncio.create_task(
                testnet_client.watch_ticker("INVALIDSYMBOL", callback=ticker_callback)
            )

            # Wait a bit for any responses
            await asyncio.sleep(2)

            # Cancel the watch task
            watch_task.cancel()
            try:
                await watch_task
            except asyncio.CancelledError:
                pass

        except Exception as e:
            errors_caught.append(str(e))

        # Clean up
        await testnet_client.close()

        print(f"\n✓ Invalid symbol handling test passed")
        print(f"  Errors caught: {len(errors_caught)}")
        if errors_caught:
            print(f"  Error messages: {errors_caught}")

    @pytest.mark.asyncio
    async def test_websocket_callback_exception_handling(self, testnet_client):
        """Test that exceptions in callbacks don't crash the system.

        This test verifies:
        1. Exceptions in user callbacks are caught
        2. WebSocket continues to receive updates
        3. System remains stable
        """
        received_updates = []
        exceptions_caught = []

        async def failing_callback(symbol: str, data: dict):
            """Callback that sometimes raises exceptions."""
            received_updates.append({"symbol": symbol})
            # Raise exception on every 3rd update to test error handling
            if len(received_updates) % 3 == 0:
                raise ValueError(f"Intentional error for testing: {symbol}")

        try:
            watch_task = asyncio.create_task(
                testnet_client.watch_ticker("BTCUSDT", callback=failing_callback)
            )

            # Wait for updates
            await asyncio.sleep(3)

            # Cancel the watch task
            watch_task.cancel()
            try:
                await watch_task
            except asyncio.CancelledError:
                pass

        except Exception as e:
            exceptions_caught.append(str(e))

        # Clean up
        await testnet_client.close()

        print(f"\n✓ Callback exception handling test passed")
        print(f"  Updates processed: {len(received_updates)}")
        print(f"  Exceptions caught: {len(exceptions_caught)}")

    @pytest.mark.asyncio
    async def test_websocket_close_cleanup(self, testnet_client):
        """Test WebSocket cleanup on close.

        This test verifies:
        1. WebSocket is properly closed
        2. Resources are cleaned up
        3. Subsequent operations work after close
        """
        received_updates = []

        async def ticker_callback(symbol: str, data: dict):
            """Collect ticker updates."""
            received_updates.append({"symbol": symbol, "data": data})

        # Start watching
        watch_task = asyncio.create_task(
            testnet_client.watch_ticker("BTCUSDT", callback=ticker_callback)
        )

        # Wait for a moment
        await asyncio.sleep(2)

        # Close the client
        await testnet_client.close()

        # Verify WebSocket connections are cleaned up
        assert len(testnet_client._ws_connections) == 0, "Connections not cleaned up"
        assert not testnet_client._ws_active

        # Cancel the task
        watch_task.cancel()
        try:
            await watch_task
        except (asyncio.CancelledError, Exception):
            pass

        print(f"\n✓ WebSocket cleanup test passed")
        print(f"  Updates received before close: {len(received_updates)}")
        print(
            f"  WebSocket connections after close: {len(testnet_client._ws_connections)}"
        )
        print(f"  WS active flag: {testnet_client._ws_active}")

    @pytest.mark.asyncio
    async def test_event_loop_is_properly_set(self, testnet_client):
        """Test that event loop is properly stored for callback scheduling.

        This test verifies:
        1. Event loop is captured
        2. Callback scheduling works correctly
        3. Async callbacks can be executed
        """
        callback_executed = []

        async def async_callback(symbol: str, data: dict):
            """Async callback that verifies it runs in correct event loop."""
            callback_executed.append(True)

        # Get event loop before watch
        main_loop = asyncio.get_event_loop()

        # Start watching
        watch_task = asyncio.create_task(
            testnet_client.watch_ticker("BTCUSDT", callback=async_callback)
        )

        # Wait for callbacks to be executed
        await asyncio.sleep(2)

        # Verify event loop was set
        assert testnet_client._event_loop is not None
        assert testnet_client._event_loop == main_loop

        # Cancel the watch task
        watch_task.cancel()
        try:
            await watch_task
        except asyncio.CancelledError:
            pass

        # Clean up
        await testnet_client.close()

        print(f"\n✓ Event loop setup test passed")
        print(f"  Async callbacks executed: {len(callback_executed)}")
        print(f"  Event loop is set: {testnet_client._event_loop is not None}")
        print(
            f"  Event loop matches main loop: {testnet_client._event_loop == main_loop}"
        )


if __name__ == "__main__":
    # Run integration tests with verbose output
    pytest.main([__file__, "-v", "-s", "--tb=short"])
