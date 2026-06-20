"""Test configuration for pytest."""

import asyncio
import os
import sys
from pathlib import Path

import pytest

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
    """Set up test environment variables.

    T-034b (ADR-011): the per-mode double env-var pair
    (``BINANCE_TESTNET_API_KEY`` / ``BINANCE_LIVE_API_KEY`` etc.) is
    gone. The test fixture carries one credential set bound from
    ``BINANCE_API_KEY`` / ``BINANCE_API_SECRET``; the test environment
    is always testnet (no separate live credentials in the test
    fixture). Steps 3 (DatabaseConfig) and 4 (RedisConfig) collapse the
    corresponding per-mode host/port pairs in the same shape.
    """
    test_vars = {
        # Single credential set (T-034b step 2)
        "BINANCE_API_KEY": "test_api_key",
        "BINANCE_API_SECRET": "test_secret_key",
        # Transient shim; T-034c deletes. Tied to the runner's
        # switch_mode flag flip during the T-034b commit chain.
        "BINANCE_TESTNET": "true",
        # Per-mode pair (T-020d) — collapsed in steps 3/4
        "DATABASE__TESTNET_HOST": "localhost",
        "DATABASE__TESTNET_PORT": "5432",
        "DATABASE__TESTNET_DB_NAME": "test_trading_db",
        "DATABASE__LIVE_HOST": "localhost",
        "DATABASE__LIVE_PORT": "5433",
        "DATABASE__LIVE_DB_NAME": "test_trading_db",
        "REDIS__TESTNET_HOST": "localhost",
        "REDIS__TESTNET_PORT": "6379",
        "REDIS__LIVE_HOST": "localhost",
        "REDIS__LIVE_PORT": "6380",
        # Legacy flat forms (kept for tests that read them directly)
        "DATABASE_HOST": "localhost",
        "DATABASE_PORT": "5432",
        "DATABASE_NAME": "test_trading_db",
        "REDIS_HOST": "localhost",
        "REDIS_PORT": "6379",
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
