"""Unit tests for BasketService."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.basket_discovery.models import DiscoveredBasket
from src.domain import Position, PositionLeg
from src.position_manager import BasePositionManager
from src.services.basket_service import BasketService, _default_expiry
from tests.unit.trading_service_helpers import make_mock_event_bus_service

# ============================================================================
# Helpers
# ============================================================================


def create_discovered_basket(
    assets: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "BNBUSDT"),
    expires_at: datetime | None = None,
) -> DiscoveredBasket:
    """Create a DiscoveredBasket for testing."""
    now = datetime.now(timezone.utc)
    return DiscoveredBasket(
        assets=assets,
        cointegrating_vector=(1.0, -0.5, -0.5),
        spread_mean=0.0,
        spread_std=0.01,
        half_life_hours=5.0,
        trace_pvalue=0.03,
        correlation=0.85,
        discovered_at=now,
        expires_at=expires_at or now + timedelta(hours=48),
        lookback_days=30,
    )


def create_test_position(
    strategy_type: str, assets: tuple[str, ...]
) -> Position:
    """Create a test position for a basket."""
    return Position(
        id="test-basket-pos-1",
        strategy_type=strategy_type,
        status="OPEN",
        entry_time=datetime.now(timezone.utc) - timedelta(minutes=10),
        legs=[
            PositionLeg(
                id=f"leg{i}",
                symbol=symbol,
                side="LONG" if i == 0 else "SHORT",
                quantity=1.0,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            )
            for i, symbol in enumerate(assets)
        ],
        metadata={"basket_assets": list(assets)},
    )


@pytest.fixture
def mock_position_manager() -> BasePositionManager:
    """Mock position manager."""
    manager = AsyncMock(spec=BasePositionManager)
    manager.get_active_positions = AsyncMock(return_value=[])
    return manager


@pytest.fixture
def mock_strategy() -> MagicMock:
    strategy = MagicMock()
    strategy._armed = True
    strategy._sync_symbol_callbacks = MagicMock()
    return strategy


@pytest.fixture
def manager(
    mock_position_manager: BasePositionManager, mock_strategy: MagicMock
) -> BasketService:
    """BasketService with no DB pool."""
    return BasketService(
        strategy_name="basket_strategy",
        position_manager=mock_position_manager,
        event_bus_service=make_mock_event_bus_service(),
        strategy=mock_strategy,
        db_pool=None,
    )


# ============================================================================
# Basic state
# ============================================================================


def test_add_basket_initializes_state(manager: BasketService) -> None:
    """add_basket tracks the basket and initializes timing."""
    assets = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    manager.add_basket(assets, expires_at=_default_expiry())

    assert manager.is_tracked(assets)
    assert manager.is_active(assets)
    assert assets in manager._last_entry_time


def test_is_active_false_when_expired(manager: BasketService) -> None:
    """is_active returns False for expired baskets."""
    assets = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    expires_at = datetime.now(timezone.utc) - timedelta(days=1)
    manager.add_basket(assets, expires_at=expires_at)

    assert manager.is_tracked(assets)
    assert not manager.is_active(assets)


def test_symbols_property(manager: BasketService) -> None:
    """symbols aggregates all symbols from tracked baskets."""
    manager.add_basket(
        ("BTCUSDT", "ETHUSDT", "BNBUSDT"), expires_at=_default_expiry()
    )
    manager.add_basket(
        ("SOLUSDT", "ADAUSDT"), expires_at=_default_expiry()
    )

    assert manager.symbols == {
        "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "ADAUSDT"
    }


# ============================================================================
# Timing helpers
# ============================================================================


def test_record_entry_and_seconds_since_entry(manager: BasketService) -> None:
    """record_entry updates the last entry timestamp."""
    assets = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    manager.add_basket(assets, expires_at=_default_expiry())

    assert manager.seconds_since_entry(assets) > 1000

    manager.record_entry(assets)
    assert manager.seconds_since_entry(assets) < 0.1


def test_should_log_and_record_log(manager: BasketService) -> None:
    """should_log respects the configured interval."""
    assert manager.should_log("entry_eval")
    manager.record_log("entry_eval")
    assert not manager.should_log("entry_eval")


# ============================================================================
# Position matching
# ============================================================================


def test_position_matches_basket(manager: BasketService) -> None:
    """position_matches_basket compares position metadata to assets."""
    position = create_test_position(
        "basket_strategy", ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    )

    assert manager.position_matches_basket(
        position, ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    )
    assert not manager.position_matches_basket(
        position, ("SOLUSDT", "ADAUSDT")
    )

    # No basket_assets in metadata → no match
    position.metadata = {}
    assert not manager.position_matches_basket(
        position, ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    )


# ============================================================================
# Lifecycle operations
# ============================================================================


@pytest.mark.asyncio
async def test_expire_basket_updates_expiry(manager: BasketService) -> None:
    """expire_basket sets expires_at to now."""
    assets = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    manager.add_basket(assets, expires_at=_default_expiry())

    await manager.expire_basket(assets)

    assert not manager.is_active(assets)
    assert manager.get_expires_at(assets) is not None
    assert manager.get_expires_at(assets) <= datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_drop_basket_removes_state(
    manager: BasketService, mock_position_manager: BasePositionManager
) -> None:
    """drop_basket removes the basket from memory."""
    assets = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    manager.add_basket(assets, expires_at=_default_expiry())

    await manager.drop_basket(assets)

    assert not manager.is_tracked(assets)


@pytest.mark.asyncio
async def test_cleanup_drops_expired_basket_without_positions(
    manager: BasketService, mock_position_manager: BasePositionManager
) -> None:
    """cleanup drops expired baskets that have no active positions."""
    assets = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    expires_at = datetime.now(timezone.utc) - timedelta(days=1)
    manager.add_basket(assets, expires_at=expires_at)
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    dropped = await manager.cleanup()

    assert dropped == [assets]
    assert not manager.is_tracked(assets)


@pytest.mark.asyncio
async def test_cleanup_keeps_expired_basket_with_positions(
    manager: BasketService, mock_position_manager: BasePositionManager
) -> None:
    """cleanup keeps expired baskets that still have active positions."""
    assets = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    expires_at = datetime.now(timezone.utc) - timedelta(days=1)
    manager.add_basket(assets, expires_at=expires_at)
    open_pos = create_test_position("basket_strategy", assets)
    mock_position_manager.get_active_positions = AsyncMock(return_value=[open_pos])

    dropped = await manager.cleanup()

    assert dropped == []
    assert manager.is_tracked(assets)
    assert not manager.is_active(assets)


@pytest.mark.asyncio
async def test_register_discovered_baskets_adds_to_tracked(
    manager: BasketService, mock_position_manager: BasePositionManager
) -> None:
    """register_discovered_baskets saves and adds to tracked state."""
    discovered = [create_discovered_basket(("SOLUSDT", "ADAUSDT", "DOGEUSDT"))]
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    await manager.register_discovered_baskets(discovered)

    assert ("SOLUSDT", "ADAUSDT", "DOGEUSDT") in manager._baskets
    assert len(manager.baskets) == 1


@pytest.mark.asyncio
async def test_invalidate_baskets_expires_and_drops(
    manager: BasketService, mock_position_manager: BasePositionManager
) -> None:
    """invalidate_baskets expires baskets and cleans up safe ones."""
    assets = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    manager.add_basket(assets, expires_at=_default_expiry())
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    dropped = await manager.invalidate_baskets([assets])

    assert dropped == [assets]
    assert not manager.is_tracked(assets)


@pytest.mark.asyncio
async def test_invalidate_baskets_for_symbols_expires_affected(
    manager: BasketService, mock_position_manager: BasePositionManager
) -> None:
    """invalidate_baskets_for_symbols expires baskets containing any symbol."""
    b1 = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    b2 = ("SOLUSDT", "ADAUSDT", "DOGEUSDT")
    manager.add_basket(b1, expires_at=_default_expiry())
    manager.add_basket(b2, expires_at=_default_expiry())
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    dropped = await manager.invalidate_baskets_for_symbols({"BTCUSDT"})

    assert b1 in dropped
    assert manager.is_tracked(b2)


@pytest.mark.asyncio
async def test_bootstrap_skips_when_baskets_present(
    manager: BasketService, mock_position_manager: BasePositionManager
) -> None:
    """bootstrap is a no-op when the manager already tracks baskets."""
    manager.add_basket(("BTCUSDT", "ETHUSDT", "BNBUSDT"), expires_at=_default_expiry())
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    await manager.bootstrap()

    key = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    assert manager._baskets == {key: manager._baskets[key]}


@pytest.mark.asyncio
async def test_bootstrap_loads_position_baskets(
    manager: BasketService, mock_position_manager: BasePositionManager
) -> None:
    """bootstrap adds baskets backed by active positions with expired expiry."""
    assets = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    open_pos = create_test_position("basket_strategy", assets)
    mock_position_manager.get_active_positions = AsyncMock(return_value=[open_pos])

    await manager.bootstrap()

    assert assets in manager._baskets
    assert not manager.is_active(assets)


# ============================================================================
# Metrics
# ============================================================================


def test_get_metrics(manager: BasketService) -> None:
    """get_metrics exposes basket state."""
    manager.add_basket(("BTCUSDT", "ETHUSDT", "BNBUSDT"), expires_at=_default_expiry())

    metrics = manager.get_metrics()

    assert metrics["total_baskets"] == 1
    assert len(metrics["basket_assets"]) == 1
    assert metrics["basket_assets"][0] == ["BTCUSDT", "ETHUSDT", "BNBUSDT"]
