"""Test configuration for pytest."""

import asyncio
import os
import sys
from pathlib import Path

import pytest
import pytest_asyncio

from src.execution.binance_future_client import (
    BinanceFuturesClient,
    CircuitBreakerConfig,
    RateLimitConfig,
    RetryConfig,
)

# Add src directory to Python path for tests
sys.path.insert(0, str(Path(__file__).parent / "src"))


@pytest.fixture(scope="session")
def event_loop():
    """Create an instance of the default event loop for the test session."""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
def config_dir():
    """Provide path to test configuration directory."""
    return Path(__file__).parent / "config"


@pytest.fixture
def test_env():
    """Set up test environment variables."""
    test_vars = {
        "BINANCE_API_KEY": "test_api_key",
        "BINANCE_SECRET_KEY": "test_secret_key",
        "BINANCE_TESTNET": "true",
        "DATABASE_HOST": "localhost",
        "DATABASE_NAME": "test_trading_db",
        "LOG_LEVEL": "DEBUG",
    }

    # Store original values
    original_vars = {}
    for key, value in test_vars.items():
        original_vars[key] = os.environ.get(key)
        os.environ[key] = value

    yield test_vars

    # Restore original values
    for key, original_value in original_vars.items():
        if original_value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = original_value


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
