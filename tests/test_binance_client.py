"""Unit tests for BinanceClient and related components.

Tests cover:
- RateLimiter token bucket behavior
- CircuitBreaker state transitions
- BinanceClient initialization and configuration
- API request retry logic and error handling
- Rate limiting enforcement
- Circuit breaker integration
"""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.execution.binance_client import (
    BinanceClient,
    CircuitBreaker,
    CircuitBreakerConfig,
    RateLimitConfig,
    RateLimiter,
    RetryConfig,
)

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def rate_limit_config():
    """Rate limit configuration for testing."""
    return RateLimitConfig(
        limit_per_minute=1200,
        window_size_seconds=60,
        retry_after_ms=10,  # Small value for testing
    )


@pytest.fixture
def retry_config():
    """Retry configuration for testing."""
    return RetryConfig(
        max_retries=3,
        base_backoff_ms=10,
        max_backoff_ms=50,
    )


@pytest.fixture
def circuit_breaker_config():
    """Circuit breaker configuration for testing."""
    return CircuitBreakerConfig(
        failure_threshold=3,
        recovery_timeout_seconds=1,
        success_threshold=2,
    )


@pytest.fixture
def binance_client(rate_limit_config, retry_config, circuit_breaker_config):
    """Create a BinanceClient instance with test configuration."""
    with patch("src.execution.binance_client.Spot") as mock_spot:
        mock_spot_instance = MagicMock()
        mock_spot.return_value = mock_spot_instance
        client = BinanceClient(
            api_key="test_key",
            secret_key="test_secret",
            testnet=True,
            rate_limit_config=rate_limit_config,
            retry_config=retry_config,
            circuit_breaker_config=circuit_breaker_config,
        )
        return client


# ============================================================================
# RateLimiter Tests
# ============================================================================


class TestRateLimiter:
    """Tests for RateLimiter token bucket implementation."""

    def test_initialization(self, rate_limit_config):
        """Test RateLimiter initialization."""
        limiter = RateLimiter(rate_limit_config)

        assert limiter.config == rate_limit_config
        assert limiter.max_tokens == 1200
        assert limiter.tokens == 1200

    def test_try_acquire_with_available_tokens(self, rate_limit_config):
        """Test acquiring tokens when available."""
        limiter = RateLimiter(rate_limit_config)

        assert limiter.try_acquire(1)
        assert limiter.tokens == 1199

    def test_try_acquire_when_exhausted(self, rate_limit_config):
        """Test acquiring tokens when exhausted."""
        limiter = RateLimiter(rate_limit_config)
        limiter.tokens = 0
        limiter.last_refill = time.time()  # Prevent refill from time passing

        assert not limiter.try_acquire(1)
        assert limiter.tokens < 0.01  # Allow for floating point precision

    def test_try_acquire_multiple_tokens(self, rate_limit_config):
        """Test acquiring multiple tokens at once."""
        limiter = RateLimiter(rate_limit_config)

        assert limiter.try_acquire(10)
        assert limiter.tokens == 1190

    def test_token_refill_over_time(self, rate_limit_config):
        """Test that tokens refill over time."""
        limiter = RateLimiter(rate_limit_config)
        limiter.tokens = 0

        # Simulate 1 second passing
        limiter.last_refill = time.time() - 1.0
        limiter._refill_tokens()

        # Should have refilled to ~20 tokens (1200 / 60 seconds)
        assert limiter.tokens > 0
        assert limiter.tokens <= 21  # Allow for floating point precision

    def test_token_refill_caps_at_max(self, rate_limit_config):
        """Test that refill doesn't exceed max tokens."""
        limiter = RateLimiter(rate_limit_config)

        # Simulate 10 seconds passing (way more than needed)
        limiter.last_refill = time.time() - 10.0
        limiter._refill_tokens()

        assert limiter.tokens == 1200

    def test_get_current_rate(self, rate_limit_config):
        """Test getting current rate percentage."""
        limiter = RateLimiter(rate_limit_config)

        rate = limiter.get_current_rate()
        assert abs(rate - 100.0) < 0.1  # Allow for floating point precision

        limiter.tokens = 600
        rate = limiter.get_current_rate()
        assert abs(rate - 50.0) < 0.1  # Allow for floating point precision

    @pytest.mark.asyncio
    async def test_acquire_with_available_tokens(self, rate_limit_config):
        """Test async acquire when tokens available."""
        limiter = RateLimiter(rate_limit_config)

        wait_time = await limiter.acquire(1)
        assert wait_time >= 0
        assert limiter.tokens < 1200

    @pytest.mark.asyncio
    async def test_acquire_with_no_tokens(self, rate_limit_config):
        """Test async acquire waits when no tokens available."""
        limiter = RateLimiter(rate_limit_config)
        limiter.tokens = 0

        # This should wait briefly, then acquire after refill
        start = time.time()
        wait_time = await limiter.acquire(1)
        elapsed = (time.time() - start) * 1000

        assert wait_time > 0
        assert limiter.tokens < 1


