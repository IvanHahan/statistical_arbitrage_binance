"""Tests for database connection pooling and CRUD operations.

Unit tests with mocking for db.py
Integration tests with real TimescaleDB for operations.py
"""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio

from src.data.db import DatabasePool, close_db, init_db
from src.data.operations import MarketDataCRUD, SignalsCRUD, TradesCRUD
from src.utils.config import DatabaseConfig

# ============================================================================
# Unit Tests for DatabasePool (with mocks)
# ============================================================================


class TestDatabasePool:
    """Unit tests for connection pool."""

    @pytest.fixture
    def config(self) -> DatabaseConfig:
        """Create test database config."""
        return DatabaseConfig(
            host="localhost",
            port=5432,
            name="trading_db",
            user="postgres",
            password="postgres",
        )

    @pytest.fixture
    def pool(self, config: DatabaseConfig) -> DatabasePool:
        """Create a DatabasePool instance."""
        return DatabasePool(config, min_size=2, max_size=5)

    @pytest.mark.asyncio
    async def test_pool_initialization_success(self, pool: DatabasePool):
        """Test successful pool initialization."""
        # Mock asyncpg.create_pool - must be an awaitable
        mock_pool = AsyncMock()
        mock_create_pool = AsyncMock(return_value=mock_pool)
        with patch("src.data.db.asyncpg.create_pool", mock_create_pool):
            await pool.initialize()
            assert pool._pool is not None

    @pytest.mark.asyncio
    async def test_pool_initialization_failure(self, pool: DatabasePool):
        """Test pool initialization with database error."""
        import asyncpg

        mock_create_pool = AsyncMock(
            side_effect=asyncpg.PostgresError("Connection failed")
        )
        with patch("src.data.db.asyncpg.create_pool", mock_create_pool):
            with pytest.raises(asyncpg.PostgresError):
                await pool.initialize()

    @pytest.mark.asyncio
    async def test_pool_close(self, pool: DatabasePool):
        """Test pool closure."""
        mock_pool = AsyncMock()
        pool._pool = mock_pool

        await pool.close()
        mock_pool.close.assert_called_once()
        assert pool._pool is not None  # Pool ref still exists

    @pytest.mark.asyncio
    async def test_acquire_without_initialization(self, pool: DatabasePool):
        """Test acquiring connection without initialization."""
        with pytest.raises(RuntimeError, match="not initialized"):
            async with pool.acquire():
                pass

    @pytest.mark.asyncio
    async def test_acquire_success(self, pool: DatabasePool):
        """Test successful connection acquisition."""
        mock_connection = AsyncMock()
        mock_pool = AsyncMock()
        mock_pool.acquire.return_value = mock_connection
        mock_pool.release = AsyncMock()

        pool._pool = mock_pool

        async with pool.acquire() as conn:
            assert conn == mock_connection

        mock_pool.release.assert_called_once_with(mock_connection)

    @pytest.mark.asyncio
    async def test_health_check_success(self, pool: DatabasePool):
        """Test health check with success."""
        mock_connection = AsyncMock()
        mock_connection.fetchval.return_value = "PostgreSQL 15.4 on x86_64"
        mock_pool = AsyncMock()
        mock_pool.acquire.return_value = mock_connection
        mock_pool.release = AsyncMock()

        pool._pool = mock_pool

        result = await pool.health_check()
        assert result["status"] == "ok"
        assert "latency_ms" in result
        assert result["version"] == "PostgreSQL 15.4 on x86_64"

    @pytest.mark.asyncio
    async def test_health_check_not_initialized(self, pool: DatabasePool):
        """Test health check when pool not initialized."""
        result = await pool.health_check()
        assert result["status"] == "error"
        assert "not initialized" in result["message"]

    @pytest.mark.asyncio
    async def test_health_check_failure(self, pool: DatabasePool):
        """Test health check with connection failure."""
        mock_pool = AsyncMock()
        mock_pool.acquire.side_effect = Exception("Connection timeout")

        pool._pool = mock_pool

        result = await pool.health_check()
        assert result["status"] == "error"
        assert "Connection timeout" in result["message"]

    @pytest.mark.asyncio
    async def test_execute_query(self, pool: DatabasePool):
        """Test execute method."""
        mock_connection = AsyncMock()
        mock_connection.execute = AsyncMock()
        mock_pool = AsyncMock()
        mock_pool.acquire.return_value = mock_connection
        mock_pool.release = AsyncMock()

        pool._pool = mock_pool

        await pool.execute("SELECT * FROM table", "arg1")
        mock_connection.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_fetch_query(self, pool: DatabasePool):
        """Test fetch method."""
        mock_rows = [{"id": 1, "name": "test"}]
        mock_connection = AsyncMock()
        mock_connection.fetch.return_value = mock_rows
        mock_pool = AsyncMock()
        mock_pool.acquire.return_value = mock_connection
        mock_pool.release = AsyncMock()

        pool._pool = mock_pool

        result = await pool.fetch("SELECT * FROM table")
        assert result == mock_rows

    @pytest.mark.asyncio
    async def test_fetchval_query(self, pool: DatabasePool):
        """Test fetchval method."""
        mock_connection = AsyncMock()
        mock_connection.fetchval.return_value = 42
        mock_pool = AsyncMock()
        mock_pool.acquire.return_value = mock_connection
        mock_pool.release = AsyncMock()

        pool._pool = mock_pool

        result = await pool.fetchval("SELECT COUNT(*) FROM table")
        assert result == 42

    @pytest.mark.asyncio
    async def test_fetchrow_query(self, pool: DatabasePool):
        """Test fetchrow method."""
        mock_row = MagicMock()
        mock_connection = AsyncMock()
        mock_connection.fetchrow.return_value = mock_row
        mock_pool = AsyncMock()
        mock_pool.acquire.return_value = mock_connection
        mock_pool.release = AsyncMock()

        pool._pool = mock_pool

        result = await pool.fetchrow("SELECT * FROM table WHERE id = $1", 1)
        assert result == mock_row


