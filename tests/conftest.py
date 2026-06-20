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
    GONE in step 7. The test fixture carries one credential set bound
    from ``BINANCE_API_KEY`` / ``BINANCE_API_SECRET`` + one DB / Redis
    set + ``MODE=testnet``. The test environment is always testnet (no
    separate live credentials in the test fixture).
    """
    test_vars = {
        # Mode (T-034b step 1) — test environment is always testnet
        "MODE": "testnet",
        # Single credential set (T-034b step 2)
        "BINANCE_API_KEY": "test_api_key",
        "BINANCE_API_SECRET": "test_secret_key",
        # Transient shim; T-034c deletes. Tied to the runner's
        # switch_mode flag flip during the T-034b commit chain.
        "BINANCE_TESTNET": "true",
        # Direct host/port/name (T-034b steps 3+4)
        "DATABASE_HOST": "localhost",
        "DATABASE_PORT": "5432",
        "DATABASE_NAME": "test_trading_db",
        "REDIS_HOST": "localhost",
        "REDIS_PORT": "6379",
        # Single Telegram credential set (T-034b step 5+6 redesign):
        # each image carries only its own creds — no per-mode pair.
        "TELEGRAM_BOT_TOKEN": "0:0",
        "TELEGRAM_API_ID": "1",
        "TELEGRAM_API_HASH": "a" * 32,
        "TELEGRAM_CHAT_ID": "1",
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