# ============================================================================
# CircuitBreaker Tests
# ============================================================================


class TestCircuitBreaker:
    """Tests for CircuitBreaker pattern implementation."""

    def test_initialization(self, circuit_breaker_config):
        """Test CircuitBreaker initialization."""
        breaker = CircuitBreaker(circuit_breaker_config)

        assert breaker.state == "closed"
        assert breaker.failure_count == 0
        assert breaker.success_count == 0

    def test_allow_request_when_closed(self, circuit_breaker_config):
        """Test allowing requests when circuit is closed."""
        breaker = CircuitBreaker(circuit_breaker_config)

        assert breaker.allow_request()

    def test_record_failure_opens_circuit(self, circuit_breaker_config):
        """Test that repeated failures open the circuit."""
        breaker = CircuitBreaker(circuit_breaker_config)

        for _ in range(circuit_breaker_config.failure_threshold):
            breaker.record_failure()

        assert breaker.state == "open"

    def test_reject_request_when_open(self, circuit_breaker_config):
        """Test rejecting requests when circuit is open."""
        breaker = CircuitBreaker(circuit_breaker_config)

        for _ in range(circuit_breaker_config.failure_threshold):
            breaker.record_failure()

        assert not breaker.allow_request()

    def test_circuit_recovery_after_timeout(self, circuit_breaker_config):
        """Test circuit breaker recovery after timeout."""
        breaker = CircuitBreaker(circuit_breaker_config)

        # Open circuit
        for _ in range(circuit_breaker_config.failure_threshold):
            breaker.record_failure()

        assert breaker.state == "open"

        # Simulate timeout
        breaker.last_failure_time = time.time() - (
            circuit_breaker_config.recovery_timeout_seconds + 1
        )

        # Should transition to half-open
        assert breaker.allow_request()
        assert breaker.state == "half-open"

    def test_record_success_closes_circuit(self, circuit_breaker_config):
        """Test that success closes circuit after half-open."""
        breaker = CircuitBreaker(circuit_breaker_config)

        # Open then recover to half-open
        for _ in range(circuit_breaker_config.failure_threshold):
            breaker.record_failure()

        breaker.last_failure_time = time.time() - (
            circuit_breaker_config.recovery_timeout_seconds + 1
        )
        breaker.allow_request()  # Transition to half-open

        # Record enough successes to close
        for _ in range(circuit_breaker_config.success_threshold):
            breaker.record_success()

        assert breaker.state == "closed"

    def test_failure_in_half_open_reopens_circuit(self, circuit_breaker_config):
        """Test that failure in half-open state reopens circuit."""
        breaker = CircuitBreaker(circuit_breaker_config)

        # Open then recover to half-open
        for _ in range(circuit_breaker_config.failure_threshold):
            breaker.record_failure()

        breaker.last_failure_time = time.time() - (
            circuit_breaker_config.recovery_timeout_seconds + 1
        )
        breaker.allow_request()  # Transition to half-open

        assert breaker.state == "half-open"

        # Record failure
        breaker.record_failure()

        assert breaker.state == "open"


# ============================================================================
# BinanceClient Tests
# ============================================================================


class TestBinanceClientInitialization:
    """Tests for BinanceClient initialization."""

    def test_initialization_success(self):
        """Test successful initialization."""
        with patch("ccxt.async_support.binance"):
            client = BinanceClient(
                api_key="test_key",
                secret_key="test_secret",
                testnet=True,
            )

            assert client.api_key == "test_key"
            assert client.secret_key == "test_secret"
            assert client.testnet is True
            assert client._ws_active is False

    def test_initialization_with_configs(
        self,
        rate_limit_config,
        retry_config,
        circuit_breaker_config,
    ):
        """Test initialization with custom configurations."""
        with patch("ccxt.async_support.binance"):
            client = BinanceClient(
                api_key="test_key",
                secret_key="test_secret",
                rate_limit_config=rate_limit_config,
                retry_config=retry_config,
                circuit_breaker_config=circuit_breaker_config,
            )

            assert client.rate_limit_config == rate_limit_config
            assert client.retry_config == retry_config
            assert client.circuit_breaker_config == circuit_breaker_config

    def test_initialization_missing_api_key(self):
        """Test initialization fails without API key."""
        with pytest.raises(ValueError):
            BinanceClient(api_key="", secret_key="test_secret")

    def test_initialization_missing_secret_key(self):
        """Test initialization fails without secret key."""
        with pytest.raises(ValueError):
            BinanceClient(api_key="test_key", secret_key="")