# ============================================================================
# Fixtures for Integration Tests
# ============================================================================


@pytest_asyncio.fixture
async def db_config() -> DatabaseConfig:
    """Create database config for integration tests."""
    return DatabaseConfig(
        host="localhost",
        port=5432,
        name="trading_db",
        user="postgres",
        password="postgres",
    )


@pytest_asyncio.fixture
async def db_pool(db_config: DatabaseConfig):
    """Initialize and cleanup database pool."""
    pool = await init_db(db_config)
    yield pool
    await close_db()


# ============================================================================
# Integration Tests for MarketDataCRUD
# ============================================================================


@pytest.mark.asyncio
@pytest.mark.integration
class TestMarketDataCRUD:
    """Integration tests for market data CRUD operations."""

    @pytest_asyncio.fixture
    async def setup_teardown(self, db_pool):
        """Setup and teardown for each test."""
        # Clear existing data before test
        try:
            await db_pool.execute(
                "DELETE FROM trading.market_data WHERE symbol = 'BTCUSDT'"
            )
            await db_pool.execute(
                "DELETE FROM trading.market_data WHERE symbol = 'ETHUSDT'"
            )
        except Exception:
            pass  # Table might not exist yet
        yield
        # Cleanup after test
        try:
            await db_pool.execute(
                "DELETE FROM trading.market_data WHERE symbol = 'BTCUSDT'"
            )
            await db_pool.execute(
                "DELETE FROM trading.market_data WHERE symbol = 'ETHUSDT'"
            )
        except Exception:
            pass

    async def test_insert_single_candle(self, db_pool, setup_teardown):
        """Test inserting a single candle."""
        now = datetime.utcnow()
        result = await MarketDataCRUD.insert_candle(
            symbol="BTCUSDT",
            timestamp=now,
            open_price=Decimal("50000.00"),
            high_price=Decimal("51000.00"),
            low_price=Decimal("49500.00"),
            close_price=Decimal("50500.00"),
            volume=Decimal("100.5"),
        )
        assert result is True

    async def test_insert_multiple_candles(self, db_pool, setup_teardown):
        """Test batch insert of candles."""
        now = datetime.utcnow()
        candles = [
            {
                "symbol": "BTCUSDT",
                "timestamp": now - timedelta(minutes=i),
                "open": Decimal("50000.00"),
                "high": Decimal("51000.00"),
                "low": Decimal("49500.00"),
                "close": Decimal("50500.00"),
                "volume": Decimal("100.5"),
            }
            for i in range(5)
        ]
        count = await MarketDataCRUD.insert_candles(candles)
        assert count == 5

    async def test_get_candles_by_symbol(self, db_pool, setup_teardown):
        """Test retrieving candles by symbol."""
        now = datetime.utcnow()
        await MarketDataCRUD.insert_candle(
            symbol="BTCUSDT",
            timestamp=now,
            open_price=Decimal("50000.00"),
            high_price=Decimal("51000.00"),
            low_price=Decimal("49500.00"),
            close_price=Decimal("50500.00"),
            volume=Decimal("100.5"),
        )

        candles = await MarketDataCRUD.get_candles("BTCUSDT", limit=10)
        assert len(candles) == 1
        assert candles[0]["symbol"] == "BTCUSDT"

    async def test_get_latest_candle(self, db_pool, setup_teardown):
        """Test retrieving latest candle."""
        now = datetime.utcnow()
        await MarketDataCRUD.insert_candle(
            symbol="ETHUSDT",
            timestamp=now,
            open_price=Decimal("3000.00"),
            high_price=Decimal("3100.00"),
            low_price=Decimal("2900.00"),
            close_price=Decimal("3050.00"),
            volume=Decimal("50.0"),
        )

        latest = await MarketDataCRUD.get_latest_candle("ETHUSDT")
        assert latest is not None
        assert latest["symbol"] == "ETHUSDT"

    async def test_count_candles(self, db_pool, setup_teardown):
        """Test counting candles."""
        now = datetime.utcnow()
        await MarketDataCRUD.insert_candles(
            [
                {
                    "symbol": "BTCUSDT",
                    "timestamp": now - timedelta(minutes=i),
                    "open": Decimal("50000.00"),
                    "high": Decimal("51000.00"),
                    "low": Decimal("49500.00"),
                    "close": Decimal("50500.00"),
                    "volume": Decimal("100.5"),
                }
                for i in range(10)
            ]
        )

        count = await MarketDataCRUD.count_candles("BTCUSDT")
        assert count == 10


