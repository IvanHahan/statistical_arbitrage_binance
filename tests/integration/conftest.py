"""Test configuration for pytest."""

import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from dotenv import load_dotenv

from src.execution import ExecutionConfig, create_execution_engine
from src.infra.exchange import BinanceClient
from src.infra.exchange.binance_client import (
    BinanceClientConfig,
    BinanceRestClientConfig,
)
from src.infra.exchange.binance_ws_client import BinanceWebSocketClient
from src.infra.exchange.utils import CircuitBreakerConfig, RateLimitConfig, RetryConfig
from src.infra.redis_client import RedisClient
from src.services.event_bus import RedisEventBusService
from src.services.market_collector_service import (
    MarketCollectorConfig,
    MarketCollectorService,
)
from src.services.postgres_service import PostgresService
from src.services.redis_service import RedisService

# Load .env from project root so credentials are available
load_dotenv(Path(__file__).resolve().parents[2] / ".env")

# T-034b (ADR-011) + T-034d (ADR-012): the per-mode double
# credential fields are gone. Each image carries one credential
# set. The test environment is always testnet, so we read from the
# canonical single-set env vars (`BINANCE_API_KEY` /
# `BINANCE_API_SECRET`). The pre-T-034d back-compat fallback to
# the old `BINANCE_TESTNET_*` names was removed in T-034d — the
# operator's local `.env` should be migrated to the canonical
# names at the same time. See the HANDOFF "Operator action"
# entry for T-034d.
TESTNET_API_KEY = os.getenv("BINANCE_API_KEY", "")
TESTNET_API_SECRET = os.getenv("BINANCE_API_SECRET", "")


@pytest_asyncio.fixture
async def testnet_binance_futures_client():
    """Create a BinanceClient instance connected to testnet.

    The test environment is always testnet (the test runner is
    ``app-testnet`` per ADR-011). The fixture reads the image's single
    credential set from ``BINANCE_API_KEY`` / ``BINANCE_API_SECRET``
    (with a back-compat fallback to the old per-mode env var names for
    the operator's local ``.env``).
    """
    client = BinanceClient(
        config=BinanceRestClientConfig(
            api_key=TESTNET_API_KEY,
            api_secret=TESTNET_API_SECRET,
            mode="testnet",
            rate_limit_config=RateLimitConfig(limit_per_minute=1200),
            retry_config=RetryConfig(max_retries=3),
            circuit_breaker_config=CircuitBreakerConfig(failure_threshold=5),
        ),
    )
    yield client


@pytest_asyncio.fixture
async def binance_ws_client():
    """Create a BinanceWebSocketClient connected to testnet.

    Uses the test environment's single credential set.
    """
    client = BinanceWebSocketClient(
        BinanceClientConfig(
            api_key=TESTNET_API_KEY,
            api_secret=TESTNET_API_SECRET,
            mode="testnet",
        )
    )
    yield client
    await client.close()


@pytest_asyncio.fixture
async def redis_client():
    from src.infra.redis_client import RedisConfig

    config = RedisConfig(host="localhost", port=6379, db=0)
    client = RedisClient(config)
    await client.connect()
    yield client
    await client.disconnect()


async def _clean_db(pool):
    """Truncate test tables to ensure isolation."""
    async with pool.acquire() as conn:
        await conn.execute(
            "TRUNCATE TABLE position_legs, positions, "
            "discovered_pairs RESTART IDENTITY CASCADE"
        )


@pytest_asyncio.fixture
async def db_pool():
    from src.infra.db import DatabaseConfig, init_db

    try:
        pool = init_db(DatabaseConfig())
        await pool.initialize()
    except Exception as e:
        pytest.skip(f"Skipping test: could not connect to database ({e})")
        return

    await _clean_db(pool)
    yield pool
    await _clean_db(pool)
    await pool.close()


def _make_event_bus_service(redis_wrapper: MagicMock) -> RedisEventBusService:
    event_bus_service = RedisEventBusService(RedisService(redis_wrapper))
    event_bus_service.publish = AsyncMock()
    return event_bus_service


@pytest_asyncio.fixture
async def market_collector(binance_ws_client):
    """Create a market collector service instance for testing."""
    config = MarketCollectorConfig()
    redis_wrapper = MagicMock()
    redis_wrapper.connect = AsyncMock(return_value=True)
    redis_wrapper.is_connected = True
    redis_wrapper.disconnect = AsyncMock()
    service = MarketCollectorService(
        config=config,
        event_bus_service=_make_event_bus_service(redis_wrapper),
        exchange_ws_client=binance_ws_client,
        exchange_client=MagicMock(),
    )
    service.symbols = ["BTCUSDT", "ETHUSDT"]
    yield service
    if service.is_collecting:
        await service.stop_collection()


@pytest_asyncio.fixture
async def market_collector_with_event_bus(
    binance_ws_client,
):
    """Create a collector service with a mocked event bus for testing."""
    config = MarketCollectorConfig()
    redis_wrapper = MagicMock()
    redis_wrapper.connect = AsyncMock(return_value=True)
    redis_wrapper.is_connected = True
    redis_wrapper.disconnect = AsyncMock()
    service = MarketCollectorService(
        config=config,
        event_bus_service=_make_event_bus_service(redis_wrapper),
        exchange_ws_client=binance_ws_client,
        exchange_client=MagicMock(),
    )
    service.symbols = ["BTCUSDT", "ETHUSDT"]
    yield service
    await service.stop_collection()


@pytest_asyncio.fixture
async def position_manager(db_pool):
    """Create a PositionManagerService for testing (DB-only fallback)."""
    from src.services.postgres_service import PostgresService
    from src.services.position_manager_service import (
        PositionManagerConfig,
        PositionManagerService,
    )

    yield PositionManagerService(
        PositionManagerConfig(),
        PostgresService(db_pool),
        None,
    )


@pytest_asyncio.fixture
async def hybrid_position_manager(db_pool, redis_client):
    """Create a PositionManagerService instance for testing."""
    from src.services.postgres_service import PostgresService
    from src.services.redis_service import RedisService
    from src.services.position_manager_service import (
        PositionManagerConfig,
        PositionManagerService,
    )

    yield PositionManagerService(
        PositionManagerConfig(),
        PostgresService(db_pool),
        RedisService(redis_client),
    )


@pytest_asyncio.fixture
async def execution_engine():
    """Create a paper ExecutionEngine instance for testing.

    Uses paper trading so the integration test exercises the full signal
    flow without placing real orders on the exchange.
    """
    engine = create_execution_engine(
        config=ExecutionConfig(
            execution_mode="paper",
            client_type="futures",
            leverage_ratio=1.0,
            margin_mode="ISOLATED",
        ),
    )
    yield engine