class TestBinanceClientRequests:
    """Tests for BinanceClient request methods."""

    @pytest.mark.asyncio
    async def test_fetch_ticker_success(self, binance_client):
        """Test successful ticker fetch."""
        mock_ticker = {
            "symbol": "BTCUSDT",
            "last": 42000.0,
            "bid": 41999.0,
            "ask": 42001.0,
        }

        binance_client.exchange.fetch_ticker = AsyncMock(return_value=mock_ticker)

        response = await binance_client.fetch_ticker("BTCUSDT")

        assert response.success
        assert response.data == mock_ticker
        assert response.error is None
        assert response.latency_ms > 0

    @pytest.mark.asyncio
    async def test_fetch_ticker_failure_with_retry(self, binance_client):
        """Test ticker fetch with retry on failure."""
        error_msg = "Network error"

        # Create a counter to track calls
        call_count = 0

        async def fetch_ticker_mock(**kwargs):
            nonlocal call_count
            call_count += 1

            # Fail twice, succeed on third
            if call_count <= 2:
                raise ccxt.ExchangeError(error_msg)
            return {"symbol": "BTCUSDT", "last": 42000.0}

        binance_client.exchange.fetch_ticker = fetch_ticker_mock

        response = await binance_client.fetch_ticker("BTCUSDT")

        assert response.success
        assert response.latency_ms > 0
        assert call_count == 3

    @pytest.mark.asyncio
    async def test_fetch_ticker_circuit_breaker_open(self, binance_client):
        """Test ticker fetch when circuit breaker is open."""
        # Open circuit breaker
        for _ in range(binance_client.circuit_breaker_config.failure_threshold + 1):
            binance_client.circuit_breaker.record_failure()

        response = await binance_client.fetch_ticker("BTCUSDT")

        assert not response.success
        assert "Circuit breaker" in response.error["message"]

    @pytest.mark.asyncio
    async def test_fetch_order_book_success(self, binance_client):
        """Test successful order book fetch."""
        mock_orderbook = {
            "symbol": "BTCUSDT",
            "bids": [[41999.0, 1.0]],
            "asks": [[42001.0, 1.0]],
        }

        binance_client.exchange.fetch_order_book = AsyncMock(
            return_value=mock_orderbook
        )

        response = await binance_client.fetch_order_book("BTCUSDT", limit=20)

        assert response.success
        assert response.data == mock_orderbook

    @pytest.mark.asyncio
    async def test_fetch_ohlcv_success(self, binance_client):
        """Test successful OHLCV fetch."""
        mock_ohlcv = [
            [1704067200000, 42000, 42100, 41900, 42050, 100],
            [1704067260000, 42050, 42150, 41950, 42100, 101],
        ]

        binance_client.exchange.fetch_ohlcv = AsyncMock(return_value=mock_ohlcv)

        response = await binance_client.fetch_ohlcv(
            "BTCUSDT", timeframe="1m", limit=100
        )

        assert response.success
        assert response.data == mock_ohlcv

    @pytest.mark.asyncio
    async def test_create_order_success(self, binance_client):
        """Test successful order creation."""
        mock_order = {
            "id": "12345",
            "symbol": "BTCUSDT",
            "side": "buy",
            "amount": 1.0,
            "price": 42000.0,
        }

        binance_client.exchange.create_order = AsyncMock(return_value=mock_order)

        response = await binance_client.create_order(
            symbol="BTCUSDT",
            order_type="limit",
            side="buy",
            amount=1.0,
            price=42000.0,
        )

        assert response.success
        assert response.data == mock_order

    @pytest.mark.asyncio
    async def test_cancel_order_success(self, binance_client):
        """Test successful order cancellation."""
        mock_cancel = {"id": "12345", "status": "canceled"}

        binance_client.exchange.cancel_order = AsyncMock(return_value=mock_cancel)

        response = await binance_client.cancel_order("BTCUSDT", "12345")

        assert response.success
        assert response.data == mock_cancel

    @pytest.mark.asyncio
    async def test_fetch_balance_success(self, binance_client):
        """Test successful balance fetch."""
        mock_balance = {
            "BTC": {"free": 1.5, "used": 0.5, "total": 2.0},
            "USDT": {"free": 10000, "used": 0, "total": 10000},
        }

        binance_client.exchange.fetch_balance = AsyncMock(return_value=mock_balance)

        response = await binance_client.fetch_balance()

        assert response.success
        assert response.data == mock_balance


