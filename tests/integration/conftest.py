"""Test configuration for pytest."""

import os

import pytest
import pytest_asyncio

from src.execution import ExecutionConfig, ExecutionEngine
from src.infra.exchange import BinanceClient
from src.infra.exchange.binance_client import (
    BinanceClientConfig,
    BinanceRestClientConfig,
)
from src.infra.exchange.binance_ws_client_off import BinanceWebSocketClient
from src.infra.exchange.utils import CircuitBreakerConfig, RateLimitConfig, RetryConfig
from src.infra.redis_client import RedisClient
from src.market_collector import MarketDataCollector
from src.streams.consumer import AsyncQueueConsumer
from src.streams.publisher import AsyncQueuePublisher


@pytest.fixture(scope="module")
def skip_if_no_credentials():
    """Skip tests if API credentials are not available."""
    api_key = os.getenv("BINANCE_TESTNET_API_KEY")
    secret_key = os.getenv("BINANCE_TESTNET_API_SECRET") or os.getenv("BINANCE_TESTNET_SECRET_KEY")

    if not api_key or not secret_key:
        pytest.skip(
            "Skipping integration tests: BINANCE_TESTNET_API_KEY and "
            "BINANCE_TESTNET_API_SECRET environment variables not set"
        )


@pytest_asyncio.fixture
async def testnet_binance_futures_client(skip_if_no_credentials):
    """Create a BinanceFuturesClient instance connected to testnet."""
    client = BinanceClient(
        config=BinanceRestClientConfig(
            testnet_api_key=os.getenv("BINANCE_TESTNET_API_KEY"),
            testnet_api_secret=os.getenv("BINANCE_TESTNET_API_SECRET") or os.getenv("BINANCE_TESTNET_SECRET_KEY"),
            live_api_key=os.getenv("BINANCE_LIVE_API_KEY", ""),
            live_api_secret=os.getenv("BINANCE_LIVE_API_SECRET", ""),
            testnet=True,  # Use testnet
            rate_limit_config=RateLimitConfig(limit_per_minute=1200),
            retry_config=RetryConfig(max_retries=3),
            circuit_breaker_config=CircuitBreakerConfig(failure_threshold=5),
        ),
    )
    yield client


@pytest_asyncio.fixture
async def binance_ws_client():
    client = BinanceWebSocketClient(
        BinanceClientConfig(
            testnet_api_key=os.getenv("BINANCE_TESTNET_API_KEY"),
            testnet_api_secret=os.getenv("BINANCE_TESTNET_API_SECRET"),
            live_api_key=os.getenv("BINANCE_LIVE_API_KEY", ""),
            live_api_secret=os.getenv("BINANCE_LIVE_API_SECRET", ""),
            testnet=True,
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


@pytest_asyncio.fixture
async def db_pool():
    from src.infra.db import DatabaseConfig, init_db

    try:
        pool = await init_db(DatabaseConfig())
    except Exception as e:
        pytest.skip(f"Skipping test: could not connect to database ({e})")
        return

    yield pool
    await pool.close()


@pytest_asyncio.fixture
async def market_collector(binance_ws_client):
    """Create a collector instance for testing."""
    collector = MarketDataCollector(
        symbols=["BTCUSDT", "ETHUSDT"],
        exchange_client=binance_ws_client,
    )
    yield collector
    # Cleanup
    if collector.is_running:
        collector.stop()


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
async def market_collector_with_asyncio_publisher(
    binance_ws_client, asyncio_market_publisher
):
    """Create a collector instance for testing."""
    collector = MarketDataCollector(
        symbols=["BTCUSDT", "ETHUSDT"],
        exchange_client=binance_ws_client,
        publisher=asyncio_market_publisher,
    )
    yield collector
    # Cleanup
    collector.stop()


@pytest_asyncio.fixture
async def position_manager(
    db_pool,
):
    """Create a PersistentPositionManager instance for testing."""
    from src.position_manager import PersistentPositionManager

    manager = PersistentPositionManager(
        db_pool=db_pool,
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
    from src.strategies.pair_strategy import PairsStrategy, PairsStrategyConfig

    config = PairsStrategyConfig()
    strategy = PairsStrategy(
        config=config,
        consumer=AsyncQueueConsumer(asyncio_market_publisher.queues),
        publisher=asyncio_strategy_publisher,
        position_manager=position_manager,
    )
    yield strategy
    strategy.stop_listening()


@pytest_asyncio.fixture
async def execution_engine(
    testnet_binance_futures_client,
    position_manager,
    asyncio_strategy_publisher,
):
    """Create an ExecutionEngine instance for testing."""

    engine = ExecutionEngine(
        client=testnet_binance_futures_client,
        position_manager=position_manager,
        config=ExecutionConfig(),
        consumer=AsyncQueueConsumer(asyncio_strategy_publisher.queues),
    )
    yield engine
    engine.stop_listening()
