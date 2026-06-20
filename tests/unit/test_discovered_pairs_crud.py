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
    async def test_delete_expired_pairs(self, discovered_pair_crud, mock_connection):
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


class TestInvalidatePair:
    """T-037 / ADR-013 D3: `invalidate_pair` is the soft-delete path.

    The bot calls this method (NOT `delete_pair`) when the operator
    presses the `🚫 Invalidate` button. The method sets
    `expires_at = now()` so the row falls out of `get_active_pairs`
    immediately. The row stays in the table until the next
    auto-discovery `save_pairs` cycle wipes it.
    """

    @pytest.mark.asyncio
    async def test_invalidate_pair_sets_expires_at_to_now(
        self, discovered_pair_crud, mock_connection
    ):
        """The UPDATE must set `expires_at = $1` where $1 is a
        timezone-aware now() value (matches the existing
        `expires_at` semantics in `get_active_pairs`)."""
        mock_connection.execute = AsyncMock(return_value="UPDATE 1")

        before = datetime.now(timezone.utc)
        count = await discovered_pair_crud.invalidate_pair(
            "pairs_strategy", ("BTCUSDT", "ETHUSDT")
        )
        after = datetime.now(timezone.utc)

        assert count == 1

        call_args = mock_connection.execute.call_args
        # UPDATE statement
        assert "UPDATE discovered_pairs" in call_args.args[0]
        assert "SET expires_at = $1" in call_args.args[0]
        # positional args: (now, strategy_type, pair[0], pair[1])
        assert call_args.args[2] == "pairs_strategy"
        assert call_args.args[3] == "BTCUSDT"
        assert call_args.args[4] == "ETHUSDT"
        # The expires_at value is between before/after (i.e. "now")
        ts = call_args.args[1]
        assert isinstance(ts, datetime)
        assert ts.tzinfo is not None
        assert before <= ts <= after

    @pytest.mark.asyncio
    async def test_invalidate_pair_matches_both_symbol_orderings(
        self, discovered_pair_crud, mock_connection
    ):
        """The query must match the pair in either symbol ordering,
        so the caller does not need to know how the pair was stored
        in the DB (mirrors `delete_pair` semantics)."""
        mock_connection.execute = AsyncMock(return_value="UPDATE 1")

        await discovered_pair_crud.invalidate_pair(
            "pairs_strategy", ("BTCUSDT", "ETHUSDT")
        )
        call_args = mock_connection.execute.call_args
        # (symbol_1, symbol_2) = ($3, $4) OR (symbol_1, symbol_2) = ($4, $3)
        assert "(symbol_1 = $3 AND symbol_2 = $4)" in call_args.args[0]
        assert "(symbol_1 = $4 AND symbol_2 = $3)" in call_args.args[0]

    @pytest.mark.asyncio
    async def test_invalidate_pair_no_op_when_pair_missing(
        self, discovered_pair_crud, mock_connection
    ):
        """If the pair is not in the DB, the UPDATE returns 0 rows.
        No error is raised; the operator's invalidate button just
        sees a no-op (the row is already invalidated or never
        existed)."""
        mock_connection.execute = AsyncMock(return_value="UPDATE 0")

        count = await discovered_pair_crud.invalidate_pair(
            "pairs_strategy", ("BTCUSDT", "ETHUSDT")
        )
        assert count == 0

    @pytest.mark.asyncio
    async def test_invalidate_pair_filters_by_strategy_type(
        self, discovered_pair_crud, mock_connection
    ):
        """The UPDATE must filter on `strategy_type = $2` so a
        `pairs_strategy` invalidation does not affect a
        `multivariant_strategy` row with the same symbols."""
        mock_connection.execute = AsyncMock(return_value="UPDATE 1")

        await discovered_pair_crud.invalidate_pair(
            "pairs_strategy", ("BTCUSDT", "ETHUSDT")
        )
        call_args = mock_connection.execute.call_args
        assert "strategy_type = $2" in call_args.args[0]
        assert call_args.args[2] == "pairs_strategy"

    @pytest.mark.asyncio
    async def test_invalidate_pair_uses_ordering_tolerance(
        self, discovered_pair_crud, mock_connection
    ):
        """Calling with (X, Y) and (Y, X) should both target the
        same row (the UPDATE filter is order-tolerant)."""
        mock_connection.execute = AsyncMock(return_value="UPDATE 1")

        await discovered_pair_crud.invalidate_pair(
            "pairs_strategy", ("ETHUSDT", "BTCUSDT")
        )
        call_args = mock_connection.execute.call_args
        # The pair tuple is passed in reversed order; the query must
        # still match because the OR clause covers both orderings.
        assert call_args.args[3] == "ETHUSDT"
        assert call_args.args[4] == "BTCUSDT"