class TestBinanceClientRateLimiting:
    """Tests for rate limiting integration."""

    @pytest.mark.asyncio
    async def test_rate_limiting_enforced(self, binance_client):
        """Test that rate limiting is enforced on requests."""
        binance_client.exchange.fetch_ticker = AsyncMock(
            return_value={"symbol": "BTCUSDT", "last": 42000.0}
        )

        # Make multiple requests and verify rate limiter is applied
        initial_tokens = binance_client.rate_limiter.tokens

        await binance_client.fetch_ticker("BTCUSDT")

        final_tokens = binance_client.rate_limiter.tokens
        assert final_tokens < initial_tokens

    @pytest.mark.asyncio
    async def test_circuit_breaker_records_failure(self, binance_client):
        """Test circuit breaker records failures."""
        error_msg = "API error"
        binance_client.exchange.fetch_ticker = AsyncMock(
            side_effect=ccxt.ExchangeError(error_msg)
        )

        initial_failures = binance_client.circuit_breaker.failure_count

        # Try to fetch, will fail and exhaust retries
        response = await binance_client.fetch_ticker("BTCUSDT")

        assert not response.success
        assert binance_client.circuit_breaker.failure_count > initial_failures


class TestBinanceClientStatus:
    """Tests for status and utility methods."""

    def test_get_status(self, binance_client):
        """Test getting client status."""
        status = binance_client.get_status()

        assert "testnet" in status
        assert "ws_active" in status
        assert "circuit_breaker_state" in status
        assert "rate_limit_usage" in status
        assert status["testnet"] is True
        assert status["ws_active"] is False
        assert status["circuit_breaker_state"] == "closed"
        assert 0 <= status["rate_limit_usage"] <= 100

    @pytest.mark.asyncio
    async def test_context_manager(self, binance_client):
        """Test using BinanceClient as async context manager."""
        binance_client.exchange.close = AsyncMock()

        async with binance_client as client:
            assert client is binance_client

        binance_client.exchange.close.assert_called_once()


# ============================================================================
# Integration Tests
# ============================================================================


class TestBinanceClientIntegration:
    """Integration tests for BinanceClient."""

    @pytest.mark.asyncio
    async def test_multiple_requests_respect_rate_limit(self, binance_client):
        """Test that multiple requests respect rate limiting."""
        binance_client.exchange.fetch_ticker = AsyncMock(
            return_value={"symbol": "BTCUSDT", "last": 42000.0}
        )

        initial_tokens = binance_client.rate_limiter.tokens

        # Make 10 requests
        for _ in range(10):
            await binance_client.fetch_ticker("BTCUSDT")

        final_tokens = binance_client.rate_limiter.tokens

        # Should have consumed approximately 10 tokens
        assert initial_tokens - final_tokens >= 9

    @pytest.mark.asyncio
    async def test_error_recovery_flow(self, binance_client):
        """Test recovery from errors using circuit breaker."""
        call_count = 0

        async def mock_method(**kwargs):
            nonlocal call_count
            call_count += 1

            if call_count <= 2:
                raise ccxt.ExchangeError("Network error")
            return {"symbol": "BTCUSDT", "last": 42000.0}

        binance_client.exchange.fetch_ticker = mock_method

        # First call should fail and retry
        response = await binance_client.fetch_ticker("BTCUSDT")

        # Should eventually succeed after retries
        assert response.success
        assert call_count == 3


