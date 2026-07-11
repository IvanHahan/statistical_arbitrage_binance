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
from src.strategies.price_tracker import PriceTrackerConfig
from src.streams.consumer import AsyncQueueConsumer
from src.streams.publisher import AsyncQueuePublisher
from src.trade_manager import TradeManager, TradeManagerConfig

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
        postgres_service=PostgresService(MagicMock()),
        exchange_ws_client=binance_ws_client,
        exchange_client=MagicMock(),
    )
    service._attached = True
    service.symbols = ["BTCUSDT", "ETHUSDT"]
    yield service
    if service.is_collecting:
        await service.stop_collection()


@pytest_asyncio.fixture
async def asyncio_market_publisher():
    """Create an AsyncQueuePublisher instance for testing."""
    publisher = AsyncQueuePublisher()
    yield publisher


@pytest_asyncio.fixture
async def asyncio_strategy_publisher():
    """Create an AsyncQueuePublisher instance for testing."""
    publisher = AsyncQueuePublisher()
    yield publisher


@pytest_asyncio.fixture
async def asyncio_trade_publisher():
    """Create an AsyncQueuePublisher instance for testing."""
    publisher = AsyncQueuePublisher()
    yield publisher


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
        postgres_service=PostgresService(MagicMock()),
        exchange_ws_client=binance_ws_client,
        exchange_client=MagicMock(),
    )
    service._attached = True
    service.symbols = ["BTCUSDT", "ETHUSDT"]
    yield service
    await service.stop_collection()


@pytest_asyncio.fixture
async def position_manager(
    db_pool,
):
    """Create a HybridPositionManager for testing (persistent fallback)."""
    from src.position_manager import HybridPositionManager

    manager = HybridPositionManager(
        db_pool=db_pool,
        redis_client=None,
    )
    yield manager


@pytest_asyncio.fixture
async def hybrid_position_manager(
    db_pool,
    redis_client,
):
    """Create a HybridPositionManager instance for testing."""
    from src.position_manager import HybridPositionManager

    manager = HybridPositionManager(
        db_pool=db_pool,
        redis_client=redis_client,
    )
    yield manager


@pytest_asyncio.fixture
async def pair_strategy(
    asyncio_market_publisher: AsyncQueuePublisher,
    asyncio_strategy_publisher: AsyncQueuePublisher,
    position_manager,
):
    """Create a PairsStrategy instance for testing."""
    from datetime import datetime, timedelta, timezone

    from src.pair_discovery.models import DiscoveredPair
    from src.strategies.pair_strategy import PairsStrategy, PairsStrategyConfig

    config = PairsStrategyConfig(
        zscore_entry=0.01,
        zscore_exit=-1.0,
        min_correlation=-1.0,
        min_spread_pct=0.0,
        price_tracker=PriceTrackerConfig(lookback_period=3, tick_accumulation_sec=0.1),
    )
    strategy = PairsStrategy(
        config=config,
        consumer=AsyncQueueConsumer(asyncio_market_publisher.queues),
        publisher=asyncio_strategy_publisher,
        position_manager=position_manager,
    )
    now = datetime.now(timezone.utc)
    discovered = [
        DiscoveredPair(
            pair=("BTCUSDT", "ETHUSDT"),
            correlation=0.9,
            adf_pvalue=0.01,
            half_life_hours=10.0,
            current_zscore=0.0,
            hedge_ratio=1.0,
            avg_spread=0.0,
            discovered_at=now,
            expires_at=now + timedelta(hours=24),
            lookback_days=1,
        )
    ]
    event = {
        "strategy_name": "pairs_strategy",
        "pairs": [dp.to_dict() for dp in discovered],
    }
    await strategy.on_discovered_pairs(event)
    yield strategy
    strategy.stop_listening()


@pytest_asyncio.fixture
async def trade_manager(
    position_manager,
    execution_engine,
    asyncio_strategy_publisher: AsyncQueuePublisher,
    asyncio_trade_publisher: AsyncQueuePublisher,
):
    """Create a TradeManager instance for testing."""
    manager = TradeManager(
        position_manager=position_manager,
        execution_engine=execution_engine,
        consumer=AsyncQueueConsumer(asyncio_strategy_publisher.queues),
        publisher=asyncio_trade_publisher,
        config=TradeManagerConfig(),
    )
    yield manager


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
