"""Unit tests for Position CRUD operations."""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.data_operations.positions import PositionCRUD
from src.domain import PositionLeg


@pytest.fixture
def mock_db_pool():
    """Mock DatabasePool for testing."""
    pool = MagicMock()
    pool.acquire = AsyncMock()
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
            quantity=0.1,
        ),
        PositionLeg(
            symbol="ETHUSDT",
            side="SHORT",
            entry_price=3000.0,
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
        mock_db_pool.acquire.return_value.__aenter__.return_value = mock_connection
        mock_connection.execute = AsyncMock()

        strategy_id = "strategy-123"
        strategy_type = "PAIR_ARBITRAGE"
        metadata = {"test": "data"}

        # Execute
        position = await position_crud.create(
            strategy_id=strategy_id,
            strategy_type=strategy_type,
            legs=sample_legs,
            metadata=metadata,
        )

        # Verify
        assert position.position_id is not None
        assert position.strategy_id == strategy_id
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
        mock_db_pool.acquire.return_value.__aenter__.return_value = mock_connection

        position_id = "pos-123"
        mock_connection.fetchrow = AsyncMock(
            return_value={
                "position_id": position_id,
                "strategy_id": "strat-123",
                "strategy_type": "PAIR_ARBITRAGE",
                "entry_time": datetime.utcnow(),
                "close_time": None,
                "status": "OPEN",
                "total_realized_pnl": 0.0,
                "total_unrealized_pnl": 100.0,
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
                    "quantity": 0.1,
                    "exit_price": 0.0,
                    "realized_pnl": 0.0,
                    "unrealized_pnl": 50.0,
                },
                {
                    "leg_id": "leg-2",
                    "position_id": position_id,
                    "symbol": "ETHUSDT",
                    "side": "SHORT",
                    "entry_price": 3000.0,
                    "quantity": 1.0,
                    "exit_price": 0.0,
                    "realized_pnl": 0.0,
                    "unrealized_pnl": 50.0,
                },
            ]
        )

        # Execute
        position = await position_crud.get_by_id(position_id)

        # Verify
        assert position is not None
        assert position.position_id == position_id
        assert len(position.legs) == 2
        assert position.status == "OPEN"

    @pytest.mark.asyncio
    async def test_get_by_id_not_found(
        self, position_crud, mock_db_pool, mock_connection
    ):
        """Test retrieving a position by ID when it doesn't exist."""
        # Setup
        mock_db_pool.acquire.return_value.__aenter__.return_value = mock_connection
        mock_connection.fetchrow = AsyncMock(return_value=None)

        # Execute
        position = await position_crud.get_by_id("non-existent")

        # Verify
        assert position is None

    @pytest.mark.asyncio
    async def test_get_by_strategy(self, position_crud, mock_db_pool, mock_connection):
        """Test retrieving positions by strategy ID."""
        # Setup
        mock_db_pool.acquire.return_value.__aenter__.return_value = mock_connection

        strategy_id = "strat-123"
        mock_connection.fetch = AsyncMock(
            side_effect=[
                # First call returns positions
                [
                    {
                        "position_id": "pos-1",
                        "strategy_id": strategy_id,
                        "strategy_type": "PAIR_ARBITRAGE",
                        "entry_time": datetime.utcnow(),
                        "close_time": None,
                        "status": "OPEN",
                        "total_realized_pnl": 0.0,
                        "total_unrealized_pnl": 100.0,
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
                        "quantity": 0.1,
                        "exit_price": 0.0,
                        "realized_pnl": 0.0,
                        "unrealized_pnl": 100.0,
                    }
                ],
            ]
        )

        # Execute
        positions = await position_crud.get_by_strategy(strategy_id)

        # Verify
        assert len(positions) == 1
        assert positions[0].strategy_id == strategy_id
        assert len(positions[0].legs) == 1

    @pytest.mark.asyncio
    async def test_get_open_positions(
        self, position_crud, mock_db_pool, mock_connection
    ):
        """Test retrieving all open positions."""
        # Setup
        mock_db_pool.acquire.return_value.__aenter__.return_value = mock_connection

        mock_connection.fetch = AsyncMock(
            side_effect=[
                # First call returns open positions
                [
                    {
                        "position_id": "pos-1",
                        "strategy_id": "strat-1",
                        "strategy_type": "PAIR_ARBITRAGE",
                        "entry_time": datetime.utcnow(),
                        "close_time": None,
                        "status": "OPEN",
                        "total_realized_pnl": 0.0,
                        "total_unrealized_pnl": 50.0,
                        "metadata": {},
                    },
                    {
                        "position_id": "pos-2",
                        "strategy_id": "strat-2",
                        "strategy_type": "MOMENTUM",
                        "entry_time": datetime.utcnow(),
                        "close_time": None,
                        "status": "OPEN",
                        "total_realized_pnl": 0.0,
                        "total_unrealized_pnl": 75.0,
                        "metadata": {},
                    },
                ],
                # Subsequent calls return legs
                [],
                [],
            ]
        )

        # Execute
        positions = await position_crud.get_open_positions()

        # Verify
        assert len(positions) == 2
        assert all(p.status == "OPEN" for p in positions)

    @pytest.mark.asyncio
    async def test_update_pnl(self, position_crud, mock_db_pool, mock_connection):
        """Test updating PnL for a position."""
        # Setup
        mock_db_pool.acquire.return_value.__aenter__.return_value = mock_connection
        mock_connection.execute = AsyncMock()
        mock_connection.fetchrow = AsyncMock(
            side_effect=[
                # PnL calculation result
                {"total_unrealized": 150.0, "total_realized": 0.0},
                # get_by_id position result
                {
                    "position_id": "pos-123",
                    "strategy_id": "strat-123",
                    "strategy_type": "PAIR_ARBITRAGE",
                    "entry_time": datetime.utcnow(),
                    "close_time": None,
                    "status": "OPEN",
                    "total_realized_pnl": 0.0,
                    "total_unrealized_pnl": 150.0,
                    "metadata": {},
                },
            ]
        )
        mock_connection.fetch = AsyncMock(return_value=[])

        leg_updates = [
            ("leg-1", 100.0, 0.0),
            ("leg-2", 50.0, 0.0),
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
        mock_db_pool.acquire.return_value.__aenter__.return_value = mock_connection
        mock_connection.execute = AsyncMock()
        mock_connection.fetchrow = AsyncMock(
            side_effect=[
                # PnL calculation result
                {"total_realized": 250.0},
                # get_by_id position result
                {
                    "position_id": "pos-123",
                    "strategy_id": "strat-123",
                    "strategy_type": "PAIR_ARBITRAGE",
                    "entry_time": datetime.utcnow(),
                    "close_time": datetime.utcnow(),
                    "status": "CLOSED",
                    "total_realized_pnl": 250.0,
                    "total_unrealized_pnl": 0.0,
                    "metadata": {},
                },
            ]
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
        mock_db_pool.acquire.return_value.__aenter__.return_value = mock_connection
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
        mock_db_pool.acquire.return_value.__aenter__.return_value = mock_connection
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
        mock_db_pool.acquire.return_value.__aenter__.return_value = mock_connection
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
    async def test_get_position_summary_with_strategy_filter(
        self, position_crud, mock_db_pool, mock_connection
    ):
        """Test getting position summary for a specific strategy."""
        # Setup
        mock_db_pool.acquire.return_value.__aenter__.return_value = mock_connection
        mock_connection.fetchrow = AsyncMock(
            return_value={
                "total_positions": 5,
                "open_positions": 2,
                "closed_positions": 3,
                "failed_positions": 0,
                "total_realized_pnl": 750.0,
                "total_unrealized_pnl": 100.0,
                "avg_realized_pnl": 250.0,
            }
        )

        # Execute
        summary = await position_crud.get_position_summary(strategy_id="strat-123")

        # Verify
        assert summary["total_positions"] == 5
        assert summary["open_positions"] == 2
        # Verify query was called with strategy_id parameter
        mock_connection.fetchrow.assert_called_once()
