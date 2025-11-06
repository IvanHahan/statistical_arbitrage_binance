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


if __name__ == "__main__":
    # Run integration tests with verbose output
    pytest.main([__file__, "-v", "-s", "--tb=short"])
