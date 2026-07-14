"""Unit tests for PositionManagerService."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.domain import ExecutionResult, Order, Position, PositionLeg, Signal, TradeLeg


@pytest.fixture
def mock_db_pool():
    """Create a mock database pool."""
    return MagicMock()


@pytest.fixture
def mock_redis_client():
    """Create a mock Redis client."""
    client = MagicMock()
    client.is_connected = True
    client.client = MagicMock()
    client.set = AsyncMock(return_value=True)
    client.get = AsyncMock(return_value=None)
    client.client.delete = AsyncMock()
    return client


@pytest.fixture
def mock_position_crud():
    """Create a mock PositionCRUD."""
    return MagicMock()


@pytest.fixture
def hybrid_manager(mock_db_pool, mock_redis_client, mock_position_crud):
    """Create a PositionManagerService with mocked dependencies."""
    from src.services.postgres_service import PostgresService
    from src.services.redis_service import RedisService
    from src.services.position_manager_service import (
        PositionManagerConfig,
        PositionManagerService,
    )

    with patch(
        "src.services.position_manager_service.PositionCRUD",
        return_value=mock_position_crud,
    ):
        manager = PositionManagerService(
            PositionManagerConfig(commission_rate=0.0002),
            PostgresService(mock_db_pool),
            RedisService(mock_redis_client),
        )
        manager.position_crud = mock_position_crud
    return manager


class TestPositionManagerService:
    """Test suite for PositionManagerService."""

    @pytest.mark.asyncio
    async def test_persist_position_update_writes_to_redis_not_db(
        self, hybrid_manager, mock_redis_client, mock_position_crud
    ):
        """Test that _persist_position_update writes to Redis, not database."""
        # Arrange
        position = Position(
            id="pos-123",
            strategy_type="test",
            status="OPEN",
            legs=[
                PositionLeg(
                    id="leg-1",
                    symbol="BTCUSDT",
                    side="LONG",
                    entry_price=50000.0,
                    expected_entry_price=50000.0,
                    quantity=0.1,
                    unrealized_pnl=100.0,
                    expected_pnl=95.0,
                )
            ],
            total_unrealized_pnl=100.0,
            total_expected_pnl=95.0,
        )

        # Act
        await hybrid_manager._persist_position_update(position)

        # Assert: Redis was called
        assert mock_redis_client.set.called

        # Assert: Database was NOT called for PnL update
        mock_position_crud.update_pnl.assert_not_called()

    @pytest.mark.asyncio
    async def test_store_pnl_in_redis_stores_correct_data(
        self, hybrid_manager, mock_redis_client
    ):
        """Test that PnL data is stored correctly in Redis."""
        # Arrange
        position = Position(
            id="pos-123",
            strategy_type="test",
            status="OPEN",
            legs=[
                PositionLeg(
                    id="leg-1",
                    symbol="BTCUSDT",
                    side="LONG",
                    entry_price=50000.0,
                    expected_entry_price=50000.0,
                    quantity=0.1,
                    unrealized_pnl=100.0,
                    expected_pnl=95.0,
                )
            ],
            total_unrealized_pnl=100.0,
            total_expected_pnl=95.0,
        )

        # Act
        await hybrid_manager._store_pnl_in_redis(position)

        # Assert: Position-level PnL was stored
        position_key = f"position:pnl:{position.id}"
        calls = [call for call in mock_redis_client.set.call_args_list]

        # Find the position-level call
        position_call = next((c for c in calls if c[0][0] == position_key), None)
        assert position_call is not None

        stored_data = json.loads(position_call[0][1])
        assert stored_data["total_unrealized_pnl"] == 100.0
        assert stored_data["total_expected_pnl"] == 95.0

    @pytest.mark.asyncio
    async def test_load_pnl_from_redis_merges_data(
        self, hybrid_manager, mock_redis_client
    ):
        """Test that PnL data from Redis is merged into position."""
        # Arrange
        position = Position(
            id="pos-123",
            strategy_type="test",
            status="OPEN",
            legs=[
                PositionLeg(
                    id="leg-1",
                    symbol="BTCUSDT",
                    side="LONG",
                    entry_price=50000.0,
                    expected_entry_price=50000.0,
                    quantity=0.1,
                    unrealized_pnl=0.0,  # Original value
                    expected_pnl=0.0,
                )
            ],
            total_unrealized_pnl=0.0,
            total_expected_pnl=0.0,
        )

        # Setup Redis mock to return PnL data
        mock_redis_client.get = AsyncMock(
            side_effect=[
                json.dumps(
                    {"total_unrealized_pnl": 150.0, "total_expected_pnl": 140.0}
                ),
                json.dumps({"unrealized_pnl": 150.0, "expected_pnl": 140.0}),
            ]
        )

        # Act
        result = await hybrid_manager._load_pnl_from_redis(position)

        # Assert: PnL values were updated from Redis
        assert result.total_unrealized_pnl == 150.0
        assert result.total_expected_pnl == 140.0
        assert result.legs[0].unrealized_pnl == 150.0
        assert result.legs[0].expected_pnl == 140.0

    @pytest.mark.asyncio
    async def test_close_position_persists_to_db_and_cleans_redis(
        self, hybrid_manager, mock_redis_client, mock_position_crud
    ):
        """Test that close_position persists to DB and cleans up Redis."""
        # Arrange
        open_position = Position(
            id="pos-123",
            strategy_type="test",
            status="OPEN",
            legs=[
                PositionLeg(
                    id="leg-1",
                    symbol="BTCUSDT",
                    side="LONG",
                    entry_price=50000.0,
                    expected_entry_price=50000.0,
                    quantity=0.1,
                    unrealized_pnl=0.0,
                )
            ],
            total_unrealized_pnl=0.0,
        )

        closed_position = Position(
            id="pos-123",
            strategy_type="test",
            status="CLOSED",
            legs=[
                PositionLeg(
                    id="leg-1",
                    symbol="BTCUSDT",
                    side="LONG",
                    entry_price=50000.0,
                    expected_entry_price=50000.0,
                    quantity=0.1,
                    realized_pnl=200.0,
                )
            ],
            total_realized_pnl=200.0,
            metadata={"reason": "test"},
        )

        mock_position_crud.get_by_id = AsyncMock(return_value=open_position)
        mock_position_crud.update_pnl = AsyncMock()
        mock_position_crud.close_position = AsyncMock(return_value=closed_position)

        # Act
        result = await hybrid_manager.close_position(
            position_id="pos-123",
            exit_prices={"leg-1": 52000.0},
            status="CLOSED",
            reason="test",
        )

        # Assert: DB update_pnl was called before closing
        mock_position_crud.update_pnl.assert_called_once()

        # Assert: DB close was called
        mock_position_crud.close_position.assert_called_once()

        # Assert: Redis cleanup was called
        assert mock_redis_client.client.delete.called

        # Assert: Result is returned
        assert result.status == "CLOSED"
        assert result.total_realized_pnl == 200.0

    @pytest.mark.asyncio
    async def test_create_position_persists_to_db(
        self, hybrid_manager, mock_redis_client, mock_position_crud
    ):
        """Test that create_position persists to database."""
        # Arrange
        signal = Signal(
            id="sig-123",
            strategy="test",
            signal_type="OPEN",
            legs=[TradeLeg(id="leg-1", symbol="BTCUSDT", side="BUY", price=50000.0)],
            confidence=0.9,
        )

        execution_result = ExecutionResult(
            signal_id="sig-123",
            success=True,
            orders=[
                Order(
                    symbol="BTCUSDT",
                    side="BUY",
                    order_type="market",
                    avg_price=50000.0,
                    filled_qty=0.1,
                    status="FILLED",
                )
            ],
            total_latency_ms=100,
        )

        created_position = Position(
            id="sig-123",
            strategy_type="test",
            status="OPEN",
            legs=[
                PositionLeg(
                    id="leg-1",
                    symbol="BTCUSDT",
                    side="LONG",
                    entry_price=50000.0,
                    expected_entry_price=50000.0,
                    quantity=0.1,
                )
            ],
        )
        mock_position_crud.create = AsyncMock(return_value=created_position)

        # Act
        await hybrid_manager.create_position(signal, execution_result)

        # Assert: DB create was called
        mock_position_crud.create.assert_called_once()

        # Assert: Redis PnL initialization was called
        assert mock_redis_client.set.called

        # Assert: Position is cached
        assert "sig-123" in hybrid_manager._positions_cache

    def test_redis_key_generation(self, hybrid_manager):
        assert hybrid_manager._position_pnl_key("pos-123") == "position:pnl:pos-123"
        assert hybrid_manager._leg_pnl_key("leg-456") == "position:leg:pnl:leg-456"

    @pytest.mark.asyncio
    async def test_create_position_refuses_zero_entry_price(
        self, hybrid_manager, mock_position_crud
    ):
        """T-032: create_position refuses entry_price=0.

        The defensive guard prevents ghost positions (entry_price=0) from
        poisoning all downstream PnL calculations. The exchange returned
        avg_price=0 in place_order/fetch_order; the order is still flagged
        as filled (success=True), but we refuse to track it.
        """
        signal = Signal(
            id="sig-bad",
            strategy="test",
            signal_type="OPEN",
            legs=[TradeLeg(id="leg-bad-1", symbol="ILVUSDT", side="BUY", price=3.26)],
            confidence=0.9,
        )

        execution_result = ExecutionResult(
            signal_id="sig-bad",
            success=True,
            orders=[
                Order(
                    symbol="ILVUSDT",
                    side="BUY",
                    order_type="market",
                    avg_price=0.0,
                    filled_qty=92.0,
                    status="FILLED",
                )
            ],
            total_latency_ms=100,
        )

        result = await hybrid_manager.create_position(signal, execution_result)

        assert result is None
        mock_position_crud.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_create_position_persists_with_real_entry_price(
        self, hybrid_manager, mock_redis_client, mock_position_crud
    ):
        """T-032: create_position proceeds when entry_price is real."""
        signal = Signal(
            id="sig-good",
            strategy="test",
            signal_type="OPEN",
            legs=[TradeLeg(id="leg-good", symbol="BTCUSDT", side="BUY", price=50000.0)],
            confidence=0.9,
        )
        execution_result = ExecutionResult(
            signal_id="sig-good",
            success=True,
            orders=[
                Order(
                    symbol="BTCUSDT",
                    side="BUY",
                    order_type="market",
                    avg_price=50000.0,
                    filled_qty=0.1,
                    status="FILLED",
                )
            ],
            total_latency_ms=100,
        )
        created_position = Position(
            id="sig-good",
            strategy_type="test",
            status="OPEN",
            legs=[
                PositionLeg(
                    id="leg-good",
                    symbol="BTCUSDT",
                    side="LONG",
                    entry_price=50000.0,
                    expected_entry_price=50000.0,
                    quantity=0.1,
                )
            ],
        )
        mock_position_crud.create = AsyncMock(return_value=created_position)

        result = await hybrid_manager.create_position(signal, execution_result)

        assert result is not None
        assert result.id == "sig-good"
        mock_position_crud.create.assert_called_once()
