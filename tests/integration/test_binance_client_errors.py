"""Integration tests for BinanceClient error handling against real testnet API."""

import pytest
import pytest_asyncio

from src.infra.exchange.binance_client import (
    BinanceClient,
    BinanceClientError,
    BinanceRestClientConfig,
)
from src.infra.exchange.utils import CircuitBreakerConfig, RateLimitConfig, RetryConfig


@pytest_asyncio.fixture
async def binance_client():
    """Create a fresh BinanceClient with permissive circuit breaker for testing."""
    from tests.integration.conftest import TESTNET_API_KEY, TESTNET_API_SECRET

    client = BinanceClient(
        config=BinanceRestClientConfig(
            api_key=TESTNET_API_KEY,
            api_secret=TESTNET_API_SECRET,
            mode="testnet",
            testnet=True,
            rate_limit_config=RateLimitConfig(limit_per_minute=1200),
            retry_config=RetryConfig(max_retries=3),
            circuit_breaker_config=CircuitBreakerConfig(failure_threshold=5),
        ),
    )
    yield client
    await client.close()


@pytest.mark.asyncio
async def test_invalid_symbol_status_fails_fast_no_retry(binance_client):
    """Invalid symbol (-1122) should fail immediately without retrying.

    Regression: previously this would retry 3 times and trip the circuit breaker.
    """
    # Use a deliberately invalid symbol that will return -1122
    with pytest.raises(BinanceClientError, match="futures_klines"):
        await binance_client.fetch_ohlcv(
            symbol="INVALID_SYMBOL_123",
            timeframe="1h",
            limit=10,
        )

    # Circuit breaker should still be closed — no failures recorded
    assert binance_client.circuit_breaker.state == "closed"
    assert binance_client.circuit_breaker.failure_count == 0


@pytest.mark.asyncio
async def test_valid_symbol_after_invalid_still_works(binance_client):
    """A valid request after an invalid symbol request should succeed.

    Regression: the invalid symbol used to trip the circuit breaker,
    blocking all subsequent requests for 60 seconds.
    """
    # First, trigger an invalid symbol error
    with pytest.raises(BinanceClientError):
        await binance_client.fetch_ohlcv(
            symbol="INVALID_SYMBOL_123",
            timeframe="1h",
            limit=10,
        )

    # Circuit breaker should still be closed
    assert binance_client.circuit_breaker.state == "closed"

    # A valid symbol should work immediately after
    candles = await binance_client.fetch_ohlcv(
        symbol="BTCUSDT",
        timeframe="1h",
        limit=5,
    )
    assert isinstance(candles, list)
    assert len(candles) > 0


@pytest.mark.asyncio
async def test_get_exchange_info_parses_all_symbols(binance_client):
    """get_exchange_info() should parse without validation errors.

    Regression: ExchangeSymbol model had spot-only fields
    (quoteAssetPrecision, baseCommissionPrecision, quoteCommissionPrecision)
    that futures API doesn't return, causing Pydantic ValidationError.
    """
    info = await binance_client.get_exchange_info()

    assert len(info.symbols) > 0
    assert all(s.symbol for s in info.symbols)
    assert all(s.status for s in info.symbols)
    assert all(s.base_asset for s in info.symbols)
    assert all(s.quote_asset for s in info.symbols)

    # Verify TRADING status filtering would work
    trading_symbols = [s for s in info.symbols if s.status == "TRADING"]
    assert len(trading_symbols) > 0

    # Verify no symbol has empty critical fields
    for sym in info.symbols:
        assert sym.base_asset_precision >= 0
        assert sym.quote_precision >= 0
