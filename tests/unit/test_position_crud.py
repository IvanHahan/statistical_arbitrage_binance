"""Unit tests for PositionCRUD (PG + Redis live-PnL layer)."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.data_operations.positions import PositionCRUD
from src.domain import Position, PositionLeg
from src.services.postgres_service import PostgresService
from src.services.redis_service import RedisService


@pytest.fixture
def mock_postgres_service():
    """Create a mock PostgresService."""
    return MagicMock(spec=PostgresService)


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
def mock_redis_service(mock_redis_client):
    """Create a mock RedisService wrapping the mock client."""
    service = MagicMock(spec=RedisService)
    service.client = mock_redis_client
    return service


@pytest.fixture
def position_crud(mock_postgres_service, mock_redis_service):
    """Create a PositionCRUD with mocked Redis and Postgres services."""
    return PositionCRUD(mock_postgres_service, mock_redis_service)


@pytest.fixture
def sample_position():
    """Return a sample open position for PnL tests."""
    return Position(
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


class TestPositionCRUDRedisPnl:
    """Tests for the Redis live-PnL layer."""

    @pytest.mark.asyncio
    async def test_store_pnl_writes_position_and_leg_data(
        self, position_crud, mock_redis_client, sample_position
    ):
        """store_pnl writes position-level and leg-level PnL to Redis."""
        await position_crud.store_pnl(sample_position)

        position_key = f"position:pnl:{sample_position.id}"
        leg_key = "position:leg:pnl:leg-1"

        keys = {call.args[0] for call in mock_redis_client.set.call_args_list}
        assert position_key in keys
        assert leg_key in keys

        position_call = next(
            c for c in mock_redis_client.set.call_args_list if c.args[0] == position_key
        )
        stored_data = json.loads(position_call.args[1])
        assert stored_data["total_unrealized_pnl"] == 100.0
        assert stored_data["total_expected_pnl"] == 95.0

    @pytest.mark.asyncio
    async def test_load_pnl_merges_redis_data(
        self, position_crud, mock_redis_client, sample_position
    ):
        """load_pnl merges PnL from Redis onto the position."""
        sample_position.total_unrealized_pnl = 0.0
        sample_position.total_expected_pnl = 0.0
        sample_position.legs[0].unrealized_pnl = 0.0
        sample_position.legs[0].expected_pnl = 0.0

        mock_redis_client.get = AsyncMock(
            side_effect=[
                json.dumps(
                    {"total_unrealized_pnl": 150.0, "total_expected_pnl": 140.0}
                ),
                json.dumps({"unrealized_pnl": 150.0, "expected_pnl": 140.0}),
            ]
        )

        result = await position_crud.load_pnl(sample_position)

        assert result.total_unrealized_pnl == 150.0
        assert result.total_expected_pnl == 140.0
        assert result.legs[0].unrealized_pnl == 150.0
        assert result.legs[0].expected_pnl == 140.0

    @pytest.mark.asyncio
    async def test_cleanup_pnl_deletes_redis_keys(
        self, position_crud, mock_redis_client, sample_position
    ):
        """cleanup_pnl deletes position and leg PnL keys from Redis."""
        await position_crud.cleanup_pnl(sample_position)

        deleted_keys = {
            call.args[0]
            for call in mock_redis_client.client.delete.call_args_list
        }
        assert "position:pnl:pos-123" in deleted_keys
        assert "position:leg:pnl:leg-1" in deleted_keys

    @pytest.mark.asyncio
    async def test_store_pnl_is_noop_without_redis(
        self, mock_postgres_service, sample_position
    ):
        """store_pnl does nothing when Redis is not provided."""
        crud = PositionCRUD(mock_postgres_service, None)
        await crud.store_pnl(sample_position)
        # No Redis client to call; should not raise.

    @pytest.mark.asyncio
    async def test_load_pnl_returns_position_when_redis_disconnected(
        self, position_crud, mock_redis_client, sample_position
    ):
        """load_pnl returns the PG position unchanged if Redis is down."""
        mock_redis_client.is_connected = False
        result = await position_crud.load_pnl(sample_position)
        assert result is sample_position


class TestPositionCRUDRedisKeyScheme:
    """Sanity checks for the Redis key scheme."""

    def test_position_pnl_key(self, position_crud):
        assert position_crud._position_pnl_key("pos-123") == "position:pnl:pos-123"

    def test_leg_pnl_key(self, position_crud):
        assert position_crud._leg_pnl_key("leg-456") == "position:leg:pnl:leg-456"


class TestPositionCRUDCloseLegs:
    """Closing a position must mark and reload legs as CLOSED."""

    def test_leg_from_row_reads_status(self):
        leg = PositionCRUD._leg_from_row(
            {
                "leg_id": "leg-1",
                "position_id": "pos-1",
                "symbol": "BTCUSDT",
                "side": "LONG",
                "status": "CLOSED",
                "entry_price": 1.0,
                "quantity": 1.0,
                "current_price": 0.0,
                "exit_price": 2.0,
                "realized_pnl": 1.0,
                "unrealized_pnl": 0.0,
                "expected_pnl": 1.0,
                "expected_exit_price": 2.0,
                "expected_entry_price": 1.0,
            }
        )
        assert leg.status == "CLOSED"

    @pytest.mark.asyncio
    async def test_close_position_marks_legs_closed(
        self, position_crud, mock_postgres_service
    ):
        conn = AsyncMock()
        conn.fetchrow = AsyncMock(return_value=None)
        conn.execute = AsyncMock()
        conn.transaction = MagicMock()
        conn.transaction.return_value.__aenter__ = AsyncMock(return_value=None)
        conn.transaction.return_value.__aexit__ = AsyncMock(return_value=None)

        cm = AsyncMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=None)
        mock_postgres_service.acquire = MagicMock(return_value=cm)

        closed_position = Position(
            id="pos-1",
            strategy_type="test",
            status="CLOSED",
            legs=[
                PositionLeg(
                    id="leg-1",
                    symbol="BTCUSDT",
                    side="LONG",
                    status="CLOSED",
                    entry_price=1.0,
                    expected_entry_price=1.0,
                    quantity=1.0,
                )
            ],
        )
        position_crud.get_by_id = AsyncMock(return_value=closed_position)

        result = await position_crud.close_position(
            position_id="pos-1",
            exit_prices={"leg-1": 2.0},
            status="CLOSED",
        )

        assert result is not None
        assert all(leg.status == "CLOSED" for leg in result.legs)
        execute_sql = " ".join(
            str(call.args[0]) for call in conn.execute.await_args_list
        )
        assert "UPDATE position_legs" in execute_sql
        assert "status = 'CLOSED'" in execute_sql
