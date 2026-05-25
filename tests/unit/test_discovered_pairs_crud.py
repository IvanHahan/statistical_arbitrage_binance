"""Unit tests for DiscoveredPair CRUD operations."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.data_operations.discovered_pairs import DiscoveredPairCRUD
from src.pair_discovery.models import DiscoveredPair


class AsyncContextMock:
    """Helper to create proper async context manager mock."""

    def __init__(self, return_value):
        self.return_value = return_value

    async def __aenter__(self):
        return self.return_value

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass


@pytest.fixture
def mock_connection():
    """Mock database connection."""
    conn = AsyncMock()
    conn.transaction = MagicMock()
    conn.transaction.return_value.__aenter__ = AsyncMock()
    conn.transaction.return_value.__aexit__ = AsyncMock()
    return conn


@pytest.fixture
def mock_db_pool(mock_connection):
    """Mock DatabasePool for testing."""
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=AsyncContextMock(mock_connection))
    return pool


@pytest.fixture
def discovered_pair_crud(mock_db_pool):
    """DiscoveredPairCRUD instance with mocked pool."""
    return DiscoveredPairCRUD(mock_db_pool)


@pytest.fixture
def sample_pairs():
    """Sample discovered pairs for testing."""
    now = datetime.now(timezone.utc)
    return [
        DiscoveredPair(
            pair=("BTCUSDT", "ETHUSDT"),
            correlation=0.85,
            adf_pvalue=0.02,
            half_life_hours=24.0,
            current_zscore=2.5,
            hedge_ratio=0.15,
            avg_spread=100.0,
            discovered_at=now,
            expires_at=now + timedelta(days=7),
            lookback_days=30,
            auto_selected=True,
        ),
        DiscoveredPair(
            pair=("SOLUSDT", "ADAUSDT"),
            correlation=0.78,
            adf_pvalue=0.03,
            half_life_hours=36.0,
            current_zscore=-1.8,
            hedge_ratio=2.5,
            avg_spread=50.0,
            discovered_at=now,
            expires_at=now + timedelta(days=7),
            lookback_days=30,
            auto_selected=False,
        ),
    ]


class TestDiscoveredPairCRUD:
    """Test suite for DiscoveredPairCRUD operations."""

    @pytest.mark.asyncio
    async def test_save_pairs(
        self, discovered_pair_crud, mock_connection, sample_pairs
    ):
        """Test saving discovered pairs replaces existing ones."""
        mock_connection.execute = AsyncMock()

        await discovered_pair_crud.save_pairs("pairs_strategy", sample_pairs)

        # Verify delete + 2 inserts
        assert mock_connection.execute.call_count == 3

        # Verify first call is DELETE
        first_call = mock_connection.execute.call_args_list[0]
        assert "DELETE" in first_call.args[0]
        assert first_call.args[1] == "pairs_strategy"

    @pytest.mark.asyncio
    async def test_get_active_pairs(
        self, discovered_pair_crud, mock_connection, sample_pairs
    ):
        """Test retrieving non-expired discovered pairs."""
        now = datetime.now(timezone.utc)
        mock_connection.fetch = AsyncMock(
            return_value=[
                {
                    "symbol_1": "BTCUSDT",
                    "symbol_2": "ETHUSDT",
                    "correlation": 0.85,
                    "adf_pvalue": 0.02,
                    "half_life_hours": 24.0,
                    "current_zscore": 2.5,
                    "hedge_ratio": 0.15,
                    "avg_spread": 100.0,
                    "discovered_at": now,
                    "expires_at": now + timedelta(days=7),
                    "lookback_days": 30,
                    "auto_selected": True,
                },
            ]
        )

        result = await discovered_pair_crud.get_active_pairs(
            strategy_type="pairs_strategy"
        )

        assert len(result) == 1
        assert result[0].pair == ("BTCUSDT", "ETHUSDT")
        assert result[0].correlation == 0.85
        assert result[0].auto_selected is True

        # Verify query filters by expiry and strategy
        call_args = mock_connection.fetch.call_args
        assert "expires_at > $1" in call_args.args[0]
        assert "strategy_type = $2" in call_args.args[0]
        assert call_args.args[2] == "pairs_strategy"

    @pytest.mark.asyncio
    async def test_get_active_pairs_without_strategy_filter(
        self, discovered_pair_crud, mock_connection
    ):
        """Test retrieving all non-expired pairs without strategy filter."""
        mock_connection.fetch = AsyncMock(return_value=[])

        result = await discovered_pair_crud.get_active_pairs()

        assert len(result) == 0
        call_args = mock_connection.fetch.call_args
        assert "expires_at > $1" in call_args.args[0]
        assert "strategy_type" not in call_args.args[0]

    @pytest.mark.asyncio
    async def test_delete_expired_pairs(
        self, discovered_pair_crud, mock_connection
    ):
        """Test deleting expired discovered pairs."""
        mock_connection.execute = AsyncMock(return_value="DELETE 3")

        count = await discovered_pair_crud.delete_expired_pairs()

        assert count == 3
        call_args = mock_connection.execute.call_args
        assert "DELETE FROM discovered_pairs" in call_args.args[0]
        assert "expires_at <= $1" in call_args.args[0]

    @pytest.mark.asyncio
    async def test_delete_expired_pairs_none_deleted(
        self, discovered_pair_crud, mock_connection
    ):
        """Test deleting when no pairs are expired."""
        mock_connection.execute = AsyncMock(return_value="DELETE 0")

        count = await discovered_pair_crud.delete_expired_pairs()

        assert count == 0
