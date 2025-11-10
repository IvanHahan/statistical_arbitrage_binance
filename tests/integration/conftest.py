"""Test configuration for pytest."""

import os

import pytest
import pytest_asyncio

from src.collectors.market_data_collector import MarketDataCollector
from src.execution.binance_future_client import (
    BinanceFuturesClient,
    CircuitBreakerConfig,
    RateLimitConfig,
    RetryConfig,
)


@pytest.fixture(scope="module")
def skip_if_no_credentials():
    """Skip tests if API credentials are not available."""
    api_key = os.getenv("BINANCE_FUTURES_API_KEY")
    secret_key = os.getenv("BINANCE_FUTURES_SECRET_KEY")

    if not api_key or not secret_key:
        pytest.skip(
            "Skipping integration tests: BINANCE_FUTURES_API_KEY and "
            "BINANCE_FUTURES_SECRET_KEY environment variables not set"
        )


@pytest_asyncio.fixture
async def testnet_binance_futures_client(skip_if_no_credentials):
    """Create a BinanceFuturesClient instance connected to testnet."""
    client = BinanceFuturesClient(
        api_key=os.getenv("BINANCE_FUTURES_API_KEY"),
        secret_key=os.getenv("BINANCE_FUTURES_SECRET_KEY"),
        testnet=True,  # Use testnet
        rate_limit_config=RateLimitConfig(limit_per_minute=1200),
        retry_config=RetryConfig(max_retries=3),
        circuit_breaker_config=CircuitBreakerConfig(failure_threshold=5),
    )
    yield client
    await client.close()


@pytest_asyncio.fixture
async def collector(testnet_binance_futures_client, sample_symbols, validator):
    """Create a collector instance for testing."""
    collector = MarketDataCollector(
        symbols=sample_symbols,
        binance_client=testnet_binance_futures_client,
        validator=validator,
    )
    yield collector
    # Cleanup
    if collector.is_running:
        await collector.stop()
