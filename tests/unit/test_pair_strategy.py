"""Unit tests for PairsStrategy.

Tests cover:
- Configuration validation
- Multi-pair support
- Spread analysis (hedge ratio, z-score)
- Entry criteria (z-score, correlation, profitability, expiry)
- Exit criteria (mean reversion, symmetric exit)
- Position matching per pair
- Signal generation
- Pair lifecycle (bootstrap, discovery, invalidation, cleanup, untradeable)
- Edge cases (insufficient data, invalid prices)
"""

import asyncio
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
    """Manually set pairs and create price trackers for unit tests."""
    for pair in pairs:
        strategy._add_pair(pair, expires_at=_default_expiry())
        for symbol in pair:
            if symbol not in strategy.price_trackers:
                strategy.price_trackers[symbol] = PriceTracker(
                    strategy.config.price_tracker
                )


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


# ============================================================================
# Fixtures: Configuration and Strategy
# ============================================================================


@pytest.fixture
def base_config() -> PairsStrategyConfig:
    """Base config with discovery mode."""
    return PairsStrategyConfig(
        pair_source={"type": "discovered", "auto_select": True},
        price_tracker=PriceTrackerConfig(lookback_period=10),
        zscore_entry=2.0,
        zscore_exit=0.5,
        min_correlation=0.7,
    )


@pytest.fixture
def single_pair_config() -> PairsStrategyConfig:
    """Config with single pair."""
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
    btc_candles = create_sample_candles("BTCUSDT", 50000.0, 20)
    eth_candles = create_sample_candles("ETHUSDT", 3000.0, 20)

    single_pair_strategy.load_historical_data(
        {"BTCUSDT": btc_candles, "ETHUSDT": eth_candles}
    )

    assert single_pair_strategy.price_trackers["BTCUSDT"].get_buffer_size() == 10
    assert single_pair_strategy.price_trackers["ETHUSDT"].get_buffer_size() == 10


@pytest.mark.asyncio
async def test_has_sufficient_data(single_pair_strategy):
    """Test sufficient data check per pair."""
    pair = single_pair_strategy.pairs[0]

    assert not single_pair_strategy._has_sufficient_data(pair)

    btc_candles = create_sample_candles("BTCUSDT", 50000.0, 15)
    eth_candles = create_sample_candles("ETHUSDT", 3000.0, 15)
    single_pair_strategy.load_historical_data(
        {"BTCUSDT": btc_candles, "ETHUSDT": eth_candles}
    )

    assert not single_pair_strategy._has_sufficient_data(pair)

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
    assert 16.0 < ratio < 17.5


@pytest.mark.asyncio
async def test_analyze_spread(single_pair_strategy):
    """Test spread analysis computation."""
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
        z_score=1.5,
        correlation=0.9,
    )

    pair = single_pair_strategy.pairs[0]
    signal = single_pair_strategy._should_open_position(
        analysis, 0, 50000.0, 3000.0, pair
    )

    assert signal is None