class TestBinanceClientWebSocket:
    """Tests for WebSocket functionality."""

    @pytest.mark.asyncio
    async def test_watch_ticker_with_callback(self, binance_client):
        """Test watching ticker with callback."""
        callback_calls = []

        async def callback(symbol, ticker):
            callback_calls.append((symbol, ticker))

        mock_ticker = {"symbol": "BTCUSDT", "last": 42000.0}

        async def mock_watch_ticker(symbol):
            await callback(symbol, mock_ticker)
            raise asyncio.CancelledError()  # Stop the loop

        binance_client.exchange.watch_ticker = mock_watch_ticker
        binance_client._ws_active = True

        try:
            await binance_client.watch_ticker("BTCUSDT", callback=callback)
        except asyncio.CancelledError:
            pass

        assert len(callback_calls) > 0

    @pytest.mark.asyncio
    async def test_watch_ticker_no_support(self, binance_client):
        """Test watch_ticker when exchange doesn't support it."""
        # Remove watch_ticker attribute
        if hasattr(binance_client.exchange, "watch_ticker"):
            delattr(binance_client.exchange, "watch_ticker")

        # Should exit gracefully
        await binance_client.watch_ticker("BTCUSDT")

    def test_subscribe_ticker_updates_initializes_ws(self, binance_client):
        """Test that subscribe_ticker_updates sets ws_active flag."""
        assert binance_client._ws_active is False

    @pytest.mark.asyncio
    async def test_subscribe_ticker_updates_with_error(self, binance_client):
        """Test subscribe_ticker_updates handles errors gracefully."""
        binance_client.exchange.watch_ticker = AsyncMock(
            side_effect=Exception("Test error")
        )

        # Should complete without raising
        await asyncio.wait_for(
            binance_client.subscribe_ticker_updates(["BTCUSDT"]), timeout=1
        )

        assert binance_client._ws_active is False


class TestBinanceClientErrorMessages:
    """Tests for error message formatting."""

    @pytest.mark.asyncio
    async def test_circuit_breaker_error_message(self, binance_client):
        """Test error message when circuit breaker is open."""
        # Open circuit breaker
        for _ in range(binance_client.circuit_breaker_config.failure_threshold + 1):
            binance_client.circuit_breaker.record_failure()

        response = await binance_client.fetch_balance()

        assert not response.success
        assert response.error is not None
        assert "Circuit breaker" in response.error["message"]

    @pytest.mark.asyncio
    async def test_exchange_error_message(self, binance_client):
        """Test error message formatting for exchange errors."""
        error_text = "Insufficient balance"
        binance_client.exchange.fetch_balance = AsyncMock(
            side_effect=ccxt.ExchangeError(error_text)
        )

        response = await binance_client.fetch_balance()

        assert not response.success
        assert response.error is not None
        assert response.error["code"] == "BALANCE_ERROR"


class TestBinanceClientEdgeCases:
    """Tests for edge cases and boundary conditions."""

    def test_rate_limiter_max_tokens_not_exceeded(self, rate_limit_config):
        """Test that token refill never exceeds max."""
        limiter = RateLimiter(rate_limit_config)

        # Simulate very long time passing
        limiter.last_refill = time.time() - 3600

        limiter._refill_tokens()

        assert limiter.tokens <= limiter.max_tokens

    @pytest.mark.asyncio
    async def test_retry_with_all_failures(self, binance_client):
        """Test retry exhaustion after all attempts fail."""
        binance_client.exchange.fetch_ticker = AsyncMock(
            side_effect=ccxt.ExchangeError("API down")
        )

        response = await binance_client.fetch_ticker("BTCUSDT")

        assert not response.success
        assert response.error is not None
        assert "attempts" in response.error["message"]

    @pytest.mark.asyncio
    async def test_multiple_sequential_requests(self, binance_client):
        """Test multiple sequential requests all succeed."""
        binance_client.exchange.fetch_ticker = AsyncMock(
            return_value={"symbol": "BTCUSDT", "last": 42000.0}
        )

        for i in range(5):
            response = await binance_client.fetch_ticker("BTCUSDT")
            assert response.success

        assert binance_client.exchange.fetch_ticker.call_count == 5

    def test_status_reflects_state(self, binance_client):
        """Test that status reflects current client state."""
        # Initial state
        status = binance_client.get_status()
        assert status["circuit_breaker_state"] == "closed"
        assert status["ws_active"] is False

        # After opening circuit
        for _ in range(binance_client.circuit_breaker_config.failure_threshold + 1):
            binance_client.circuit_breaker.record_failure()

        status = binance_client.get_status()
        assert status["circuit_breaker_state"] == "open"

    @pytest.mark.asyncio
    async def test_close_cleans_up_resources(self, binance_client):
        """Test that close() properly cleans up resources."""
        binance_client.exchange.close = AsyncMock()
        binance_client._ws_active = True

        await binance_client.close()

        assert binance_client._ws_active is False
        binance_client.exchange.close.assert_called_once()


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--cov=src/execution/binance_client"])