# ============================================================================
# Integration Tests for TradesCRUD
# ============================================================================


@pytest.mark.asyncio
@pytest.mark.integration
class TestTradesCRUD:
    """Integration tests for trades CRUD operations."""

    @pytest_asyncio.fixture
    async def setup_teardown(self, db_pool):
        """Setup and teardown for each test."""
        try:
            await db_pool.execute("DELETE FROM trading.trades WHERE symbol = 'BTCUSDT'")
            await db_pool.execute("DELETE FROM trading.trades WHERE symbol = 'ETHUSDT'")
        except Exception:
            pass
        yield
        try:
            await db_pool.execute("DELETE FROM trading.trades WHERE symbol = 'BTCUSDT'")
            await db_pool.execute("DELETE FROM trading.trades WHERE symbol = 'ETHUSDT'")
        except Exception:
            pass

    async def test_insert_trade_buy(self, db_pool, setup_teardown):
        """Test inserting a BUY trade."""
        trade_id = await TradesCRUD.insert_trade(
            symbol="BTCUSDT",
            side="BUY",
            quantity=Decimal("1.5"),
            price=Decimal("50000.00"),
            commission=Decimal("10.00"),
        )
        assert trade_id is not None
        assert isinstance(trade_id, int)

    async def test_insert_trade_sell(self, db_pool, setup_teardown):
        """Test inserting a SELL trade."""
        trade_id = await TradesCRUD.insert_trade(
            symbol="ETHUSDT",
            side="SELL",
            quantity=Decimal("10.0"),
            price=Decimal("3000.00"),
        )
        assert trade_id is not None

    async def test_insert_trade_invalid_side(self, db_pool, setup_teardown):
        """Test inserting trade with invalid side."""
        with pytest.raises(ValueError, match="Invalid side"):
            await TradesCRUD.insert_trade(
                symbol="BTCUSDT",
                side="INVALID",
                quantity=Decimal("1.0"),
                price=Decimal("50000.00"),
            )

    async def test_get_trades(self, db_pool, setup_teardown):
        """Test retrieving trades."""
        await TradesCRUD.insert_trade(
            symbol="BTCUSDT",
            side="BUY",
            quantity=Decimal("1.0"),
            price=Decimal("50000.00"),
        )
        await TradesCRUD.insert_trade(
            symbol="ETHUSDT",
            side="SELL",
            quantity=Decimal("10.0"),
            price=Decimal("3000.00"),
        )

        trades = await TradesCRUD.get_trades(limit=10)
        assert len(trades) >= 2

    async def test_count_trades(self, db_pool, setup_teardown):
        """Test counting trades."""
        await TradesCRUD.insert_trade(
            symbol="BTCUSDT",
            side="BUY",
            quantity=Decimal("1.0"),
            price=Decimal("50000.00"),
        )

        count = await TradesCRUD.count_trades("BTCUSDT")
        assert count >= 1


