"""Unit tests for Position CRUD operations."""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.data_operations.positions import PositionCRUD
from src.domain import PositionLeg


class AsyncContextMock:
    """Helper to create proper async context manager mock."""

    def __init__(self, return_value):
        self.return_value = return_value

    async def __aenter__(self):
        return self.return_value

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass


@pytest.fixture
def mock_db_pool(mock_connection):
    """Mock DatabasePool for testing."""
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=AsyncContextMock(mock_connection))
    return pool


@pytest.fixture
def mock_connection():
    """Mock database connection."""
    conn = AsyncMock()
    conn.transaction = MagicMock()
    conn.transaction.return_value.__aenter__ = AsyncMock()
    conn.transaction.return_value.__aexit__ = AsyncMock()
    return conn


@pytest.fixture
def sample_legs():
    """Sample position legs for testing."""
    return [
        PositionLeg(
            symbol="BTCUSDT",
            side="LONG",
            entry_price=50000.0,
            expected_entry_price=49950.0,
            quantity=0.1,
        ),
        PositionLeg(
            symbol="ETHUSDT",
            side="SHORT",
            entry_price=3000.0,
            expected_entry_price=3005.0,
            quantity=1.0,
        ),
    ]


@pytest.fixture
def position_crud(mock_db_pool):
    """PositionCRUD instance with mocked pool."""
    return PositionCRUD(mock_db_pool)


