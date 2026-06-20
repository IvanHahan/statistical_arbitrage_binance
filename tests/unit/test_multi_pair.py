"""Unit tests for multi-pair PairsStrategy behaviour."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from src.domain import Position, PositionLeg
from src.pair_discovery.models import DiscoveredPair
from src.position_manager import BasePositionManager
from src.strategies.pair_manager import PairState, _default_expiry
from src.strategies.pair_strategy import PairsStrategy, PairsStrategyConfig
from src.strategies.price_tracker import PriceTracker, PriceTrackerConfig
from src.streams.publisher import BasePublisher


@pytest.fixture
def multi_pair_config() -> PairsStrategyConfig:
    """Config with multiple pairs."""
    return PairsStrategyConfig(
        pair_source={"type": "discovered", "auto_select": True},
        price_tracker=PriceTrackerConfig(lookback_period=10),
        zscore_entry=2.0,
        zscore_exit=0.5,
        min_correlation=0.7,
    )


@pytest.fixture
def mock_position_manager() -> BasePositionManager:
    """Mock position manager."""
    manager = AsyncMock(spec=BasePositionManager)
    manager.get_active_positions = AsyncMock(return_value=[])
    return manager


@pytest.fixture
def mock_publisher() -> BasePublisher:
    """Mock publisher."""
    publisher = AsyncMock(spec=BasePublisher)
    publisher.publish = AsyncMock(return_value="test-entry-id")
    return publisher


def _setup_pairs(strategy: PairsStrategy, pairs: list[tuple[str, str]]) -> None:
    """Helper to populate pairs and price trackers for tests."""
    for pair in pairs:
        strategy._add_pair(pair, expires_at=_default_expiry())
        for symbol in pair:
            if symbol not in strategy.price_trackers:
                strategy.price_trackers[symbol] = PriceTracker(
                    strategy.config.price_tracker
                )


@pytest_asyncio.fixture
async def multi_pair_strategy(
    multi_pair_config, mock_position_manager, mock_publisher
) -> PairsStrategy:
    """Strategy with multiple pairs."""
    strategy = PairsStrategy(
        config=multi_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    _setup_pairs(
        strategy,
        [
            ("BTCUSDT", "ETHUSDT"),
            ("BTCUSDT", "BNBUSDT"),
            ("ETHUSDT", "BNBUSDT"),
        ],
    )
    return strategy


@pytest.mark.asyncio
async def test_multi_pair_initialization(multi_pair_strategy):
    """Test multiple pairs configuration."""
    assert len(multi_pair_strategy.pairs) == 3
    assert len(multi_pair_strategy.price_trackers) == 3
    assert "BTCUSDT" in multi_pair_strategy.price_trackers
    assert "ETHUSDT" in multi_pair_strategy.price_trackers
    assert "BNBUSDT" in multi_pair_strategy.price_trackers


@pytest.mark.asyncio
async def test_position_matches_pair(multi_pair_strategy):
    """Test position matching to specific pairs."""
    from src.domain import Position, PositionLeg

    position = Position(
        id="test-pos-1",
        strategy_type="pairs_strategy",
        status="OPEN",
        entry_time=datetime.now(timezone.utc) - timedelta(minutes=10),
        legs=[
            PositionLeg(
                id="leg1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=1.0,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            ),
            PositionLeg(
                id="leg2",
                symbol="ETHUSDT",
                side="SHORT",
                quantity=16.67,
                entry_price=3000.0,
                expected_entry_price=3000.0,
            ),
        ],
        metadata={"entry_z_score": 2.5, "ratio": 16.67},
    )

    assert multi_pair_strategy.pair_manager.position_matches_pair(
        position, ("BTCUSDT", "ETHUSDT")
    )
    assert not multi_pair_strategy.pair_manager.position_matches_pair(
        position, ("BTCUSDT", "BNBUSDT")
    )
    assert not multi_pair_strategy.pair_manager.position_matches_pair(
        position, ("ETHUSDT", "BNBUSDT")
    )


@pytest.mark.asyncio
async def test_on_discovered_pairs_replaces_pair_set(
    multi_pair_strategy, mock_position_manager, mock_publisher
):
    """Discovery event persists new pairs and updates in-memory set."""
    from src.data_operations.discovered_pairs import DiscoveredPairCRUD

    multi_pair_strategy.db_pool = AsyncMock()
    save_spy = AsyncMock()
    DiscoveredPairCRUD.save_pairs = save_spy
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    now = datetime.now(timezone.utc)
    discovered = [
        DiscoveredPair(
            pair=("SOLUSDT", "ADAUSDT"),
            correlation=0.85,
            adf_pvalue=0.02,
            half_life_hours=5.0,
            current_zscore=2.5,
            hedge_ratio=16.67,
            avg_spread=100.0,
            discovered_at=now,
            expires_at=now + timedelta(days=15),
            lookback_days=30,
        ),
    ]
    event = {
        "strategy_name": "pairs_strategy",
        "pairs": [dp.to_dict() for dp in discovered],
    }

    await multi_pair_strategy.on_discovered_pairs(event)

    save_spy.assert_awaited_once()
    assert ("SOLUSDT", "ADAUSDT") in multi_pair_strategy.pairs


@pytest.mark.asyncio
async def test_cleanup_pairs_partial_retention(
    multi_pair_strategy, mock_position_manager
):
    """Expired pairs with open positions are kept; others are dropped."""
    multi_pair_strategy.pair_manager._pairs[("BTCUSDT", "ETHUSDT")] = PairState(
        expires_at=datetime.now(timezone.utc) - timedelta(days=1)
    )
    multi_pair_strategy.pair_manager._pairs[("BTCUSDT", "BNBUSDT")] = PairState(
        expires_at=datetime.now(timezone.utc) - timedelta(days=1)
    )
    multi_pair_strategy.pair_manager._pairs[("ETHUSDT", "BNBUSDT")] = PairState(
        expires_at=_default_expiry()
    )

    open_pos = Position(
        id="pos-1",
        strategy_type="pairs_strategy",
        status="OPEN",
        entry_time=datetime.now(timezone.utc) - timedelta(minutes=10),
        legs=[
            PositionLeg(
                id="leg1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=1.0,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            ),
            PositionLeg(
                id="leg2",
                symbol="ETHUSDT",
                side="SHORT",
                quantity=16.67,
                entry_price=3000.0,
                expected_entry_price=3000.0,
            ),
        ],
    )
    mock_position_manager.get_active_positions = AsyncMock(return_value=[open_pos])

    dropped = await multi_pair_strategy.cleanup_pairs()

    assert ("BTCUSDT", "ETHUSDT") in multi_pair_strategy.pair_manager._pairs
    assert ("BTCUSDT", "BNBUSDT") not in multi_pair_strategy.pair_manager._pairs
    assert ("ETHUSDT", "BNBUSDT") in multi_pair_strategy.pair_manager._pairs
    assert dropped == [("BTCUSDT", "BNBUSDT")]


if __name__ == "__main__":
    asyncio.run(test_multi_pair_initialization())