# ============================================================================
# Integration Tests for SignalsCRUD
# ============================================================================


@pytest.mark.asyncio
@pytest.mark.integration
class TestSignalsCRUD:
    """Integration tests for signals CRUD operations."""

    @pytest_asyncio.fixture
    async def setup_teardown(self, db_pool):
        """Setup and teardown for each test."""
        try:
            await db_pool.execute(
                "DELETE FROM trading.signals WHERE symbol = 'BTCUSDT'"
            )
            await db_pool.execute(
                "DELETE FROM trading.signals WHERE symbol = 'ETHUSDT'"
            )
        except Exception:
            pass
        yield
        try:
            await db_pool.execute(
                "DELETE FROM trading.signals WHERE symbol = 'BTCUSDT'"
            )
            await db_pool.execute(
                "DELETE FROM trading.signals WHERE symbol = 'ETHUSDT'"
            )
        except Exception:
            pass

    async def test_insert_signal_buy(self, db_pool, setup_teardown):
        """Test inserting a BUY signal."""
        signal_id = await SignalsCRUD.insert_signal(
            strategy="pairs_trading",
            symbol="BTCUSDT",
            signal="BUY",
            strength=Decimal("0.85"),
        )
        assert signal_id is not None

    async def test_insert_signal_with_metadata(self, db_pool, setup_teardown):
        """Test inserting signal with metadata."""
        metadata = {"zscore": 2.5, "correlation": 0.95}
        signal_id = await SignalsCRUD.insert_signal(
            strategy="mean_reversion",
            symbol="ETHUSDT",
            signal="SELL",
            metadata=metadata,
        )
        assert signal_id is not None

    async def test_insert_signal_invalid_type(self, db_pool, setup_teardown):
        """Test inserting signal with invalid type."""
        with pytest.raises(ValueError, match="Invalid signal"):
            await SignalsCRUD.insert_signal(
                strategy="test",
                symbol="BTCUSDT",
                signal="INVALID",
            )

    async def test_get_signals_by_strategy(self, db_pool, setup_teardown):
        """Test retrieving signals by strategy."""
        await SignalsCRUD.insert_signal(
            strategy="pairs_trading",
            symbol="BTCUSDT",
            signal="BUY",
        )
        await SignalsCRUD.insert_signal(
            strategy="pairs_trading",
            symbol="ETHUSDT",
            signal="SELL",
        )

        signals = await SignalsCRUD.get_signals(strategy="pairs_trading")
        assert len(signals) >= 2

    async def test_count_signals(self, db_pool, setup_teardown):
        """Test counting signals."""
        await SignalsCRUD.insert_signal(
            strategy="test",
            symbol="BTCUSDT",
            signal="HOLD",
        )

        count = await SignalsCRUD.count_signals(strategy="test")
        assert count >= 1