class TestPositionCRUD:
    """Test suite for PositionCRUD operations."""

    @pytest.mark.asyncio
    async def test_create_position(
        self, position_crud, mock_db_pool, mock_connection, sample_legs
    ):
        """Test creating a new position with legs."""
        # Setup
        mock_connection.execute = AsyncMock()
        mock_connection.transaction = MagicMock()
        mock_connection.transaction.return_value.__aenter__ = AsyncMock()
        mock_connection.transaction.return_value.__aexit__ = AsyncMock()

        position_id = "pos-123"
        strategy_type = "PAIR_ARBITRAGE"
        metadata = {"test": "data"}

        # Execute
        position = await position_crud.create(
            position_id=position_id,
            strategy_type=strategy_type,
            legs=sample_legs,
            metadata=metadata,
        )

        # Verify
        assert position.id == position_id
        assert position.strategy_type == strategy_type
        assert position.status == "OPEN"
        assert len(position.legs) == 2
        assert position.total_realized_pnl == 0.0
        assert position.metadata == metadata

        # Verify database calls (1 position insert + 2 leg inserts)
        assert mock_connection.execute.call_count == 3

    @pytest.mark.asyncio
    async def test_get_by_id_found(self, position_crud, mock_db_pool, mock_connection):
        """Test retrieving a position by ID when it exists."""
        # Setup
        position_id = "pos-123"
        mock_connection.fetchrow = AsyncMock(
            return_value={
                "position_id": position_id,
                "strategy_type": "PAIR_ARBITRAGE",
                "entry_time": datetime.utcnow(),
                "close_time": None,
                "status": "OPEN",
                "total_realized_pnl": 0.0,
                "total_unrealized_pnl": 100.0,
                "total_expected_pnl": 95.0,
                "metadata": {},
            }
        )

        mock_connection.fetch = AsyncMock(
            return_value=[
                {
                    "leg_id": "leg-1",
                    "position_id": position_id,
                    "symbol": "BTCUSDT",
                    "side": "LONG",
                    "entry_price": 50000.0,
                    "expected_entry_price": 49950.0,
                    "quantity": 0.1,
                    "current_price": 50100.0,
                    "exit_price": 0.0,
                    "expected_exit_price": 0.0,
                    "realized_pnl": 0.0,
                    "unrealized_pnl": 50.0,
                    "expected_pnl": 47.5,
                },
                {
                    "leg_id": "leg-2",
                    "position_id": position_id,
                    "symbol": "ETHUSDT",
                    "side": "SHORT",
                    "entry_price": 3000.0,
                    "expected_entry_price": 3005.0,
                    "quantity": 1.0,
                    "current_price": 2900.0,
                    "exit_price": 0.0,
                    "expected_exit_price": 0.0,
                    "realized_pnl": 0.0,
                    "unrealized_pnl": 50.0,
                    "expected_pnl": 47.5,
                },
            ]
        )

        # Execute
        position = await position_crud.get_by_id(position_id)

        # Verify
        assert position is not None
        assert position.id == position_id
        assert len(position.legs) == 2
        assert position.status == "OPEN"

    @pytest.mark.asyncio
    async def test_get_by_id_not_found(
        self, position_crud, mock_db_pool, mock_connection
    ):
        """Test retrieving a position by ID when it doesn't exist."""
        # Setup
        mock_connection.fetchrow = AsyncMock(return_value=None)

        # Execute
        position = await position_crud.get_by_id("non-existent")

        # Verify
        assert position is None

    @pytest.mark.asyncio
    async def test_get_by_strategy(self, position_crud, mock_db_pool, mock_connection):
        """Test retrieving positions by strategy type."""
        # Setup
        strategy_type = "PAIR_ARBITRAGE"
        mock_connection.fetch = AsyncMock(
            side_effect=[
                # First call returns positions
                [
                    {
                        "position_id": "pos-1",
                        "strategy_type": strategy_type,
                        "entry_time": datetime.utcnow(),
                        "close_time": None,
                        "status": "OPEN",
                        "total_realized_pnl": 0.0,
                        "total_unrealized_pnl": 100.0,
                        "total_expected_pnl": 95.0,
                        "metadata": {},
                    }
                ],
                # Subsequent calls return legs for each position
                [
                    {
                        "leg_id": "leg-1",
                        "position_id": "pos-1",
                        "symbol": "BTCUSDT",
                        "side": "LONG",
                        "entry_price": 50000.0,
                        "expected_entry_price": 49950.0,
                        "quantity": 0.1,
                        "current_price": 50100.0,
                        "exit_price": 0.0,
                        "expected_exit_price": 0.0,
                        "realized_pnl": 0.0,
                        "unrealized_pnl": 100.0,
                        "expected_pnl": 95.0,
                    }
                ],
            ]
        )

        # Execute
        positions = await position_crud.get_positions(strategy_type=strategy_type)

        # Verify
        assert len(positions) == 1
        assert positions[0].strategy_type == strategy_type
        assert len(positions[0].legs) == 1

    @pytest.mark.asyncio
    async def test_get_open_positions(
        self, position_crud, mock_db_pool, mock_connection
    ):
        """Test retrieving all open positions."""
        # Setup
        mock_connection.fetch = AsyncMock(
            side_effect=[
                # First call returns open positions
                [
                    {
                        "position_id": "pos-1",
                        "strategy_type": "PAIR_ARBITRAGE",
                        "entry_time": datetime.utcnow(),
                        "close_time": None,
                        "status": "OPEN",
                        "total_realized_pnl": 0.0,
                        "total_unrealized_pnl": 50.0,
                        "total_expected_pnl": 48.0,
                        "metadata": {},
                    },
                    {
                        "position_id": "pos-2",
                        "strategy_type": "MOMENTUM",
                        "entry_time": datetime.utcnow(),
                        "close_time": None,
                        "status": "OPEN",
                        "total_realized_pnl": 0.0,
                        "total_unrealized_pnl": 75.0,
                        "total_expected_pnl": 72.0,
                        "metadata": {},
                    },
                ],
                # Subsequent calls return legs
                [],
                [],
            ]
        )

        # Execute
        positions = await position_crud.get_positions(status="OPEN")

        # Verify
        assert len(positions) == 2
        assert all(p.status == "OPEN" for p in positions)

    @pytest.mark.asyncio
    async def test_update_pnl(self, position_crud, mock_db_pool, mock_connection):
        """Test updating PnL for a position."""
        # Setup
        mock_connection.transaction = MagicMock(return_value=AsyncContextMock(None))
        mock_connection.execute = AsyncMock()
        mock_connection.fetchrow = AsyncMock(
            side_effect=[
                # PnL calculation result
                {
                    "total_unrealized": 150.0,
                    "total_realized": 0.0,
                    "total_expected": 145.0,
                },
                # get_by_id position result
                {
                    "position_id": "pos-123",
                    "strategy_type": "PAIR_ARBITRAGE",
                    "entry_time": datetime.utcnow(),
                    "close_time": None,
                    "status": "OPEN",
                    "total_realized_pnl": 0.0,
                    "total_unrealized_pnl": 150.0,
                    "total_expected_pnl": 145.0,
                    "metadata": {},
                },
            ]
        )
        mock_connection.fetch = AsyncMock(return_value=[])

        leg_updates = [
            ("leg-1", 100.0, 0.0, 98.0, 50100.0),
            ("leg-2", 50.0, 0.0, 47.0, 2900.0),
        ]

        # Execute
        position = await position_crud.update_pnl("pos-123", leg_updates)

        # Verify
        assert position is not None
        # Verify leg updates were executed
        assert mock_connection.execute.call_count >= 2

    @pytest.mark.asyncio
    async def test_close_position(self, position_crud, mock_db_pool, mock_connection):
        """Test closing a position."""
        # Setup
        mock_connection.transaction = MagicMock(return_value=AsyncContextMock(None))
        mock_connection.execute = AsyncMock()
        mock_connection.fetchrow = AsyncMock(
            return_value={
                "position_id": "pos-123",
                "strategy_type": "PAIR_ARBITRAGE",
                "entry_time": datetime.utcnow(),
                "close_time": datetime.utcnow(),
                "status": "CLOSED",
                "total_realized_pnl": 250.0,
                "total_unrealized_pnl": 0.0,
                "total_expected_pnl": 240.0,
                "metadata": {},
            }
        )
        mock_connection.fetch = AsyncMock(return_value=[])

        exit_prices = {"leg-1": 51000.0, "leg-2": 2950.0}

        # Execute
        position = await position_crud.close_position("pos-123", exit_prices)

        # Verify
        assert position is not None
        # Verify exit prices update, PnL calculation, and status update were executed
        assert mock_connection.execute.call_count >= 3

    @pytest.mark.asyncio
    async def test_delete_position(self, position_crud, mock_db_pool, mock_connection):
        """Test deleting a position."""
        # Setup
        mock_connection.transaction = MagicMock(return_value=AsyncContextMock(None))
        mock_connection.execute = AsyncMock(
            side_effect=[
                "DELETE 2",  # legs deleted
                "DELETE 1",  # position deleted
            ]
        )

        # Execute
        result = await position_crud.delete("pos-123")

        # Verify
        assert result is True
        assert mock_connection.execute.call_count == 2

    @pytest.mark.asyncio
    async def test_delete_position_not_found(
        self, position_crud, mock_db_pool, mock_connection
    ):
        """Test deleting a non-existent position."""
        # Setup
        mock_connection.transaction = MagicMock(return_value=AsyncContextMock(None))
        mock_connection.execute = AsyncMock(
            side_effect=[
                "DELETE 0",  # no legs deleted
                "DELETE 0",  # no position deleted
            ]
        )

        # Execute
        result = await position_crud.delete("non-existent")

        # Verify
        assert result is False

    @pytest.mark.asyncio
    async def test_get_position_summary(
        self, position_crud, mock_db_pool, mock_connection
    ):
        """Test getting position summary statistics."""
        # Setup
        mock_connection.fetchrow = AsyncMock(
            return_value={
                "total_positions": 10,
                "open_positions": 3,
                "closed_positions": 6,
                "failed_positions": 1,
                "total_realized_pnl": 1500.50,
                "total_unrealized_pnl": 250.25,
                "avg_realized_pnl": 250.08,
            }
        )

        # Execute
        summary = await position_crud.get_position_summary()

        # Verify
        assert summary["total_positions"] == 10
        assert summary["open_positions"] == 3
        assert summary["closed_positions"] == 6
        assert summary["failed_positions"] == 1
        assert summary["total_realized_pnl"] == 1500.50
        assert summary["total_unrealized_pnl"] == 250.25
        assert summary["avg_realized_pnl"] == 250.08

    @pytest.mark.asyncio
    async def test_get_position_summary_with_position_filter(
        self, position_crud, mock_db_pool, mock_connection
    ):
        """Test getting position summary for a specific position."""
        # Setup
        mock_connection.fetchrow = AsyncMock(
            return_value={
                "total_positions": 1,
                "open_positions": 1,
                "closed_positions": 0,
                "failed_positions": 0,
                "total_realized_pnl": 0.0,
                "total_unrealized_pnl": 150.0,
                "avg_realized_pnl": 0.0,
            }
        )

        # Execute
        summary = await position_crud.get_position_summary(position_id="pos-123")

        # Verify
        assert summary["total_positions"] == 1
        assert summary["open_positions"] == 1
        # Verify query was called with position_id parameter
        mock_connection.fetchrow.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_symbols_for_active_positions(
        self, position_crud, mock_db_pool, mock_connection
    ):
        """Test retrieving symbols from only OPEN position legs."""
        mock_connection.fetch = AsyncMock(
            return_value=[
                {"symbol": "BTCUSDT"},
                {"symbol": "ETHUSDT"},
                {"symbol": "SOLUSDT"},
            ]
        )

        symbols = await position_crud.get_symbols_for_active_positions()

        assert len(symbols) == 3
        assert set(symbols) == {"BTCUSDT", "ETHUSDT", "SOLUSDT"}

        call_args = mock_connection.fetch.call_args
        assert "positions" in call_args.args[0]
        assert "status = 'OPEN'" in call_args.args[0]
        assert "INNER JOIN" in call_args.args[0]

    @pytest.mark.asyncio
    async def test_get_active_symbols(
        self, position_crud, mock_db_pool, mock_connection
    ):
        """``get_active_symbols`` delegates to ``get_symbols_for_active_positions``."""
        mock_connection.fetch = AsyncMock(
            return_value=[
                {"symbol": "BTCUSDT"},
                {"symbol": "ETHUSDT"},
            ]
        )

        symbols = await position_crud.get_active_symbols()

        assert set(symbols) == {"BTCUSDT", "ETHUSDT"}

    @pytest.mark.asyncio
    async def test_has_active_positions_true(
        self, position_crud, mock_db_pool, mock_connection
    ):
        mock_connection.fetchrow = AsyncMock(return_value={"has_open": True})

        assert await position_crud.has_active_positions() is True

    @pytest.mark.asyncio
    async def test_has_active_positions_false(
        self, position_crud, mock_db_pool, mock_connection
    ):
        mock_connection.fetchrow = AsyncMock(return_value={"has_open": False})

        assert await position_crud.has_active_positions() is False

    @pytest.mark.asyncio
    async def test_get_active_symbols_empty(
        self, position_crud, mock_db_pool, mock_connection
    ):
        """Test retrieving active symbols when no open positions exist."""
        mock_connection.fetch = AsyncMock(return_value=[])

        symbols = await position_crud.get_active_symbols()

        assert symbols == []
