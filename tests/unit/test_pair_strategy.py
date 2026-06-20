"""Unit tests for PairsStrategy.

Tests cover:
- Configuration validation
- Multi-pair support
- Spread analysis (hedge ratio, z-score)
- Entry criteria (z-score, correlation, profitability)
- Exit criteria (mean reversion, symmetric exit)
- Position matching per pair
- Signal generation
- Edge cases (insufficient data, invalid prices)
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import numpy as np
import pytest
import pytest_asyncio

from src.domain import Candlestick, Position, PositionLeg, TickData
from src.pair_discovery.models import DiscoveredPair
from src.position_manager import BasePositionManager
from src.strategies.pair_strategy import (
    PairState,
    PairStatus,
    PairsStrategy,
    PairsStrategyConfig,
    SpreadAnalysis,
    _default_expiry,
)
from src.strategies.price_tracker import PriceTracker, PriceTrackerConfig
from src.streams.publisher import BasePublisher

# ============================================================================
# Helpers
# ============================================================================


def _setup_strategy_with_pairs(
    strategy: PairsStrategy, pairs: list[tuple[str, str]]
) -> None:
    """Manually set pairs and create price trackers for unit tests.

    Since pairs are no longer in config, tests must set them explicitly.
    """
    for pair in pairs:
        strategy._add_pair(pair, status=PairStatus.ACTIVE, expires_at=_default_expiry())
        for symbol in pair:
            if symbol not in strategy.price_trackers:
                strategy.price_trackers[symbol] = PriceTracker(
                    strategy.config.price_tracker
                )


# ============================================================================
# Fixtures: Configuration and Strategy
# ============================================================================


@pytest.fixture
def base_config() -> PairsStrategyConfig:
    """Base config with discovery mode (no hardcoded pairs)."""
    return PairsStrategyConfig(
        pair_source={"type": "discovered", "auto_select": True},
        price_tracker=PriceTrackerConfig(lookback_period=10),
        zscore_entry=2.0,
        zscore_exit=0.5,
        min_correlation=0.7,
    )


@pytest.fixture
def single_pair_config() -> PairsStrategyConfig:
    """Config with single pair for backward compatibility testing."""
    return PairsStrategyConfig(
        pair_source={"type": "discovered", "auto_select": True},
        price_tracker=PriceTrackerConfig(lookback_period=10),
        zscore_entry=2.0,
        zscore_exit=0.5,
        min_correlation=0.7,
    )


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


@pytest_asyncio.fixture
async def single_pair_strategy(
    single_pair_config, mock_position_manager, mock_publisher
) -> PairsStrategy:
    """Strategy with single pair."""
    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    _setup_strategy_with_pairs(strategy, [("BTCUSDT", "ETHUSDT")])
    return strategy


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
    _setup_strategy_with_pairs(
        strategy,
        [
            ("BTCUSDT", "ETHUSDT"),
            ("BTCUSDT", "BNBUSDT"),
            ("ETHUSDT", "BNBUSDT"),
        ],
    )
    return strategy


# ============================================================================
# Test: Configuration and Initialization
# ============================================================================


@pytest.mark.asyncio
async def test_single_pair_initialization(single_pair_strategy):
    """Test single pair setup."""
    assert len(single_pair_strategy.pairs) == 1
    assert single_pair_strategy.pairs[0] == ("BTCUSDT", "ETHUSDT")
    assert len(single_pair_strategy.price_trackers) == 2
    assert "BTCUSDT" in single_pair_strategy.price_trackers
    assert "ETHUSDT" in single_pair_strategy.price_trackers


@pytest.mark.asyncio
async def test_multi_pair_initialization(multi_pair_strategy):
    """Test multiple pairs setup."""
    assert len(multi_pair_strategy.pairs) == 3
    # Should have 3 unique symbols across 3 pairs
    assert len(multi_pair_strategy.price_trackers) == 3
    assert "BTCUSDT" in multi_pair_strategy.price_trackers
    assert "ETHUSDT" in multi_pair_strategy.price_trackers
    assert "BNBUSDT" in multi_pair_strategy.price_trackers


@pytest.mark.asyncio
async def test_entry_time_tracking_per_pair(multi_pair_strategy):
    """Test that entry timing is tracked per pair."""
    for pair in multi_pair_strategy.pairs:
        assert pair in multi_pair_strategy._last_entry_time
        assert multi_pair_strategy._last_entry_time[pair] == 0.0


@pytest.mark.asyncio
async def test_log_time_tracking_per_pair(multi_pair_strategy):
    """Test that log timing is tracked per pair."""
    for pair in multi_pair_strategy.pairs:
        assert pair in multi_pair_strategy.last_log_time
        assert "market" in multi_pair_strategy.last_log_time[pair]
        assert "insufficient_data" in multi_pair_strategy.last_log_time[pair]
        assert "exit_eval" in multi_pair_strategy.last_log_time[pair]
        assert "entry_eval" in multi_pair_strategy.last_log_time[pair]


# ============================================================================
# Test: Data Handling
# ============================================================================


def create_sample_candles(symbol: str, base_price: float, n: int) -> list[Candlestick]:
    """Create sample candlestick data."""
    candles = []
    now = datetime.now(timezone.utc)
    for i in range(n):
        timestamp_dt = now - timedelta(minutes=(n - i))
        ts = timestamp_dt.timestamp()
        candles.append(
            Candlestick(
                open_time=ts,
                close_time=ts,
                open=base_price,
                high=base_price * 1.01,
                low=base_price * 0.99,
                close=base_price,
                volume=1000.0,
                slow_ema=0.0,
                fast_ema=0.0,
            )
        )
    return candles


@pytest.mark.asyncio
async def test_load_historical_data(single_pair_strategy):
    """Test loading historical data into price trackers."""
    # Strategy has lookback_period=10, so it will only store 10 data points
    btc_candles = create_sample_candles("BTCUSDT", 50000.0, 20)
    eth_candles = create_sample_candles("ETHUSDT", 3000.0, 20)

    single_pair_strategy.load_historical_data(
        {"BTCUSDT": btc_candles, "ETHUSDT": eth_candles}
    )

    # Price tracker keeps only lookback_period (10) data points
    assert single_pair_strategy.price_trackers["BTCUSDT"].get_buffer_size() == 10
    assert single_pair_strategy.price_trackers["ETHUSDT"].get_buffer_size() == 10


@pytest.mark.asyncio
async def test_has_sufficient_data(single_pair_strategy):
    """Test sufficient data check per pair."""
    pair = single_pair_strategy.pairs[0]

    # Initially insufficient
    assert not single_pair_strategy._has_sufficient_data(pair)

    # Load historical data (fills up to lookback_period)
    btc_candles = create_sample_candles("BTCUSDT", 50000.0, 15)
    eth_candles = create_sample_candles("ETHUSDT", 3000.0, 15)
    single_pair_strategy.load_historical_data(
        {"BTCUSDT": btc_candles, "ETHUSDT": eth_candles}
    )

    # Still insufficient because we need current_ema (current period data)
    assert not single_pair_strategy._has_sufficient_data(pair)

    # Simulate adding a tick to create current period data
    now = datetime.now(timezone.utc)
    tick_btc = TickData(
        symbol="BTCUSDT",
        price=50100.0,
        volume=1.0,
        bid=50099.0,
        ask=50101.0,
        bid_volume=10.0,
        ask_volume=10.0,
        timestamp=int(now.timestamp() * 1000),
    )
    tick_eth = TickData(
        symbol="ETHUSDT",
        price=3005.0,
        volume=1.0,
        bid=3004.0,
        ask=3006.0,
        bid_volume=10.0,
        ask_volume=10.0,
        timestamp=int(now.timestamp() * 1000),
    )

    single_pair_strategy.price_trackers["BTCUSDT"].add_tick(tick_btc)
    single_pair_strategy.price_trackers["ETHUSDT"].add_tick(tick_eth)

    # Now should have sufficient data (historical + current)
    assert single_pair_strategy._has_sufficient_data(pair)


# ============================================================================
# Test: Spread Analysis
# ============================================================================


@pytest.mark.asyncio
async def test_calculate_hedge_ratio(single_pair_strategy):
    """Test hedge ratio calculation via linear regression."""
    prices1 = np.array([50000, 50100, 50200, 50300, 50400])
    prices2 = np.array([3000, 3010, 3020, 3030, 3040])

    ratio = single_pair_strategy._calculate_hedge_ratio(prices1, prices2)

    # Should be approximately 50000/3000 ≈ 16.67
    assert 16.0 < ratio < 17.5


@pytest.mark.asyncio
async def test_analyze_spread(single_pair_strategy):
    """Test spread analysis computation."""
    # Create correlated price series with some variation
    prices1 = np.array([50000, 50100, 50200, 50050, 50150], dtype=float)
    prices2 = np.array([3000, 3010, 3020, 3005, 3015], dtype=float)

    pair = single_pair_strategy.pairs[0]
    analysis = single_pair_strategy._analyze_spread(prices1, prices2, pair)

    assert isinstance(analysis, SpreadAnalysis)
    assert analysis.ratio > 0
    assert analysis.std_spread > 0
    assert -1.0 <= analysis.correlation <= 1.0
    assert len(analysis.spread_series) == len(prices1)


@pytest.mark.asyncio
async def test_spread_analysis_validation(single_pair_strategy):
    """Test spread analysis validates std_spread > 0."""
    # Create identical prices (zero spread)
    prices1 = np.array([50000] * 5)
    prices2 = np.array([3000] * 5)

    pair = single_pair_strategy.pairs[0]

    result = single_pair_strategy._analyze_spread(prices1, prices2, pair)
    assert result is None


# ============================================================================
# Test: Entry Logic
# ============================================================================


@pytest.mark.asyncio
async def test_should_open_position_zscore_threshold(single_pair_strategy):
    """Test entry requires z-score above threshold."""
    analysis = SpreadAnalysis(
        ratio=16.67,
        spread_series=np.array([0, 0, 0, 0, 0]),
        current_spread=0,
        mean_spread=0,
        std_spread=100,
        z_score=1.5,  # Below entry threshold of 2.0
        correlation=0.9,
    )

    pair = single_pair_strategy.pairs[0]
    signal = single_pair_strategy._should_open_position(
        analysis, 0, 50000.0, 3000.0, pair
    )

    assert signal is None  # Z-score not extreme enough


@pytest.mark.asyncio
async def test_should_open_position_positive_zscore(single_pair_strategy):
    """Test SHORT_PAIR signal when z-score is positive and high."""
    # Use very high z-score to ensure profitability check passes
    analysis = SpreadAnalysis(
        ratio=16.67,
        spread_series=np.array([0, 0, 0, 0, 500]),
        current_spread=500,
        mean_spread=0,
        std_spread=100,
        z_score=5.0,  # High z-score for profitable trade
        correlation=0.9,
    )

    pair = single_pair_strategy.pairs[0]
    signal = single_pair_strategy._should_open_position(
        analysis, 0, 50000.0, 3000.0, pair
    )

    assert signal == "SHORT_PAIR"


@pytest.mark.asyncio
async def test_should_open_position_negative_zscore(single_pair_strategy):
    """Test LONG_PAIR signal when z-score is negative and low."""
    # Use very low z-score to ensure profitability check passes
    analysis = SpreadAnalysis(
        ratio=16.67,
        spread_series=np.array([0, 0, 0, 0, -500]),
        current_spread=-500,
        mean_spread=0,
        std_spread=100,
        z_score=-5.0,  # High absolute z-score for profitable trade
        correlation=0.9,
    )

    pair = single_pair_strategy.pairs[0]
    signal = single_pair_strategy._should_open_position(
        analysis, 0, 50000.0, 3000.0, pair
    )

    assert signal == "LONG_PAIR"


@pytest.mark.asyncio
async def test_should_open_position_max_positions(single_pair_strategy):
    """Test entry blocked when max positions reached."""
    single_pair_strategy.max_positions_per_pair = 1

    analysis = SpreadAnalysis(
        ratio=16.67,
        spread_series=np.array([0, 0, 0, 0, 250]),
        current_spread=250,
        mean_spread=0,
        std_spread=100,
        z_score=2.5,
        correlation=0.9,
    )

    pair = single_pair_strategy.pairs[0]
    signal = single_pair_strategy._should_open_position(
        analysis, 1, 50000.0, 3000.0, pair  # Already 1 active position
    )

    assert signal is None


# ============================================================================
# Test: Exit Logic
# ============================================================================


def create_test_position(
    strategy_name: str, symbols: tuple[str, str], entry_z_score: float
) -> Position:
    """Create a test position."""
    now = datetime.now(timezone.utc)
    return Position(
        id="test-pos-1",
        strategy_type=strategy_name,
        entry_time=now - timedelta(minutes=10),
        status="OPEN",
        legs=[
            PositionLeg(
                id="leg1",
                symbol=symbols[0],
                side="LONG",
                quantity=1.0,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            ),
            PositionLeg(
                id="leg2",
                symbol=symbols[1],
                side="SHORT",
                quantity=16.67,
                entry_price=3000.0,
                expected_entry_price=3000.0,
            ),
        ],
        metadata={
            "ratio": 16.67,
            "mean_spread": 0.0,
            "std_spread": 100.0,
            "z_score": entry_z_score,
            "entry_z_score": entry_z_score,
        },
    )


@pytest.mark.asyncio
async def test_should_exit_mean_reversion(single_pair_strategy):
    """Test exit on mean reversion."""
    single_pair_strategy.symmetric_exit = False
    position = create_test_position("pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5)

    pair = single_pair_strategy.pairs[0]
    # Current prices give z-score of 0.3 (reverted to mean)
    exit_reason = single_pair_strategy._should_exit_position(
        50030.0, 3000.0, position, pair
    )

    assert exit_reason == "MEAN_REVERSION"


@pytest.mark.asyncio
async def test_should_exit_no_reversion(single_pair_strategy):
    """Test no exit when spread still extreme."""
    single_pair_strategy.symmetric_exit = False
    position = create_test_position("pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5)

    pair = single_pair_strategy.pairs[0]
    # Current prices still give high z-score
    exit_reason = single_pair_strategy._should_exit_position(
        50250.0, 3000.0, position, pair
    )

    assert exit_reason is None


@pytest.mark.asyncio
async def test_should_exit_symmetric(single_pair_strategy):
    """Test symmetric exit (wait for opposite extreme)."""
    single_pair_strategy.symmetric_exit = True
    position = create_test_position("pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5)

    pair = single_pair_strategy.pairs[0]

    # Mean reversion shouldn't exit in symmetric mode
    exit_reason = single_pair_strategy._should_exit_position(
        50030.0, 3000.0, position, pair
    )
    assert exit_reason is None

    # Full reversion to opposite extreme should exit
    exit_reason = single_pair_strategy._should_exit_position(
        49750.0, 3000.0, position, pair  # Z-score crosses to -2.5
    )
    assert exit_reason == "FULL_REVERSION"


@pytest.mark.asyncio
async def test_should_exit_missing_metadata_returns_none(single_pair_strategy, caplog):
    """Position missing required metadata keys should return None instead of crashing."""
    single_pair_strategy.symmetric_exit = False
    pair = single_pair_strategy.pairs[0]

    position = Position(
        id="bad-metadata-pos",
        strategy_type="pairs_strategy",
        entry_time=datetime.now(timezone.utc) - timedelta(minutes=10),
        status="OPEN",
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
        metadata={
            "reason": "ENTRY_SIGNAL LONG_PAIR"
        },  # Missing ratio, mean_spread, etc.
    )

    # Should return None, not raise KeyError
    exit_reason = single_pair_strategy._should_exit_position(
        50030.0, 3000.0, position, pair
    )
    assert exit_reason is None


@pytest.mark.asyncio
async def test_should_exit_partial_metadata_returns_none(single_pair_strategy):
    """Position with only some metadata keys should return None."""
    single_pair_strategy.symmetric_exit = False
    pair = single_pair_strategy.pairs[0]

    position = Position(
        id="partial-metadata-pos",
        strategy_type="pairs_strategy",
        entry_time=datetime.now(timezone.utc) - timedelta(minutes=10),
        status="OPEN",
        legs=[
            PositionLeg(
                id="leg1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=1.0,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            ),
        ],
        metadata={
            "ratio": 16.67,
            "mean_spread": 0.0,
            # Missing std_spread and entry_z_score
        },
    )

    exit_reason = single_pair_strategy._should_exit_position(
        50030.0, 3000.0, position, pair
    )
    assert exit_reason is None


# ============================================================================
# Test: Position Matching
# ============================================================================


@pytest.mark.asyncio
async def test_position_matches_pair(multi_pair_strategy):
    """Test position matching to specific pairs."""
    # Position with BTCUSDT/ETHUSDT
    position1 = create_test_position("pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5)

    assert multi_pair_strategy._position_matches_pair(position1, ("BTCUSDT", "ETHUSDT"))
    assert not multi_pair_strategy._position_matches_pair(
        position1, ("BTCUSDT", "BNBUSDT")
    )
    assert not multi_pair_strategy._position_matches_pair(
        position1, ("ETHUSDT", "BNBUSDT")
    )


# ============================================================================
# Test: Signal Generation
# ============================================================================


@pytest.mark.asyncio
async def test_open_position_signal(single_pair_strategy, mock_publisher):
    """Test signal generation when opening position."""
    pair = single_pair_strategy.pairs[0]

    await single_pair_strategy.open_position(
        signal_type="LONG_PAIR",
        ratio=16.67,
        price1=50000.0,
        price2=3000.0,
        confidence=0.85,
        pair=pair,
        metadata={"test": "data"},
    )

    # Verify publisher was called
    mock_publisher.publish.assert_called_once()
    args = mock_publisher.publish.call_args
    assert args[0][0] == "signals:pairs_strategy"


@pytest.mark.asyncio
async def test_close_position_signal(single_pair_strategy, mock_publisher):
    """Test signal generation when closing position."""
    position = create_test_position("pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5)
    pair = single_pair_strategy.pairs[0]

    await single_pair_strategy.close_position(
        position=position,
        price1=50100.0,
        price2=3005.0,
        pair=pair,
        reason="MEAN_REVERSION",
    )

    # Verify publisher was called
    mock_publisher.publish.assert_called_once()
    args = mock_publisher.publish.call_args
    assert args[0][0] == "signals:pairs_strategy"


# ============================================================================
# Test: Edge Cases
# ============================================================================


@pytest.mark.asyncio
async def test_invalid_prices_raise_error(single_pair_strategy):
    """Test that invalid prices (all negative or zero) are detected."""
    # Test with prices that would produce zero standard deviation
    prices1 = np.array([0.0, 0.0, 0.0, 0.0, 0.0])
    prices2 = np.array([0.0, 0.0, 0.0, 0.0, 0.0])

    pair = single_pair_strategy.pairs[0]

    # Zero std_spread returns None instead of raising
    result = single_pair_strategy._analyze_spread(prices1, prices2, pair)
    assert result is None


@pytest.mark.asyncio
async def test_calculate_confidence(single_pair_strategy):
    """Test confidence calculation."""
    analysis = SpreadAnalysis(
        ratio=16.67,
        spread_series=np.array([0, 0, 0, 0, 250]),
        current_spread=250,
        mean_spread=0,
        std_spread=100,
        z_score=2.5,
        correlation=0.85,
    )

    confidence = single_pair_strategy._calculate_confidence(analysis)

    assert 0.0 <= confidence <= 1.0


@pytest.mark.asyncio
async def test_get_metrics(multi_pair_strategy):
    """Test metrics retrieval."""
    metrics = multi_pair_strategy.get_metrics()

    assert metrics["strategy"] == "pairs_strategy"
    assert len(metrics["pairs"]) == 3
    assert "buffer_sizes" in metrics
    assert "ema_initialized" in metrics


# ============================================================================
# Regression Tests for Fixed Bugs
# ============================================================================


@pytest.mark.asyncio
async def test_on_tick_preserves_candle_buffer(single_pair_strategy):
    """Regression: on_tick must not drop candles below lookback threshold.

    Previously tracker.candles.popleft() was called after process_pair,
    which dropped the buffer from N to N-1, causing subsequent ticks to
    fail the _has_sufficient_data check.
    """
    pair = single_pair_strategy.pairs[0]

    # Load exactly lookback_period candles
    btc_candles = create_sample_candles("BTCUSDT", 50000.0, 10)
    eth_candles = create_sample_candles("ETHUSDT", 3000.0, 10)
    single_pair_strategy.load_historical_data(
        {"BTCUSDT": btc_candles, "ETHUSDT": eth_candles}
    )
    assert single_pair_strategy.price_trackers["BTCUSDT"].get_buffer_size() == 10
    assert single_pair_strategy.price_trackers["ETHUSDT"].get_buffer_size() == 10

    now = datetime.now(timezone.utc)
    tick_btc = TickData(
        symbol="BTCUSDT",
        price=50100.0,
        volume=1.0,
        bid=50099.0,
        ask=50101.0,
        bid_volume=10.0,
        ask_volume=10.0,
        timestamp=int(now.timestamp() * 1000),
    )
    tick_eth = TickData(
        symbol="ETHUSDT",
        price=3005.0,
        volume=1.0,
        bid=3004.0,
        ask=3006.0,
        bid_volume=10.0,
        ask_volume=10.0,
        timestamp=int(now.timestamp() * 1000),
    )

    # First BTC tick: ETH has no current_candle yet, so insufficient
    await single_pair_strategy.on_tick(tick_btc)
    assert single_pair_strategy.price_trackers["BTCUSDT"].get_buffer_size() == 10

    # First ETH tick: both have current_candle + history, process_pair runs
    await single_pair_strategy.on_tick(tick_eth)
    # Buffer must still be at 10 (not 9 from the old popleft bug)
    assert single_pair_strategy.price_trackers["ETHUSDT"].get_buffer_size() == 10

    # Subsequent ticks must still have sufficient data
    for _ in range(3):
        await single_pair_strategy.on_tick(tick_btc)
        await single_pair_strategy.on_tick(tick_eth)

    assert single_pair_strategy.price_trackers["BTCUSDT"].get_buffer_size() == 10
    assert single_pair_strategy.price_trackers["ETHUSDT"].get_buffer_size() == 10
    assert single_pair_strategy._has_sufficient_data(pair)


@pytest.mark.asyncio
async def test_manage_exits_returns_closed_count(single_pair_strategy, mock_publisher):
    """_manage_exits must return the number of positions it closed."""
    single_pair_strategy.symmetric_exit = False
    position = create_test_position("pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5)
    pair = single_pair_strategy.pairs[0]

    # z-score of 0.2 is below exit threshold of 0.5 -> should exit
    closed = await single_pair_strategy._manage_exits(50030.0, 3000.0, [position], pair)

    assert closed == 1
    mock_publisher.publish.assert_called_once()


@pytest.mark.asyncio
async def test_manage_exits_returns_zero_when_no_exit(single_pair_strategy):
    """_manage_exits must return 0 when no positions are closed."""
    single_pair_strategy.symmetric_exit = False
    position = create_test_position("pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5)
    pair = single_pair_strategy.pairs[0]

    # z-score still high -> should NOT exit
    closed = await single_pair_strategy._manage_exits(50250.0, 3000.0, [position], pair)

    assert closed == 0


# ============================================================================
# Test: update_pairs retains pairs with open positions (exit-only)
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


@pytest.mark.asyncio
async def test_update_pairs_marks_missing_as_obsolete(
    single_pair_config, mock_position_manager, mock_publisher
):
    """Pairs not in the new discovery become OBSOLETE (exit-only)."""
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    _setup_strategy_with_pairs(strategy, [("BTCUSDT", "ETHUSDT")])

    new_pair = create_discovered_pair(("SOLUSDT", "ADAUSDT"))
    await strategy.update_pairs([new_pair])

    # New pair is ACTIVE
    assert ("SOLUSDT", "ADAUSDT") in strategy.pairs
    assert strategy._pairs[("SOLUSDT", "ADAUSDT")].status == PairStatus.ACTIVE

    # Old pair is OBSOLETE (still tracked for exits, but blocked for entries)
    assert ("BTCUSDT", "ETHUSDT") in strategy.pairs
    assert strategy._pairs[("BTCUSDT", "ETHUSDT")].status == PairStatus.OBSOLETE


@pytest.mark.asyncio
async def test_update_pairs_retains_obsolete_with_open_position(
    single_pair_config, mock_position_manager, mock_publisher
):
    """Obsolete pair with an open position stays obsolete (exit-only)."""
    from src.strategies.pair_strategy import PairState

    old_pair = ("BTCUSDT", "ETHUSDT")

    # Simulate an open position on the old pair
    open_position = create_test_position("pairs_strategy", old_pair, 2.5)
    mock_position_manager.get_active_positions = AsyncMock(return_value=[open_position])

    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )

    # Pre-populate as ACTIVE with metadata
    strategy._pairs[old_pair] = PairState(
        status=PairStatus.ACTIVE,
        expires_at=datetime.now(timezone.utc) - timedelta(days=1),
        metadata={"old": "meta"},
    )
    strategy._init_pair_timing(old_pair)

    # New discovered pair does NOT include the old pair
    new_pair = create_discovered_pair(("SOLUSDT", "ADAUSDT"))
    await strategy.update_pairs([new_pair])

    # Old pair is now OBSOLETE but still tracked
    assert old_pair in strategy.pairs
    assert strategy._pairs[old_pair].status == PairStatus.OBSOLETE
    assert ("SOLUSDT", "ADAUSDT") in strategy.pairs
    assert len(strategy.pairs) == 2

    # Timing state preserved (needed for exit evaluation)
    assert old_pair in strategy._last_entry_time
    assert old_pair in strategy.last_log_time


@pytest.mark.asyncio
async def test_obsolete_pair_blocks_new_entries(
    single_pair_config, mock_position_manager, mock_publisher
):
    """Obsolete pairs block new entries — _should_open_position returns None."""
    from src.strategies.pair_strategy import PairState

    old_pair = ("BTCUSDT", "ETHUSDT")

    open_position = create_test_position("pairs_strategy", old_pair, 2.5)
    mock_position_manager.get_active_positions = AsyncMock(return_value=[open_position])

    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )

    # Pre-populate as OBSOLETE
    strategy._pairs[old_pair] = PairState(
        status=PairStatus.OBSOLETE,
        expires_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    strategy._init_pair_timing(old_pair)

    new_pair = create_discovered_pair(("SOLUSDT", "ADAUSDT"))
    await strategy.update_pairs([new_pair])

    # Verify old pair is still tracked
    assert old_pair in strategy.pairs

    # Entry blocked because pair is obsolete
    analysis = SpreadAnalysis(
        ratio=16.67,
        spread_series=np.array([0, 0, 0, 0, 500]),
        current_spread=500,
        mean_spread=0,
        std_spread=100,
        z_score=5.0,
        correlation=0.9,
    )
    signal = strategy._should_open_position(analysis, 0, 50000.0, 3000.0, old_pair)
    assert signal is None


@pytest.mark.asyncio
async def test_update_pairs_marks_undiscovered_obsolete(
    single_pair_config, mock_position_manager, mock_publisher
):
    """Undiscovered pairs become OBSOLETE; timing state is preserved for exits."""
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )

    old_pair = ("BTCUSDT", "ETHUSDT")
    strategy._pairs[old_pair] = PairState(
        status=PairStatus.ACTIVE,
        expires_at=datetime.now(timezone.utc) - timedelta(days=1),
        metadata={"some": "data"},
    )
    strategy._init_pair_timing(old_pair)

    new_pair = create_discovered_pair(("SOLUSDT", "ADAUSDT"))
    await strategy.update_pairs([new_pair])

    # Old pair becomes OBSOLETE but is still tracked
    assert old_pair in strategy.pairs
    assert strategy._pairs[old_pair].status == PairStatus.OBSOLETE
    # Timing state preserved (still needed for exit processing)
    assert old_pair in strategy._last_entry_time
    assert old_pair in strategy.last_log_time


@pytest.mark.asyncio
async def test_on_position_closed_removes_obsolete_pair(
    single_pair_config, mock_position_manager, mock_publisher
):
    """When the last position on an obsolete pair closes, the pair is removed."""
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )

    old_pair = ("BTCUSDT", "ETHUSDT")
    strategy._pairs[old_pair] = PairState(
        status=PairStatus.OBSOLETE,
        expires_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    strategy._init_pair_timing(old_pair)

    # Simulate a position close event for this pair
    closed_position = create_test_position("pairs_strategy", old_pair, 2.5)
    await strategy.on_position_closed(closed_position)

    # Pair physically removed since no open positions remain
    assert old_pair not in strategy.pairs
    assert old_pair not in strategy._last_entry_time
    assert old_pair not in strategy.last_log_time


@pytest.mark.asyncio
async def test_update_pairs_partial_retain_mixed_positions(
    single_pair_config, mock_position_manager, mock_publisher
):
    """Only pairs with open positions are retained; others become obsolete."""
    # Start with two pairs
    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    _setup_strategy_with_pairs(
        strategy, [("BTCUSDT", "ETHUSDT"), ("SOLUSDT", "ADAUSDT")]
    )

    # Open position only on BTC/ETH
    open_position = create_test_position("pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5)
    mock_position_manager.get_active_positions = AsyncMock(return_value=[open_position])

    # Discover new pair — neither old pair is in the results
    new_pair = create_discovered_pair(("BNBUSDT", "XRPUSDT"))
    await strategy.update_pairs([new_pair])

    # BTC/ETH becomes OBSOLETE (still tracked for exits), SOL/ADA becomes OBSOLETE
    assert ("BTCUSDT", "ETHUSDT") in strategy.pairs
    assert strategy._pairs[("BTCUSDT", "ETHUSDT")].status == PairStatus.OBSOLETE
    assert ("SOLUSDT", "ADAUSDT") in strategy.pairs
    assert strategy._pairs[("SOLUSDT", "ADAUSDT")].status == PairStatus.OBSOLETE
    assert ("BNBUSDT", "XRPUSDT") in strategy.pairs
    assert strategy._pairs[("BNBUSDT", "XRPUSDT")].status == PairStatus.ACTIVE
    assert len(strategy.pairs) == 3


# ============================================================================
# Test: get_metrics includes last_tick_per_symbol and is_listening
# ============================================================================


@pytest.mark.asyncio
async def test_get_metrics_includes_is_listening(single_pair_strategy):
    """get_metrics must include is_listening field."""
    metrics = single_pair_strategy.get_metrics()
    assert "is_listening" in metrics
    assert metrics["is_listening"] is False

    single_pair_strategy.is_listening = True
    metrics = single_pair_strategy.get_metrics()
    assert metrics["is_listening"] is True


@pytest.mark.asyncio
async def test_get_metrics_includes_last_tick_per_symbol(single_pair_strategy):
    """get_metrics must include last_tick_per_symbol after ticks arrive."""
    # Initially no ticks
    metrics = single_pair_strategy.get_metrics()
    assert "last_tick_per_symbol" in metrics
    assert metrics["last_tick_per_symbol"]["BTCUSDT"] is None
    assert metrics["last_tick_per_symbol"]["ETHUSDT"] is None

    # Simulate a tick
    tick = TickData(
        symbol="BTCUSDT",
        price=50000.0,
        volume=10.0,
        bid=49999.0,
        ask=50001.0,
        bid_volume=5.0,
        ask_volume=5.0,
    )
    await single_pair_strategy.on_tick(tick)

    metrics = single_pair_strategy.get_metrics()
    assert metrics["last_tick_per_symbol"]["BTCUSDT"] is not None
    assert metrics["last_tick_per_symbol"]["ETHUSDT"] is None


@pytest.mark.asyncio
async def test_get_metrics_tracks_all_symbols(single_pair_strategy):
    """last_tick_per_symbol should track all strategy symbols."""
    # Ticks for both symbols
    tick_btc = TickData(
        symbol="BTCUSDT",
        price=50000.0,
        volume=10.0,
        bid=49999.0,
        ask=50001.0,
        bid_volume=5.0,
        ask_volume=5.0,
    )
    tick_eth = TickData(
        symbol="ETHUSDT",
        price=3000.0,
        volume=10.0,
        bid=2999.0,
        ask=3001.0,
        bid_volume=5.0,
        ask_volume=5.0,
    )
    await single_pair_strategy.on_tick(tick_btc)
    await single_pair_strategy.on_tick(tick_eth)

    metrics = single_pair_strategy.get_metrics()
    last_ticks = metrics["last_tick_per_symbol"]
    assert last_ticks["BTCUSDT"] is not None
    assert last_ticks["ETHUSDT"] is not None
    # Verify ISO format timestamps
    from datetime import datetime as dt

    dt.fromisoformat(last_ticks["BTCUSDT"].replace("Z", "+00:00"))
    dt.fromisoformat(last_ticks["ETHUSDT"].replace("Z", "+00:00"))


@pytest.mark.asyncio
async def test_get_metrics_total_pairs(single_pair_strategy, multi_pair_strategy):
    """get_metrics must report correct total_pairs count."""
    assert single_pair_strategy.get_metrics()["total_pairs"] == 1
    assert multi_pair_strategy.get_metrics()["total_pairs"] == 3


@pytest.mark.asyncio
async def test_get_metrics_pair_history_progress(single_pair_strategy):
    """get_metrics must report per-pair history accumulation progress."""
    metrics = single_pair_strategy.get_metrics()
    progress = metrics.get("pair_history_progress", {})
    assert ("BTCUSDT", "ETHUSDT") in progress

    btc = progress[("BTCUSDT", "ETHUSDT")].get("BTCUSDT", {})
    eth = progress[("BTCUSDT", "ETHUSDT")].get("ETHUSDT", {})
    assert btc.get("accumulated", -1) == 0
    assert btc.get("needed", -1) == single_pair_strategy.config.price_tracker.lookback_period
    assert eth.get("accumulated", -1) == 0
    assert eth.get("needed", -1) == single_pair_strategy.config.price_tracker.lookback_period


if __name__ == "__main__":
    asyncio.run(test_multi_pair())


# ============================================================================
# Test: SymbolUntradeable handling
# ============================================================================


@pytest.mark.asyncio
async def test_untradeable_marks_obsolete_when_active_positions(
    single_pair_strategy, mock_position_manager
):
    """When active positions exist for the pair, mark as OBSOLETE."""
    from src.domain import Position, PositionLeg

    mock_position_manager.get_active_positions = AsyncMock(
        return_value=[
            Position(
                id="pos-1",
                strategy_type="pairs_strategy",
                status="OPEN",
                legs=[
                    PositionLeg(
                        id="l1",
                        symbol="BTCUSDT",
                        side="LONG",
                        quantity=0.2,
                        entry_price=50000.0,
                        expected_entry_price=50000.0,
                    ),
                    PositionLeg(
                        id="l2",
                        symbol="ETHUSDT",
                        side="SHORT",
                        quantity=3.33,
                        entry_price=3000.0,
                        expected_entry_price=3000.0,
                    ),
                ],
            )
        ]
    )

    await single_pair_strategy.on_symbols_untradeable({"BTCUSDT"})

    assert ("BTCUSDT", "ETHUSDT") in single_pair_strategy._pairs
    assert (
        single_pair_strategy._pairs[("BTCUSDT", "ETHUSDT")].status
        == PairStatus.OBSOLETE
    )


@pytest.mark.asyncio
async def test_untradeable_deletes_when_no_active_positions(
    single_pair_strategy, mock_position_manager, mock_publisher
):
    """When no active positions, delete pair locally and publish pairs:deleted."""
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    await single_pair_strategy.on_symbols_untradeable({"BTCUSDT"})

    assert ("BTCUSDT", "ETHUSDT") not in single_pair_strategy._pairs

    # Verify pairs:deleted was published
    calls = [
        c for c in mock_publisher.publish.call_args_list if c[0][0] == "pairs:deleted"
    ]
    assert len(calls) == 1
    _stream, data_dict = calls[0][0]
    payload = json.loads(data_dict["data"])
    assert payload["strategy_name"] == "pairs_strategy"
    assert payload["deleted_pairs"] == [["BTCUSDT", "ETHUSDT"]]


@pytest.mark.asyncio
async def test_untradeable_ignores_unrelated_pairs(
    multi_pair_strategy, mock_position_manager
):
    """Symbols not in any pair should be ignored."""
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    await multi_pair_strategy.on_symbols_untradeable({"SOLUSDT"})

    assert len(multi_pair_strategy.pairs) == 3


# ============================================================================
# Tests: on_pairs_invalidated (T-037 / ADR-013 D3)
#
# The handler is intentionally thin: it delegates to
# ``_reload_pairs()`` which resets the in-memory state and re-reads
# the DB (where the invalidated row is now excluded by
# ``expires_at = now() < now()``) and re-syncs the in-memory state +
# symbol callbacks. The tests below pin the delegation contract:
# the handler must call ``_reload_pairs()`` iff the event targets
# this strategy and carries a non-empty ``invalidated_pairs`` list.
# The actual ``_reload_pairs`` semantics are covered by the
# ``TestReloadPairs`` class below.
# ============================================================================


@pytest.mark.asyncio
async def test_on_pairs_invalidated_calls_reload_pairs(single_pair_strategy):
    """The handler must call ``_reload_pairs()`` when the event
    targets this strategy with a non-empty ``invalidated_pairs``
    list. The reload is the source of truth for the post-invalidate
    state."""
    reload_spy = AsyncMock()
    single_pair_strategy._reload_pairs = reload_spy  # type: ignore[method-assign]

    event = {
        "strategy_name": "pairs_strategy",
        "invalidated_pairs": [("BTCUSDT", "ETHUSDT")],
        "invalidated_at": "2026-06-20T12:34:56+00:00",
    }
    await single_pair_strategy.on_pairs_invalidated(event)

    reload_spy.assert_awaited_once()


@pytest.mark.asyncio
async def test_on_pairs_invalidated_does_not_call_reload_for_other_strategy(
    single_pair_strategy,
):
    """If the event's ``strategy_name`` does not match this
    strategy, the handler must NOT call ``_reload_pairs()`` (the
    event is silently ignored)."""
    reload_spy = AsyncMock()
    single_pair_strategy._reload_pairs = reload_spy  # type: ignore[method-assign]

    event = {
        "strategy_name": "other_strategy",
        "invalidated_pairs": [("BTCUSDT", "ETHUSDT")],
        "invalidated_at": "2026-06-20T12:34:56+00:00",
    }
    await single_pair_strategy.on_pairs_invalidated(event)

    reload_spy.assert_not_called()


@pytest.mark.asyncio
async def test_on_pairs_invalidated_does_not_call_reload_for_empty_list(
    single_pair_strategy,
):
    """An empty ``invalidated_pairs`` list must NOT trigger a
    reload (defensive: a malformed event with an empty list must
    not crash, and a reload with no change is wasted work)."""
    reload_spy = AsyncMock()
    single_pair_strategy._reload_pairs = reload_spy  # type: ignore[method-assign]

    event = {
        "strategy_name": "pairs_strategy",
        "invalidated_pairs": [],
        "invalidated_at": "2026-06-20T12:34:56+00:00",
    }
    await single_pair_strategy.on_pairs_invalidated(event)

    reload_spy.assert_not_called()


# ============================================================================
# Tests: _reload_pairs reset semantics
#
# The renamed method must reset the in-memory state (``_pairs`` +
# ``_last_entry_time`` + ``last_log_time``) before rebuilding from
# the DB + active positions. This is the contract that fixes the
# "stale OBSOLETE pair after the row is gone from the DB" bug: a
# pair that is removed from the DB (e.g. via the auto-discovery
# ``save_pairs`` cycle reclaiming an invalidated row) must not
# linger in the in-memory state after a reload.
# ============================================================================


@pytest.mark.asyncio
async def test_reload_pairs_resets_state_then_rebuilds(
    single_pair_strategy, mock_position_manager
):
    """``_reload_pairs`` must clear ``_pairs`` / ``_last_entry_time``
    / ``last_log_time`` before adding DB-backed + position-backed
    pairs back. The previous (stale) state is wiped, not added
    to."""
    # Pre-populate with a stale OBSOLETE pair that is NOT in the
    # DB and NOT in active positions. After the reload, the stale
    # pair must be gone.
    stale_pair = ("FOOUSDT", "BARUSDT")
    single_pair_strategy._pairs[stale_pair] = PairState(
        status=PairStatus.OBSOLETE,
        expires_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    single_pair_strategy._init_pair_timing(stale_pair)
    assert stale_pair in single_pair_strategy._pairs

    # No DB pool + no active positions → reload finds nothing.
    single_pair_strategy.db_pool = None
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    await single_pair_strategy._reload_pairs()

    # Stale pair is gone (reset wiped it; rebuild added nothing).
    assert stale_pair not in single_pair_strategy._pairs
    assert stale_pair not in single_pair_strategy._last_entry_time
    assert stale_pair not in single_pair_strategy.last_log_time
    # The single_pair_strategy fixture starts with BTC/ETH — also gone.
    assert ("BTCUSDT", "ETHUSDT") not in single_pair_strategy._pairs


@pytest.mark.asyncio
async def test_reload_pairs_rebuilds_from_position_backed_branch(
    single_pair_strategy, mock_position_manager
):
    """Position-backed pairs (no DB row, open position) must be
    re-added as OBSOLETE after the reset."""
    open_position = create_test_position(
        "pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5
    )
    single_pair_strategy.db_pool = None
    mock_position_manager.get_active_positions = AsyncMock(
        return_value=[open_position]
    )

    await single_pair_strategy._reload_pairs()

    # The pair is back, as OBSOLETE, via the position-backed branch
    state = single_pair_strategy._pairs[("BTCUSDT", "ETHUSDT")]
    assert state.status == PairStatus.OBSOLETE
    # Position-backed pairs get fresh _last_entry_time + last_log_time
    assert ("BTCUSDT", "ETHUSDT") in single_pair_strategy._last_entry_time
    assert ("BTCUSDT", "ETHUSDT") in single_pair_strategy.last_log_time


@pytest.mark.asyncio
async def test_reload_pairs_old_method_name_is_gone():
    """The legacy ``_load_pairs`` name is gone. The reset + rebuild
    semantics live in ``_reload_pairs`` only. Static-guard test
    against the regression that re-introduces the old name as an
    alias."""
    from src.strategies import pair_strategy

    assert not hasattr(pair_strategy.PairsStrategy, "_load_pairs"), (
        "PairsStrategy must not expose the legacy `_load_pairs` "
        "method. The reset + rebuild semantics live in "
        "`_reload_pairs` (T-037). Re-introducing the old name as "
        "an alias would invite a future contributor to call the "
        "additive (non-reset) variant by accident."
    )
    assert hasattr(pair_strategy.PairsStrategy, "_reload_pairs")