@pytest.mark.asyncio
async def test_should_open_position_positive_zscore(single_pair_strategy):
    """Test SHORT_PAIR signal when z-score is positive and high."""
    analysis = SpreadAnalysis(
        ratio=16.67,
        spread_series=np.array([0, 0, 0, 0, 500]),
        current_spread=500,
        mean_spread=0,
        std_spread=100,
        z_score=5.0,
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
    analysis = SpreadAnalysis(
        ratio=16.67,
        spread_series=np.array([0, 0, 0, 0, -500]),
        current_spread=-500,
        mean_spread=0,
        std_spread=100,
        z_score=-5.0,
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
        analysis, 1, 50000.0, 3000.0, pair
    )

    assert signal is None


@pytest.mark.asyncio
async def test_should_open_position_expired_pair_blocks_entry(
    single_pair_config, mock_position_manager, mock_publisher
):
    """Expired pairs block new entries."""
    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    pair = ("BTCUSDT", "ETHUSDT")
    strategy._pairs[pair] = PairState(
        expires_at=datetime.now(timezone.utc) - timedelta(days=1)
    )
    strategy._init_pair_timing(pair)

    analysis = SpreadAnalysis(
        ratio=16.67,
        spread_series=np.array([0, 0, 0, 0, 500]),
        current_spread=500,
        mean_spread=0,
        std_spread=100,
        z_score=5.0,
        correlation=0.9,
    )

    signal = strategy._should_open_position(analysis, 0, 50000.0, 3000.0, pair)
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

    exit_reason = single_pair_strategy._should_exit_position(
        50030.0, 3000.0, position, pair
    )
    assert exit_reason is None

    exit_reason = single_pair_strategy._should_exit_position(
        49750.0, 3000.0, position, pair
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
        metadata={"reason": "ENTRY_SIGNAL LONG_PAIR"},
    )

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

    mock_publisher.publish.assert_called_once()
    args = mock_publisher.publish.call_args
    assert args[0][0] == "signals:pairs_strategy"


# ============================================================================
# Test: Edge Cases
# ============================================================================


@pytest.mark.asyncio
async def test_invalid_prices_raise_error(single_pair_strategy):
    """Test that invalid prices (all negative or zero) are detected."""
    prices1 = np.array([0.0, 0.0, 0.0, 0.0, 0.0])
    prices2 = np.array([0.0, 0.0, 0.0, 0.0, 0.0])

    pair = single_pair_strategy.pairs[0]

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
    """Regression: on_tick must not drop candles below lookback threshold."""
    pair = single_pair_strategy.pairs[0]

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

    await single_pair_strategy.on_tick(tick_btc)
    assert single_pair_strategy.price_trackers["BTCUSDT"].get_buffer_size() == 10

    await single_pair_strategy.on_tick(tick_eth)
    assert single_pair_strategy.price_trackers["ETHUSDT"].get_buffer_size() == 10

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

    closed = await single_pair_strategy._manage_exits(50030.0, 3000.0, [position], pair)

    assert closed == 1
    mock_publisher.publish.assert_called_once()


@pytest.mark.asyncio
async def test_manage_exits_returns_zero_when_no_exit(single_pair_strategy):
    """_manage_exits must return 0 when no positions are closed."""
    single_pair_strategy.symmetric_exit = False
    position = create_test_position("pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5)
    pair = single_pair_strategy.pairs[0]

    closed = await single_pair_strategy._manage_exits(50250.0, 3000.0, [position], pair)

    assert closed == 0


# ============================================================================
# Test: Pair Lifecycle
# ============================================================================


@pytest.mark.asyncio
async def test_bootstrap_pairs_rebuilds_from_empty_state(
    single_pair_config, mock_position_manager, mock_publisher
):
    """_bootstrap_pairs loads pairs from DB + positions when starting empty."""
    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    assert not strategy._pairs

    strategy.db_pool = None
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    await strategy._bootstrap_pairs()

    assert not strategy._pairs


@pytest.mark.asyncio
async def test_bootstrap_pairs_skips_when_pairs_already_present(
    single_pair_config, mock_position_manager, mock_publisher
):
    """_bootstrap_pairs is a no-op when the strategy already tracks pairs."""
    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    existing_pair = ("BTCUSDT", "ETHUSDT")
    strategy._pairs[existing_pair] = PairState(expires_at=_default_expiry())
    strategy._init_pair_timing(existing_pair)

    strategy.db_pool = None
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    await strategy._bootstrap_pairs()

    assert existing_pair in strategy._pairs


@pytest.mark.asyncio
async def test_bootstrap_pairs_rebuilds_from_positions(
    single_pair_config, mock_position_manager, mock_publisher
):
    """Position-backed pairs (no DB row) are added with expired expiry."""
    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    open_position = create_test_position("pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5)
    strategy.db_pool = None
    mock_position_manager.get_active_positions = AsyncMock(return_value=[open_position])

    await strategy._bootstrap_pairs()

    pair = ("BTCUSDT", "ETHUSDT")
    assert pair in strategy._pairs
    assert strategy._pairs[pair].expires_at is not None
    assert not strategy._is_pair_active(pair)


@pytest.mark.asyncio
async def test_on_discovered_pairs_persists_and_adds_pairs(
    single_pair_config, mock_position_manager, mock_publisher
):
    """on_discovered_pairs persists to DB and adds pairs in memory."""
    from src.data_operations.discovered_pairs import DiscoveredPairCRUD

    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    strategy.db_pool = AsyncMock()

    save_spy = AsyncMock()
    DiscoveredPairCRUD.save_pairs = save_spy

    discovered = [create_discovered_pair(("SOLUSDT", "ADAUSDT"))]
    event = {
        "strategy_name": "pairs_strategy",
        "pairs": [dp.to_dict() for dp in discovered],
    }

    await strategy.on_discovered_pairs(event)

    save_spy.assert_awaited_once()
    assert ("SOLUSDT", "ADAUSDT") in strategy.pairs


@pytest.mark.asyncio
async def test_on_discovered_pairs_ignores_other_strategy(
    single_pair_strategy,
):
    """Events for other strategies are ignored."""
    event = {"strategy_name": "other_strategy", "pairs": []}
    await single_pair_strategy.on_discovered_pairs(event)

    assert len(single_pair_strategy.pairs) == 1


@pytest.mark.asyncio
async def test_on_pairs_invalidated_expires_pair(
    single_pair_config, mock_position_manager, mock_publisher
):
    """on_pairs_invalidated expires the pair and cleans up."""
    from src.data_operations.discovered_pairs import DiscoveredPairCRUD

    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    pair = ("BTCUSDT", "ETHUSDT")
    strategy._pairs[pair] = PairState(expires_at=_default_expiry())
    strategy._init_pair_timing(pair)

    strategy.db_pool = AsyncMock()
    invalidate_spy = AsyncMock()
    delete_spy = AsyncMock()
    DiscoveredPairCRUD.invalidate_pair = invalidate_spy
    DiscoveredPairCRUD.delete_pair = delete_spy
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    event = {
        "strategy_name": "pairs_strategy",
        "invalidated_pairs": [pair],
        "invalidated_at": "2026-06-20T12:34:56+00:00",
    }
    await strategy.on_pairs_invalidated(event)

    invalidate_spy.assert_awaited_once_with("pairs_strategy", pair)
    delete_spy.assert_awaited_once_with("pairs_strategy", pair)
    assert pair not in strategy._pairs


@pytest.mark.asyncio
async def test_on_pairs_invalidated_keeps_pair_with_active_positions(
    single_pair_config, mock_position_manager, mock_publisher
):
    """Invalidated pair with active positions is kept for exit-only."""
    from src.data_operations.discovered_pairs import DiscoveredPairCRUD

    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    pair = ("BTCUSDT", "ETHUSDT")
    strategy._pairs[pair] = PairState(expires_at=_default_expiry())
    strategy._init_pair_timing(pair)

    strategy.db_pool = AsyncMock()
    invalidate_spy = AsyncMock()
    DiscoveredPairCRUD.invalidate_pair = invalidate_spy

    open_position = create_test_position("pairs_strategy", pair, 2.5)
    mock_position_manager.get_active_positions = AsyncMock(return_value=[open_position])

    event = {
        "strategy_name": "pairs_strategy",
        "invalidated_pairs": [pair],
        "invalidated_at": "2026-06-20T12:34:56+00:00",
    }
    await strategy.on_pairs_invalidated(event)

    invalidate_spy.assert_awaited_once_with("pairs_strategy", pair)
    assert pair in strategy._pairs
    assert not strategy._is_pair_active(pair)


@pytest.mark.asyncio
async def test_cleanup_pairs_drops_expired_pair_without_positions(
    single_pair_config, mock_position_manager, mock_publisher
):
    """cleanup_pairs drops expired pairs with no active positions."""
    from src.data_operations.discovered_pairs import DiscoveredPairCRUD

    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    pair = ("BTCUSDT", "ETHUSDT")
    strategy._pairs[pair] = PairState(
        expires_at=datetime.now(timezone.utc) - timedelta(days=1)
    )
    strategy._init_pair_timing(pair)

    strategy.db_pool = AsyncMock()
    delete_spy = AsyncMock()
    DiscoveredPairCRUD.delete_pair = delete_spy
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    dropped = await strategy.cleanup_pairs()

    assert dropped == [pair]
    assert pair not in strategy._pairs
    delete_spy.assert_awaited_once_with("pairs_strategy", pair)


@pytest.mark.asyncio
async def test_cleanup_pairs_keeps_expired_pair_with_positions(
    single_pair_config, mock_position_manager, mock_publisher
):
    """cleanup_pairs keeps expired pairs that have active positions."""
    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    pair = ("BTCUSDT", "ETHUSDT")
    strategy._pairs[pair] = PairState(
        expires_at=datetime.now(timezone.utc) - timedelta(days=1)
    )
    strategy._init_pair_timing(pair)

    open_position = create_test_position("pairs_strategy", pair, 2.5)
    mock_position_manager.get_active_positions = AsyncMock(return_value=[open_position])

    dropped = await strategy.cleanup_pairs()

    assert dropped == []
    assert pair in strategy._pairs


@pytest.mark.asyncio
async def test_on_position_closed_triggers_cleanup(
    single_pair_config, mock_position_manager, mock_publisher
):
    """on_position_closed calls cleanup_pairs to drop safe pairs."""
    strategy = PairsStrategy(
        config=single_pair_config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
    )
    pair = ("BTCUSDT", "ETHUSDT")
    strategy._pairs[pair] = PairState(
        expires_at=datetime.now(timezone.utc) - timedelta(days=1)
    )
    strategy._init_pair_timing(pair)
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    cleanup_spy = AsyncMock(return_value=[])
    strategy.cleanup_pairs = cleanup_spy  # type: ignore[method-assign]

    closed_position = create_test_position("pairs_strategy", pair, 2.5)
    await strategy.on_position_closed(closed_position)

    cleanup_spy.assert_awaited_once()


@pytest.mark.asyncio
async def test_on_symbols_untradeable_expires_and_drops_pair(
    single_pair_strategy, mock_position_manager, mock_publisher
):
    """on_symbols_untradeable expires affected pairs and drops safe ones."""
    from src.data_operations.discovered_pairs import DiscoveredPairCRUD

    single_pair_strategy.db_pool = AsyncMock()
    invalidate_spy = AsyncMock()
    delete_spy = AsyncMock()
    DiscoveredPairCRUD.invalidate_pair = invalidate_spy
    DiscoveredPairCRUD.delete_pair = delete_spy
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    await single_pair_strategy.on_symbols_untradeable({"BTCUSDT"})

    assert ("BTCUSDT", "ETHUSDT") not in single_pair_strategy._pairs
    invalidate_spy.assert_awaited_once_with("pairs_strategy", ("BTCUSDT", "ETHUSDT"))
    delete_spy.assert_awaited_once_with("pairs_strategy", ("BTCUSDT", "ETHUSDT"))

    calls = [
        c for c in mock_publisher.publish.call_args_list if c[0][0] == "pairs:deleted"
    ]
    assert len(calls) == 1
    payload = json.loads(calls[0][0][1]["data"])
    assert payload["deleted_pairs"] == [["BTCUSDT", "ETHUSDT"]]


@pytest.mark.asyncio
async def test_on_symbols_untradeable_keeps_pair_with_positions(
    single_pair_strategy, mock_position_manager
):
    """on_symbols_untradeable keeps expired pairs with active positions."""
    from src.data_operations.discovered_pairs import DiscoveredPairCRUD

    single_pair_strategy.db_pool = AsyncMock()
    invalidate_spy = AsyncMock()
    DiscoveredPairCRUD.invalidate_pair = invalidate_spy

    open_position = create_test_position("pairs_strategy", ("BTCUSDT", "ETHUSDT"), 2.5)
    mock_position_manager.get_active_positions = AsyncMock(return_value=[open_position])

    await single_pair_strategy.on_symbols_untradeable({"BTCUSDT"})

    assert ("BTCUSDT", "ETHUSDT") in single_pair_strategy._pairs
    invalidate_spy.assert_awaited_once()


@pytest.mark.asyncio
async def test_on_symbols_untradeable_ignores_unrelated_pairs(
    multi_pair_strategy, mock_position_manager
):
    """Symbols not in any pair should be ignored."""
    mock_position_manager.get_active_positions = AsyncMock(return_value=[])

    await multi_pair_strategy.on_symbols_untradeable({"SOLUSDT"})

    assert len(multi_pair_strategy.pairs) == 3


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
    metrics = single_pair_strategy.get_metrics()
    assert "last_tick_per_symbol" in metrics
    assert metrics["last_tick_per_symbol"]["BTCUSDT"] is None
    assert metrics["last_tick_per_symbol"]["ETHUSDT"] is None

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
    assert (
        btc.get("needed", -1)
        == single_pair_strategy.config.price_tracker.lookback_period
    )
    assert eth.get("accumulated", -1) == 0
    assert (
        eth.get("needed", -1)
        == single_pair_strategy.config.price_tracker.lookback_period
    )


if __name__ == "__main__":
    asyncio.run(test_get_metrics_pair_history_progress())
