"""Unit tests for Runner._remove_obsolete_symbols.

Tests that the runner correctly cleans up symbols from the market collector
and risk manager when pairs are updated and old symbols are no longer needed.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.domain import Position, PositionLeg
from src.pair_discovery.models import DiscoveredPair
from src.strategies.pair_strategy import PairsStrategy, PairsStrategyConfig
from src.strategies.price_tracker import PriceTrackerConfig


def create_discovered_pair(pair: tuple[str, str]) -> DiscoveredPair:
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
        expires_at=now + timedelta(days=15),
        lookback_days=30,
    )


@pytest.fixture
def mock_runner():
    """Create a mock Runner with minimal setup for symbol cleanup tests."""
    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())

        # Mock market collector
        runner.market_collector = MagicMock()
        runner.market_collector.add_symbols = MagicMock()
        runner.market_collector.remove_symbols = MagicMock()

        # Mock risk manager
        runner.risk_manager = MagicMock()
        runner.risk_manager.add_symbols = MagicMock()
        runner.risk_manager.remove_symbols = MagicMock()

        # Mock position manager
        runner.position_manager = AsyncMock()

        # Mock discovered pair CRUD
        runner.discovered_pair_crud = AsyncMock()

        # Config with initial symbols
        runner.config = MagicMock()
        runner.config.market_collector = MagicMock()
        runner.config.market_collector.symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]

        # Mock strategy with pairs
        runner.strategies = {}

        return runner


@pytest.fixture
def mock_pairs_strategy():
    """Create a mock PairsStrategy with pair support."""
    strategy = MagicMock(spec=PairsStrategy)
    strategy.pairs = []
    return strategy


# ============================================================================
# Test: _remove_obsolete_symbols
# ============================================================================


@pytest.mark.asyncio
async def test_remove_obsolete_symbols_removes_unused(mock_runner):
    """Symbols not needed by any strategy or open position are removed."""
    mock_runner.strategies["pairs_strategy"] = mock_pairs_strategy
    mock_runner.strategies["pairs_strategy"].pairs = [("BTCUSDT", "ETHUSDT")]
    mock_runner.position_manager.get_all_active_positions = AsyncMock(return_value=[])

    await mock_runner._remove_obsolete_symbols()

    mock_runner.market_collector.remove_symbols.assert_called_once()
    removed = mock_runner.market_collector.remove_symbols.call_args[0][0]
    assert "SOLUSDT" in removed
    assert "BTCUSDT" not in removed
    assert "ETHUSDT" not in removed

    mock_runner.risk_manager.remove_symbols.assert_called_once_with(removed)
    assert set(mock_runner.config.market_collector.symbols) == {"BTCUSDT", "ETHUSDT"}


@pytest.mark.asyncio
async def test_remove_obsolete_symbols_keeps_open_position_symbols(mock_runner):
    """Symbols from open positions are preserved even if not in strategy pairs."""
    mock_runner.strategies["pairs_strategy"] = mock_pairs_strategy
    mock_runner.strategies["pairs_strategy"].pairs = [("BTCUSDT", "ETHUSDT")]

    # Open position on SOL/USDT — symbol must be kept even though pair is gone
    open_position = Position(
        id="pos-1",
        strategy_type="pairs_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id="leg1", symbol="SOLUSDT", side="LONG",
                entry_price=100.0, expected_entry_price=100.0, quantity=1.0,
            ),
        ],
    )
    mock_runner.position_manager.get_all_active_positions = AsyncMock(
        return_value=[open_position]
    )

    await mock_runner._remove_obsolete_symbols()

    # SOLUSDT must be kept because of open position
    mock_runner.market_collector.remove_symbols.assert_not_called()
    mock_runner.risk_manager.remove_symbols.assert_not_called()
    assert "SOLUSDT" in mock_runner.config.market_collector.symbols


@pytest.mark.asyncio
async def test_remove_obsolete_symbols_no_strategies(mock_runner):
    """When no strategies have pairs, all symbols from open positions are kept."""
    mock_runner.strategies = {}  # No strategies

    open_position = Position(
        id="pos-1",
        strategy_type="pairs_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id="leg1", symbol="BTCUSDT", side="LONG",
                entry_price=50000.0, expected_entry_price=50000.0, quantity=0.1,
            ),
        ],
    )
    mock_runner.position_manager.get_all_active_positions = AsyncMock(
        return_value=[open_position]
    )

    await mock_runner._remove_obsolete_symbols()

    # ETH and SOL should be removed, BTC kept for position
    removed = mock_runner.market_collector.remove_symbols.call_args[0][0]
    assert "ETHUSDT" in removed
    assert "SOLUSDT" in removed
    assert "BTCUSDT" not in removed


@pytest.mark.asyncio
async def test_remove_obsolete_symbols_multiple_strategies(mock_runner):
    """Symbols needed by ANY strategy are kept."""
    strategy_a = MagicMock(spec=PairsStrategy)
    strategy_a.pairs = [("BTCUSDT", "ETHUSDT")]

    strategy_b = MagicMock(spec=PairsStrategy)
    strategy_b.pairs = [("ETHUSDT", "ADAUSDT")]

    mock_runner.strategies = {"strategy_a": strategy_a, "strategy_b": strategy_b}
    mock_runner.position_manager.get_all_active_positions = AsyncMock(return_value=[])

    await mock_runner._remove_obsolete_symbols()

    removed = mock_runner.market_collector.remove_symbols.call_args[0][0]
    assert "SOLUSDT" in removed  # Only SOL is not needed
    assert "BTCUSDT" not in removed
    assert "ETHUSDT" not in removed
    assert "ADAUSDT" not in removed


@pytest.mark.asyncio
async def test_remove_obsolete_symbols_position_query_failure(mock_runner):
    """If position query fails, no symbols are removed (safe fallback)."""
    mock_runner.strategies["pairs_strategy"] = mock_pairs_strategy
    mock_runner.strategies["pairs_strategy"].pairs = [("BTCUSDT", "ETHUSDT")]
    mock_runner.position_manager.get_all_active_positions = AsyncMock(
        side_effect=Exception("DB error")
    )

    await mock_runner._remove_obsolete_symbols()

    # No removal should happen when we can't verify open positions
    mock_runner.market_collector.remove_symbols.assert_not_called()
    mock_runner.risk_manager.remove_symbols.assert_not_called()
    # Config unchanged
    assert mock_runner.config.market_collector.symbols == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]


@pytest.mark.asyncio
async def test_remove_obsolete_symbols_no_obsolete(mock_runner):
    """When all symbols are still needed, nothing is removed."""
    mock_runner.strategies["pairs_strategy"] = mock_pairs_strategy
    mock_runner.strategies["pairs_strategy"].pairs = [
        ("BTCUSDT", "ETHUSDT"),
        ("ETHUSDT", "SOLUSDT"),
    ]
    mock_runner.position_manager.get_all_active_positions = AsyncMock(return_value=[])

    await mock_runner._remove_obsolete_symbols()

    mock_runner.market_collector.remove_symbols.assert_not_called()
    mock_runner.risk_manager.remove_symbols.assert_not_called()


@pytest.mark.asyncio
async def test_remove_obsolete_symbols_retained_pair_symbols(mock_runner):
    """Symbols from retained pairs (open positions) are kept alongside new pairs."""
    mock_runner.strategies["pairs_strategy"] = mock_pairs_strategy
    # New pairs don't include SOL, but SOL is retained due to open position
    mock_runner.strategies["pairs_strategy"].pairs = [
        ("BTCUSDT", "ETHUSDT"),   # new pair
        ("SOLUSDT", "ADAUSDT"),   # retained pair (has open position)
    ]

    open_position = Position(
        id="pos-1",
        strategy_type="pairs_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id="leg1", symbol="SOLUSDT", side="LONG",
                entry_price=100.0, expected_entry_price=100.0, quantity=1.0,
            ),
            PositionLeg(
                id="leg2", symbol="ADAUSDT", side="SHORT",
                entry_price=0.5, expected_entry_price=0.5, quantity=100.0,
            ),
        ],
    )
    mock_runner.position_manager.get_all_active_positions = AsyncMock(
        return_value=[open_position]
    )

    await mock_runner._remove_obsolete_symbols()

    # Nothing to remove — all symbols are needed
    mock_runner.market_collector.remove_symbols.assert_not_called()


# ============================================================================
# Test: _sync_symbols_from_open_positions
# ============================================================================


@pytest.mark.asyncio
async def test_sync_symbols_reconstructs_pairs_from_open_positions(mock_runner):
    """Test open position pairs are restored to strategy on restart."""
    from src.domain import Position, PositionLeg
    from datetime import datetime, timezone

    # Strategy with no pairs (discovery mode, empty initial state)
    strategy = MagicMock(spec=PairsStrategy)
    strategy.pairs = []
    strategy.price_trackers = {}
    strategy.config = MagicMock()
    strategy.config.price_tracker = PriceTrackerConfig(lookback_period=10)
    strategy.config.stream_prefix = "market_data"
    strategy._last_entry_time = {}
    strategy.last_log_time = {}
    strategy.strategy_name = "pairs_strategy"
    mock_runner.strategies["pairs_strategy"] = strategy

    # Open position with XRP/DOGE — not in config symbols
    open_position = Position(
        id="pos-1",
        strategy_type="pairs_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id="leg1", symbol="XRPUSDT", side="LONG",
                entry_price=1.0, expected_entry_price=1.0, quantity=100.0,
            ),
            PositionLeg(
                id="leg2", symbol="DOGEUSDT", side="SHORT",
                entry_price=0.1, expected_entry_price=0.1, quantity=1000.0,
            ),
        ],
    )
    mock_runner.position_manager.get_active_symbols = AsyncMock(
        return_value=["XRPUSDT", "DOGEUSDT"]
    )
    mock_runner.position_manager.get_all_active_positions = AsyncMock(
        return_value=[open_position]
    )

    await mock_runner._sync_symbols_from_open_positions()

    # Symbols added to market collector and risk manager
    mock_runner.market_collector.add_symbols.assert_called_once_with(
        ["XRPUSDT", "DOGEUSDT"]
    )
    mock_runner.risk_manager.add_symbols.assert_called_once_with(
        ["XRPUSDT", "DOGEUSDT"]
    )

    # Pair reconstructed and added to strategy
    assert ("XRPUSDT", "DOGEUSDT") in strategy.pairs
    # Price trackers created
    assert "XRPUSDT" in strategy.price_trackers
    assert "DOGEUSDT" in strategy.price_trackers
    # Timing state initialized
    assert strategy._last_entry_time[("XRPUSDT", "DOGEUSDT")] == 0.0
    assert "market" in strategy.last_log_time[("XRPUSDT", "DOGEUSDT")]


@pytest.mark.asyncio
async def test_sync_symbols_skips_non_pair_strategies(mock_runner):
    """Test _sync_symbols_from_open_positions skips strategies without pairs."""
    from src.domain import Position, PositionLeg
    from datetime import datetime, timezone

    # Strategy without pairs attribute (e.g., trend strategy)
    trend_strategy = MagicMock()
    del trend_strategy.pairs  # Remove pairs attribute
    mock_runner.strategies["trend_strategy"] = trend_strategy

    # Use ADAUSDT which is NOT in config symbols
    open_position = Position(
        id="pos-1",
        strategy_type="trend_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id="leg1", symbol="ADAUSDT", side="LONG",
                entry_price=0.5, expected_entry_price=0.5, quantity=100.0,
            ),
        ],
    )
    mock_runner.position_manager.get_active_symbols = AsyncMock(
        return_value=["ADAUSDT"]
    )
    mock_runner.position_manager.get_all_active_positions = AsyncMock(
        return_value=[open_position]
    )

    # Should not crash
    await mock_runner._sync_symbols_from_open_positions()

    # Market collector still gets the symbol (even though strategy is skipped)
    mock_runner.market_collector.add_symbols.assert_called_once_with(["ADAUSDT"])


@pytest.mark.asyncio
async def test_sync_symbols_no_open_positions(mock_runner):
    """Test _sync_symbols_from_open_positions is a no-op with no open positions."""
    mock_runner.position_manager.get_active_symbols = AsyncMock(return_value=[])

    await mock_runner._sync_symbols_from_open_positions()

    mock_runner.market_collector.add_symbols.assert_not_called()
    mock_runner.risk_manager.add_symbols.assert_not_called()


@pytest.mark.asyncio
async def test_sync_symbols_existing_symbols_not_duplicated(mock_runner):
    """Test symbols already in config are not re-added."""
    from src.domain import Position, PositionLeg
    from datetime import datetime, timezone

    strategy = MagicMock(spec=PairsStrategy)
    strategy.pairs = []
    strategy.price_trackers = {}
    strategy.config = MagicMock()
    strategy.config.price_tracker = PriceTrackerConfig(lookback_period=10)
    strategy.config.stream_prefix = "market_data"
    strategy._last_entry_time = {}
    strategy.last_log_time = {}
    strategy.strategy_name = "pairs_strategy"
    mock_runner.strategies["pairs_strategy"] = strategy

    # BTCUSDT is already in config symbols, ADAUSDT is new
    open_position = Position(
        id="pos-1",
        strategy_type="pairs_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id="leg1", symbol="BTCUSDT", side="LONG",
                entry_price=50000.0, expected_entry_price=50000.0, quantity=0.1,
            ),
            PositionLeg(
                id="leg2", symbol="ADAUSDT", side="SHORT",
                entry_price=0.5, expected_entry_price=0.5, quantity=100.0,
            ),
        ],
    )
    mock_runner.position_manager.get_active_symbols = AsyncMock(
        return_value=["BTCUSDT", "ADAUSDT"]
    )
    mock_runner.position_manager.get_all_active_positions = AsyncMock(
        return_value=[open_position]
    )

    await mock_runner._sync_symbols_from_open_positions()

    # Only ADAUSDT is missing from config, so only ADAUSDT is added
    mock_runner.market_collector.add_symbols.assert_called_once_with(["ADAUSDT"])
    # But pair is still reconstructed
    assert ("BTCUSDT", "ADAUSDT") in strategy.pairs
