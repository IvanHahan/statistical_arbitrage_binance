"""Test configuration for pytest."""

import os
from pathlib import Path

import pytest
import pytest_asyncio
from dotenv import load_dotenv

from src.strategies.price_tracker import PriceTrackerConfig

# Load .env from project root so credentials are available
load_dotenv(Path(__file__).resolve().parents[2] / ".env")

# Use testnet credentials for both testnet and live fields in integration tests.
# We always keep testnet=True so tests never hit the real live exchange.
#
# Env-var binding (see ADR-005 § Decision 4): BinanceClientConfig uses
# `env_prefix = "binance_"` plus `env_nested_delimiter = "__"`, so the
# canonical names are BINANCE_TESTNET_API_KEY (top-level) and
# BINANCE_RATE_LIMIT_CONFIG__LIMIT_PER_MINUTE (nested). The earlier
# `.env.template` and `.env.*.tmpl` files used different names
# (BINANCE_API_KEY, BINANCE_USE_TESTNET, BINANCE_API_SECRET) that
# never bound; the legacy BINANCE_TESTNET_API_KEY shape is the
# canonical top-level form, and the developer's existing .env
# continues to work without a rename.
TESTNET_API_KEY = os.getenv("BINANCE_TESTNET_API_KEY", "")
TESTNET_API_SECRET = os.getenv("BINANCE_TESTNET_API_SECRET", "")

from src.execution import ExecutionConfig, create_execution_engine
from src.infra.exchange import BinanceClient
from src.infra.exchange.binance_client import (
    BinanceClientConfig,
    BinanceRestClientConfig,
)
from src.infra.exchange.binance_ws_client import BinanceWebSocketClient
from src.infra.exchange.utils import CircuitBreakerConfig, RateLimitConfig, RetryConfig
from src.infra.redis_client import RedisClient
from src.market_collector import MarketDataCollector
from src.streams.consumer import AsyncQueueConsumer
from src.streams.publisher import AsyncQueuePublisher
from src.trade_manager import TradeManager, TradeManagerConfig


@pytest_asyncio.fixture
async def testnet_binance_futures_client():
    """Create a BinanceClient instance connected to testnet.

    Uses testnet credentials for both key slots so that switch_mode tests
    have valid credentials without ever hitting the real live exchange.
    """
    client = BinanceClient(
        config=BinanceRestClientConfig(
            testnet_api_key=TESTNET_API_KEY,
            testnet_api_secret=TESTNET_API_SECRET,
            live_api_key=TESTNET_API_KEY,
            live_api_secret=TESTNET_API_SECRET,
            testnet=True,
            rate_limit_config=RateLimitConfig(limit_per_minute=1200),
            retry_config=RetryConfig(max_retries=3),
            circuit_breaker_config=CircuitBreakerConfig(failure_threshold=5),
        ),
    )
    yield client


@pytest_asyncio.fixture
async def binance_ws_client():
    """Create a BinanceWebSocketClient connected to testnet.

    Uses testnet credentials for both key slots.
    """
    client = BinanceWebSocketClient(
        BinanceClientConfig(
            testnet_api_key=TESTNET_API_KEY,
            testnet_api_secret=TESTNET_API_SECRET,
            live_api_key=TESTNET_API_KEY,
            live_api_secret=TESTNET_API_SECRET,
            testnet=True,
        )
    )
    yield client
    await client.close()


@pytest_asyncio.fixture
async def redis_client():
    from src.infra.redis_client import RedisConfig

    config = RedisConfig(testnet_host="localhost", testnet_port=6379, db=0)
    client = RedisClient(config)
    await client.connect()
    yield client
    await client.disconnect()


async def _clean_db(pool):
    """Truncate test tables to ensure isolation."""
    async with pool.acquire() as conn:
        await conn.execute(
            "TRUNCATE TABLE position_legs, positions, discovered_pairs RESTART IDENTITY CASCADE"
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


@pytest_asyncio.fixture
async def market_collector(binance_ws_client):
    """Create a collector instance for testing."""
    from src.market_collector import MarketCollectorConfig

    config = MarketCollectorConfig()
    collector = MarketDataCollector(
        config=config,
        exchange_client=binance_ws_client,
    )
    collector.symbols = ["BTCUSDT", "ETHUSDT"]
    yield collector
    # Cleanup
    if collector.is_running:
        await collector.stop()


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
async def market_collector_with_asyncio_publisher(
    binance_ws_client, asyncio_market_publisher
):
    """Create a collector instance for testing."""
    from src.market_collector import MarketCollectorConfig

    config = MarketCollectorConfig()
    collector = MarketDataCollector(
        config=config,
        exchange_client=binance_ws_client,
        publisher=asyncio_market_publisher,
    )
    collector.symbols = ["BTCUSDT", "ETHUSDT"]
    yield collector
    # Cleanup
    await collector.stop()


@pytest_asyncio.fixture
async def position_manager(
    db_pool,
):
    """Create a HybridPositionManager instance for testing (used as persistent fallback)."""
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
    await strategy.update_pairs(
        [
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
    )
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
