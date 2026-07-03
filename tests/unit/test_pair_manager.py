"""Unit tests for PairManager.

Tests cover the encapsulated pair lifecycle state and persistence logic
that was extracted from PairsStrategy.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from src.domain import Position, PositionLeg
from src.pair_discovery.models import DiscoveredPair
from src.position_manager import BasePositionManager
from src.strategies.pair_manager import PairManager, _default_expiry

# ============================================================================
# Helpers
# ============================================================================


def create_discovered_pair(
    pair: tuple[str, str],
    expires_at: datetime | None = None,
) -> DiscoveredPair:
    """Create a DiscoveredPair for testing."""
    now = datetime.now(timezone.utc)
    return DiscoveredPair(
        pair=pair,
        correlation=0.85,
        adf_pvalue=0.02,
        half_life_hours=5.0,
        current_zscore=2.5,
        hedge_ratio=16.67,
        avg_spread=100.0,
        discovered_at=now,
        expires_at=expires_at or now + timedelta(days=15),
        lookback_days=30,
    )


def create_test_position(
    strategy_type: str, pair: tuple[str, str], entry_z_score: float
) -> Position:
    """Create a test position for a pair."""
    return Position(
        id="test-pos-1",
        strategy_type=strategy_type,
        status="OPEN",
        entry_time=datetime.now(timezone.utc) - timedelta(minutes=10),
        legs=[
            PositionLeg(
                id="leg1",
                symbol=pair[0],
                side="LONG",
                quantity=1.0,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            ),
            PositionLeg(
                id="leg2",
                symbol=pair[1],
                side="SHORT",
                quantity=16.67,
                entry_price=3000.0,
                expected_entry_price=3000.0,
            ),
        ],
        metadata={"entry_z_score": entry_z_score, "ratio": 16.67},
    )


@pytest.fixture
def mock_position_manager() -> BasePositionManager:
    """Mock position manager."""
    manager = AsyncMock(spec=BasePositionManager)
    manager.get_active_positions = AsyncMock(return_value=[])
    return manager


@pytest.fixture
def manager(mock_position_manager: BasePositionManager) -> PairManager:
    """PairManager with no DB pool."""
    return PairManager(
        strategy_name="pairs_strategy",
        position_manager=mock_position_manager,
        db_pool=None,
    )


# ============================================================================
# Basic state
# ============================================================================


def test_add_pair_initializes_state(manager: PairManager) -> None:
    """add_pair tracks the pair and initializes timing."""
    pair = ("BTCUSDT", "ETHUSDT")
    manager.add_pair(pair, expires_at=_default_expiry())

    assert manager.is_tracked(pair)
    assert manager.is_active(pair)
    assert pair in manager.pairs
    assert pair in manager._last_entry_time
    assert pair in manager._last_log_time


def test_is_active_false_when_expired(manager: PairManager) -> None:
    """is_active returns False for expired pairs."""
    pair = ("BTCUSDT", "ETHUSDT")
    manager.add_pair(pair, expires_at=datetime.now(timezone.utc) - timedelta(days=1))

    assert manager.is_tracked(pair)
    assert not manager.is_active(pair)


def test_active_and_expired_pair_properties(manager: PairManager) -> None:
    """active_pairs and expired_pairs reflect expiry state."""
    active = ("BTCUSDT", "ETHUSDT")
    expired = ("BTCUSDT", "BNBUSDT")
    manager.add_pair(active, expires_at=_default_expiry())
    manager.add_pair(expired, expires_at=datetime.now(timezone.utc) - timedelta(days=1))

    assert manager.active_pairs == [active]
    assert manager.expired_pairs == [expired]


def test_symbols_property(manager: PairManager) -> None:
    """symbols aggregates all symbols from tracked pairs."""
    manager.add_pair(("BTCUSDT", "ETHUSDT"), expires_at=_default_expiry())
    manager.add_pair(("ETHUSDT", "BNBUSDT"), expires_at=_default_expiry())

    assert manager.symbols == {"BTCUSDT", "ETHUSDT", "BNBUSDT"}


# ============================================================================
# Timing helpers
# ============================================================================


def test_record_entry_and_seconds_since_entry(manager: PairManager) -> None:
    """record_entry updates the last entry timestamp."""
    pair = ("BTCUSDT", "ETHUSDT")
    manager.add_pair(pair, expires_at=_default_expiry())

    # Timing is initialized to 0.0 so the elapsed time is effectively "a lot".
    assert manager.seconds_since_entry(pair) > 1000

    manager.record_entry(pair)
    assert manager.seconds_since_entry(pair) < 0.1


def test_should_log_and_record_log(manager: PairManager) -> None:
    """should_log respects the configured interval."""
    pair = ("BTCUSDT", "ETHUSDT")
    manager.add_pair(pair, expires_at=_default_expiry())

    assert manager.should_log(pair, "market")
    manager.record_log(pair, "market")
    assert not manager.should_log(pair, "market")


# ============================================================================
# Position matching
# ============================================================================


def test_position_matches_pair(manager: PairManager) -> None:
    """position_matches_pair compares position symbols to the pair."""
    position = create_test_position("pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5)

    assert manager.position_matches_pair(position, ("BTCUSDT", "ETHUSDT"))
    assert not manager.position_matches_pair(position, ("BTCUSDT", "BNBUSDT"))

    position.legs = position.legs[:1]
    assert not manager.position_matches_pair(position, ("BTCUSDT", "ETHUSDT"))


def test_find_pair_for_position(manager: PairManager) -> None:
    """find_pair_for_position returns the tracked pair matching the position."""
    pair = ("BTCUSDT", "ETHUSDT")
    manager.add_pair(pair, expires_at=_default_expiry())
    position = create_test_position("pairs_strategy", pair, 2.5)

    assert manager.find_pair_for_position(position) == pair


def test_find_pair_for_position_returns_none_when_untracked(
    manager: PairManager,
) -> None:
    """find_pair_for_position returns None when the pair is not tracked."""
    position = create_test_position("pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5)
    assert manager.find_pair_for_position(position) is None


# ============================================================================
# Lifecycle operations
# ============================================================================


@pytest.mark.asyncio
async def test_expire_pair_updates_expiry(manager: PairManager) -> None:
    """expire_pair sets expires_at to now."""
    pair = ("BTCUSDT", "ETHUSDT")
    manager.add_pair(pair, expires_at=_default_expiry())

    await manager.expire_pair(pair)

    assert not manager.is_active(pair)
    assert manager.get_expires_at(pair) is not None
    assert manager.get_expires_at(pair) <= datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_drop_pair_removes_state_and_db_row(
    manager: PairManager, mock_position_manager: BasePositionManager
) -> None:
    """drop_pair removes the pair from memory and deletes the DB row."""
    from src.data_operations.discovered_pairs import DiscoveredPairCRUD

    pair = ("BTCUSDT", "ETHUSDT")
    manager.add_pair(pair, expires_at=_default_expiry())
    manager.db_pool = AsyncMock()
    delete_spy = AsyncMock()
    DiscoveredPairCRUD.delete_pair = delete_spy

    await manager.drop_pair(pair)

    assert not manager.is_tracked(pair)
    delete_spy.assert_awaited_once_with("pairs_strategy", pair)


@pytest.mark.asyncio
async def test_cleanup_drops_expired_pair_without_positions(
    manager: PairManager, mock_position_manager: BasePositionManager
) -> None:
    """cleanup drops expired pairs that have no active positions."""
    pair = ("BTCUSDT", "ETHUSDT")
    manager.add_pair(pair, expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    dropped = await manager.cleanup()

    assert dropped == [pair]
    assert not manager.is_tracked(pair)


@pytest.mark.asyncio
async def test_cleanup_keeps_expired_pair_with_positions(
    manager: PairManager, mock_position_manager: BasePositionManager
) -> None:
    """cleanup keeps expired pairs that still have active positions."""
    pair = ("BTCUSDT", "ETHUSDT")
    manager.add_pair(pair, expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    open_pos = create_test_position("pairs_strategy", pair, 2.5)
    mock_position_manager.get_active_positions = AsyncMock(return_value=[open_pos])

    dropped = await manager.cleanup()

    assert dropped == []
    assert manager.is_tracked(pair)
    assert not manager.is_active(pair)


@pytest.mark.asyncio
async def test_register_discovered_pairs_persists_and_adds(
    manager: PairManager, mock_position_manager: BasePositionManager
) -> None:
    """register_discovered_pairs saves to DB and adds to tracked state."""
    from src.data_operations.discovered_pairs import DiscoveredPairCRUD

    manager.db_pool = AsyncMock()
    save_spy = AsyncMock()
    DiscoveredPairCRUD.save_pairs = save_spy
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    discovered = [create_discovered_pair(("SOLUSDT", "ADAUSDT"))]
    await manager.register_discovered_pairs(discovered)

    save_spy.assert_awaited_once_with("pairs_strategy", discovered)
    assert ("SOLUSDT", "ADAUSDT") in manager.pairs


@pytest.mark.asyncio
async def test_invalidate_pairs_expires_and_drops(
    manager: PairManager, mock_position_manager: BasePositionManager
) -> None:
    """invalidate_pairs expires pairs and cleans up safe ones."""
    from src.data_operations.discovered_pairs import DiscoveredPairCRUD

    pair = ("BTCUSDT", "ETHUSDT")
    manager.add_pair(pair, expires_at=_default_expiry())
    manager.db_pool = AsyncMock()
    invalidate_spy = AsyncMock()
    DiscoveredPairCRUD.invalidate_pair = invalidate_spy
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    dropped = await manager.invalidate_pairs([pair])

    invalidate_spy.assert_awaited_once_with("pairs_strategy", pair)
    assert dropped == [pair]
    assert not manager.is_tracked(pair)


@pytest.mark.asyncio
async def test_invalidate_pairs_for_symbols_expires_affected_pairs(
    manager: PairManager, mock_position_manager: BasePositionManager
) -> None:
    """invalidate_pairs_for_symbols expires pairs containing any symbol."""
    pair1 = ("BTCUSDT", "ETHUSDT")
    pair2 = ("SOLUSDT", "ADAUSDT")
    manager.add_pair(pair1, expires_at=_default_expiry())
    manager.add_pair(pair2, expires_at=_default_expiry())
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    dropped = await manager.invalidate_pairs_for_symbols({"BTCUSDT"})

    assert pair1 in dropped
    assert manager.is_tracked(pair2)


@pytest.mark.asyncio
async def test_bootstrap_skips_when_pairs_present(
    manager: PairManager, mock_position_manager: BasePositionManager
) -> None:
    """bootstrap is a no-op when the manager already tracks pairs."""
    manager.add_pair(("BTCUSDT", "ETHUSDT"), expires_at=_default_expiry())
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    await manager.bootstrap()

    assert manager.pairs == [("BTCUSDT", "ETHUSDT")]


@pytest.mark.asyncio
async def test_bootstrap_loads_position_pairs(
    manager: PairManager, mock_position_manager: BasePositionManager
) -> None:
    """bootstrap adds pairs backed by active positions with expired expiry."""
    pair = ("BTCUSDT", "ETHUSDT")
    open_pos = create_test_position("pairs_strategy", pair, 2.5)
    mock_position_manager.get_active_positions = AsyncMock(return_value=[open_pos])

    await manager.bootstrap()

    assert pair in manager.pairs
    assert not manager.is_active(pair)


# ============================================================================
# Metrics
# ============================================================================


def test_get_metrics(manager: PairManager) -> None:
    """get_metrics exposes pair state."""
    manager.add_pair(("BTCUSDT", "ETHUSDT"), expires_at=_default_expiry())

    metrics = manager.get_metrics()

    assert metrics["total_pairs"] == 1
    assert metrics["pairs"] == [("BTCUSDT", "ETHUSDT")]
    assert metrics["active_pairs"] == [("BTCUSDT", "ETHUSDT")]
    assert metrics["expired_pairs"] == []
