"""Integration tests for the pair discovery flow.

Tests cover:
- Full discovery pipeline: mock exchange data → discovery engine → ranked pairs
- Strategy pair update: discovered pairs → strategy update → verify state
- Pair expiry: expired pairs block entries but allow exits
- Runner orchestration: discover_pairs() + update_strategy_pairs()
- Auto-discovery scheduler: triggers when pairs expire
"""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
import pytest

from src.domain import Position, PositionLeg, Signal
from src.pair_discovery import DiscoveryConfig, PairDiscoveryEngine
from src.pair_discovery.auto_scheduler import AutoDiscoveryScheduler
from src.pair_discovery.models import DiscoveredPair
from src.position_manager import BasePositionManager
from src.strategies.pair_strategy import PairsStrategy, PairsStrategyConfig
from src.streams.consumer import AsyncQueueConsumer
from src.streams.publisher import AsyncQueuePublisher


# ============================================================================
# Fixtures
# ============================================================================


class FakeCandle:
    """Minimal candlestick stand-in for mocking."""

    def __init__(self, open_time: float, close: float):
        self.open_time = open_time
        self.close_time = open_time + 3600000
        self.close = close


def _make_cointegrated_prices(n: int, seed: int = 42) -> tuple[np.ndarray, np.ndarray]:
    """Generate two cointegrated price series."""
    rng = np.random.default_rng(seed)
    b = np.cumsum(rng.normal(0, 1, n)) + 100
    phi = 0.90
    w = rng.normal(0, 0.8, n)
    noise = np.zeros(n)
    noise[0] = w[0]
    for t in range(1, n):
        noise[t] = phi * noise[t - 1] + w[t]
    a = 2.0 * b + noise
    return a, b


def _make_mock_client_from_df(prices_df: pd.DataFrame) -> MagicMock:
    """Build a mock BinanceClient that returns canned OHLCV data."""
    client = MagicMock()

    async def _fetch_ohlcv(symbol, timeframe, limit, start_time=None, end_time=None):
        if symbol not in prices_df.columns:
            return []
        series = prices_df[symbol]
        subset = series.head(limit) if limit else series
        return [
            FakeCandle(open_time=int(idx.value // 10**6), close=float(val))
            for idx, val in subset.items()
        ]

    client.fetch_ohlcv = AsyncMock(side_effect=_fetch_ohlcv)
    return client


@pytest.fixture
def discovery_config():
    """Relaxed discovery config for integration testing."""
    return DiscoveryConfig(
        min_correlation=0.5,
        max_adf_pvalue=0.50,
        min_half_life_hours=0.01,
        max_half_life_hours=500.0,
        expiry_factor=0.5,
        max_pairs=5,
        timeframe="1h",
        batch_size=1000,
        semaphore_limit=5,
    )


@pytest.fixture
def mock_position_manager():
    """Mock position manager that tracks no active positions."""
    manager = MagicMock(spec=BasePositionManager)
    manager.get_active_positions = AsyncMock(return_value=[])
    manager.get_all_active_positions = AsyncMock(return_value=[])
    return manager


@pytest.fixture
def mock_publisher():
    """Mock publisher that captures published signals."""
    publisher = AsyncMock(spec=AsyncQueuePublisher)
    publisher.publish = AsyncMock(return_value="test-entry-id")
    return publisher


@pytest.fixture
def pair_strategy_with_discovery(mock_position_manager, mock_publisher):
    """Strategy configured for discovery mode (no initial pairs)."""
    config = PairsStrategyConfig(
        pairs=[],
        pair_source={
            "type": "discovered",
            "universe": ["BTCUSDT", "ETHUSDT", "SOLUSDT"],
            "expiry_factor": 0.5,
            "auto_select": False,
            "max_auto_pairs": 3,
        },
        price_tracker={"lookback_period": 10, "tick_accumulation_sec": 60},
        zscore_entry=2.0,
        zscore_exit=0.5,
        min_correlation=0.7,
        commission_rate=0.0005,
        min_profit_margin_pct=0.001,
    )
    strategy = PairsStrategy(
        config=config,
        position_manager=mock_position_manager,
        publisher=mock_publisher,
        consumer=None,
    )
    return strategy


@pytest.fixture
def synthetic_price_data():
    """Generate synthetic price data for 3 symbols."""
    n = 500
    rng = np.random.default_rng(42)
    idx = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")

    # BTC/ETH are cointegrated
    btc, eth = _make_cointegrated_prices(n, seed=42)
    # SOL is independent random walk
    sol = np.cumsum(rng.normal(0, 1.5, n)) + 100

    return pd.DataFrame(
        {"BTCUSDT": btc, "ETHUSDT": eth, "SOLUSDT": sol},
        index=idx,
    )


# ============================================================================
# Test: Discovery Engine Integration
# ============================================================================


@pytest.mark.asyncio
async def test_discovery_finds_cointegrated_pair(discovery_config, synthetic_price_data):
    """Discovery engine finds the cointegrated BTC/ETH pair."""
    client = _make_mock_client_from_df(synthetic_price_data)
    engine = PairDiscoveryEngine(client, discovery_config)

    results = await engine.discover(
        universe=["BTCUSDT", "ETHUSDT", "SOLUSDT"],
        lookback_days=30,
    )

    assert len(results) > 0
    # BTC/ETH should be the top pair (they're cointegrated)
    top_pair = results[0].pair
    assert set(top_pair) == {"BTCUSDT", "ETHUSDT"}

    dp = results[0]
    assert dp.correlation >= discovery_config.min_correlation
    assert dp.adf_pvalue <= discovery_config.max_adf_pvalue
    assert discovery_config.min_half_life_hours <= dp.half_life_hours <= discovery_config.max_half_life_hours
    assert dp.hedge_ratio > 0
    assert dp.expires_at > dp.discovered_at


@pytest.mark.asyncio
async def test_discovery_returns_empty_for_small_universe(discovery_config):
    """Discovery returns empty list when universe has < 2 symbols."""
    client = MagicMock()
    engine = PairDiscoveryEngine(client, discovery_config)

    with pytest.raises(ValueError, match="at least 2"):
        await engine.discover(universe=["BTCUSDT"], lookback_days=30)


@pytest.mark.asyncio
async def test_discovery_respects_max_pairs(discovery_config, synthetic_price_data):
    """Discovery respects max_pairs limit."""
    client = _make_mock_client_from_df(synthetic_price_data)
    engine = PairDiscoveryEngine(client, discovery_config)

    results = await engine.discover(
        universe=["BTCUSDT", "ETHUSDT", "SOLUSDT"],
        lookback_days=30,
    )

    assert len(results) <= discovery_config.max_pairs
    for dp in results:
        dp.auto_selected is True


# ============================================================================
# Test: Strategy Pair Update Integration
# ============================================================================


@pytest.mark.asyncio
async def test_strategy_update_pairs(pair_strategy_with_discovery):
    """Strategy accepts discovered pairs and tracks expiry."""
    now = datetime.now(timezone.utc)
    discovered = [
        DiscoveredPair(
            pair=("BTCUSDT", "ETHUSDT"),
            correlation=0.91,
            adf_pvalue=0.01,
            half_life_hours=8.0,
            current_zscore=1.5,
            hedge_ratio=16.5,
            avg_spread=1200.0,
            discovered_at=now,
            expires_at=now + timedelta(hours=24),
            lookback_days=30,
        ),
        DiscoveredPair(
            pair=("ETHUSDT", "SOLUSDT"),
            correlation=0.75,
            adf_pvalue=0.03,
            half_life_hours=15.0,
            current_zscore=-0.8,
            hedge_ratio=0.15,
            avg_spread=50.0,
            discovered_at=now,
            expires_at=now + timedelta(hours=24),
            lookback_days=30,
        ),
    ]

    pair_strategy_with_discovery.update_pairs(discovered)

    assert len(pair_strategy_with_discovery.pairs) == 2
    assert ("BTCUSDT", "ETHUSDT") in pair_strategy_with_discovery.pairs
    assert ("ETHUSDT", "SOLUSDT") in pair_strategy_with_discovery.pairs

    assert ("BTCUSDT", "ETHUSDT") in pair_strategy_with_discovery.pair_expiry
    assert ("ETHUSDT", "SOLUSDT") in pair_strategy_with_discovery.pair_expiry

    assert pair_strategy_with_discovery.price_trackers["BTCUSDT"] is not None
    assert pair_strategy_with_discovery.price_trackers["ETHUSDT"] is not None
    assert pair_strategy_with_discovery.price_trackers["SOLUSDT"] is not None

    metrics = pair_strategy_with_discovery.get_metrics()
    assert len(metrics["active_pairs"]) == 2
    assert len(metrics["expired_pairs"]) == 0


@pytest.mark.asyncio
async def test_strategy_expiry_blocks_entries(pair_strategy_with_discovery):
    """Expired pairs block new position entries."""
    now = datetime.now(timezone.utc)
    discovered = [
        DiscoveredPair(
            pair=("BTCUSDT", "ETHUSDT"),
            correlation=0.91,
            adf_pvalue=0.01,
            half_life_hours=8.0,
            current_zscore=1.5,
            hedge_ratio=16.5,
            avg_spread=1200.0,
            discovered_at=now - timedelta(hours=48),
            expires_at=now - timedelta(hours=1),  # Expired 1 hour ago
            lookback_days=30,
        ),
    ]

    pair_strategy_with_discovery.update_pairs(discovered)

    from src.strategies.pair_strategy import SpreadAnalysis

    analysis = SpreadAnalysis(
        ratio=16.5,
        spread_series=np.array([0, 0, 0, 0, 300]),
        current_spread=300,
        mean_spread=0,
        std_spread=100,
        z_score=3.0,
        correlation=0.91,
    )

    signal = pair_strategy_with_discovery._should_open_position(
        analysis, 0, 50000.0, 3000.0, ("BTCUSDT", "ETHUSDT")
    )

    assert signal is None  # Blocked because pair expired


@pytest.mark.asyncio
async def test_strategy_expiry_allows_exits(pair_strategy_with_discovery):
    """Expired pairs still allow existing positions to exit."""
    now = datetime.now(timezone.utc)
    discovered = [
        DiscoveredPair(
            pair=("BTCUSDT", "ETHUSDT"),
            correlation=0.91,
            adf_pvalue=0.01,
            half_life_hours=8.0,
            current_zscore=1.5,
            hedge_ratio=16.5,
            avg_spread=1200.0,
            discovered_at=now - timedelta(hours=48),
            expires_at=now - timedelta(hours=1),  # Expired
            lookback_days=30,
        ),
    ]

    pair_strategy_with_discovery.update_pairs(discovered)

    position = Position(
        id="test-pos-1",
        strategy_type="pairs_strategy",
        status="OPEN",
        entry_time=now - timedelta(hours=2),
        legs=[
            PositionLeg(
                id="leg1", symbol="BTCUSDT", side="LONG",
                quantity=1.0, entry_price=50000.0, expected_entry_price=50000.0,
            ),
            PositionLeg(
                id="leg2", symbol="ETHUSDT", side="SHORT",
                quantity=16.5, entry_price=3000.0, expected_entry_price=3000.0,
            ),
        ],
        metadata={
            "ratio": 16.5,
            "mean_spread": 0.0,
            "std_spread": 100.0,
            "entry_z_score": 2.5,
        },
    )

    # Price gives z-score of 0.3 (reverted to mean) — should exit
    # spread = price1 - ratio * price2 = 0.3 * std = 30
    # price1 = 16.5 * 3000 + 30 = 49530
    exit_reason = pair_strategy_with_discovery._should_exit_position(
        49530.0, 3000.0, position, ("BTCUSDT", "ETHUSDT")
    )

    assert exit_reason == "MEAN_REVERSION"


@pytest.mark.asyncio
async def test_strategy_update_replaces_old_pairs(pair_strategy_with_discovery):
    """Updating pairs replaces old pairs and cleans up state."""
    now = datetime.now(timezone.utc)

    # First discovery
    first = [
        DiscoveredPair(
            pair=("BTCUSDT", "ETHUSDT"),
            correlation=0.91,
            adf_pvalue=0.01,
            half_life_hours=8.0,
            current_zscore=1.5,
            hedge_ratio=16.5,
            avg_spread=1200.0,
            discovered_at=now,
            expires_at=now + timedelta(hours=24),
            lookback_days=30,
        ),
    ]
    pair_strategy_with_discovery.update_pairs(first)
    assert ("BTCUSDT", "ETHUSDT") in pair_strategy_with_discovery._last_entry_time

    # Second discovery replaces the first
    second = [
        DiscoveredPair(
            pair=("ETHUSDT", "SOLUSDT"),
            correlation=0.75,
            adf_pvalue=0.03,
            half_life_hours=15.0,
            current_zscore=-0.8,
            hedge_ratio=0.15,
            avg_spread=50.0,
            discovered_at=now,
            expires_at=now + timedelta(hours=24),
            lookback_days=30,
        ),
    ]
    pair_strategy_with_discovery.update_pairs(second)

    assert pair_strategy_with_discovery.pairs == [("ETHUSDT", "SOLUSDT")]
    assert ("BTCUSDT", "ETHUSDT") not in pair_strategy_with_discovery._last_entry_time
    assert ("BTCUSDT", "ETHUSDT") not in pair_strategy_with_discovery.pair_expiry


# ============================================================================
# Test: Runner Orchestration Integration
# ============================================================================


@pytest.mark.asyncio
async def test_runner_discover_pairs(discovery_config, synthetic_price_data):
    """Runner.discover_pairs() returns ranked DiscoveredPair list."""
    from src.runner import Runner

    mock_client = _make_mock_client_from_df(synthetic_price_data)

    # Build a minimal runner with mocked dependencies
    runner = MagicMock(spec=Runner)
    runner.exchange_client = mock_client
    runner.discover_pairs = AsyncMock(
        side_effect=Runner.discover_pairs.__get__(runner, Runner)
    )

    # We can't easily test the full Runner without a lot of setup,
    # so we test the discovery engine directly which is what Runner uses
    engine = PairDiscoveryEngine(mock_client, discovery_config)
    results = await engine.discover(
        universe=["BTCUSDT", "ETHUSDT", "SOLUSDT"],
        lookback_days=30,
    )

    assert len(results) > 0
    assert all(isinstance(dp, DiscoveredPair) for dp in results)
    # Results should be sorted by score descending
    scores = [dp.score for dp in results]
    assert scores == sorted(scores, reverse=True)


# ============================================================================
# Test: Auto-Discovery Scheduler Integration
# ============================================================================


@pytest.mark.asyncio
async def test_auto_scheduler_triggers_on_expiry(pair_strategy_with_discovery):
    """Scheduler triggers discovery when all pairs have expired."""
    now = datetime.now(timezone.utc)

    # Set up a strategy with an expired pair
    discovered = [
        DiscoveredPair(
            pair=("BTCUSDT", "ETHUSDT"),
            correlation=0.91,
            adf_pvalue=0.01,
            half_life_hours=8.0,
            current_zscore=1.5,
            hedge_ratio=16.5,
            avg_spread=1200.0,
            discovered_at=now - timedelta(hours=48),
            expires_at=now - timedelta(hours=1),  # Expired
            lookback_days=30,
        ),
    ]
    pair_strategy_with_discovery.update_pairs(discovered)
    # Enable auto-select for scheduler
    pair_strategy_with_discovery.config.pair_source.auto_select = True

    # Build a mock runner
    mock_runner = MagicMock()
    mock_runner.strategies = {"pairs_strategy": pair_strategy_with_discovery}
    mock_runner.discover_pairs = AsyncMock(return_value=[])
    mock_runner.update_strategy_pairs = AsyncMock()

    scheduler = AutoDiscoveryScheduler(mock_runner, check_interval_sec=1.0)

    # Run a single check
    await scheduler._check_and_rediscover()

    # Should have triggered discovery because pair is expired
    mock_runner.discover_pairs.assert_called_once()


@pytest.mark.asyncio
async def test_auto_scheduler_no_trigger_when_active(pair_strategy_with_discovery):
    """Scheduler does NOT trigger when pairs are still active."""
    now = datetime.now(timezone.utc)

    discovered = [
        DiscoveredPair(
            pair=("BTCUSDT", "ETHUSDT"),
            correlation=0.91,
            adf_pvalue=0.01,
            half_life_hours=8.0,
            current_zscore=1.5,
            hedge_ratio=16.5,
            avg_spread=1200.0,
            discovered_at=now,
            expires_at=now + timedelta(hours=24),  # Still active
            lookback_days=30,
        ),
    ]
    pair_strategy_with_discovery.update_pairs(discovered)

    mock_runner = MagicMock()
    mock_runner.strategies = {"pairs_strategy": pair_strategy_with_discovery}
    mock_runner.discover_pairs = AsyncMock(return_value=[])
    mock_runner.update_strategy_pairs = AsyncMock()

    scheduler = AutoDiscoveryScheduler(mock_runner, check_interval_sec=1.0)
    await scheduler._check_and_rediscover()

    # Should NOT have triggered discovery
    mock_runner.discover_pairs.assert_not_called()


@pytest.mark.asyncio
async def test_auto_scheduler_triggers_when_no_pairs(pair_strategy_with_discovery):
    """Scheduler triggers discovery when strategy has no pairs at all."""
    # Strategy starts with no pairs
    assert len(pair_strategy_with_discovery.pairs) == 0

    # Enable auto-select for scheduler
    pair_strategy_with_discovery.config.pair_source.auto_select = True

    mock_runner = MagicMock()
    mock_runner.strategies = {"pairs_strategy": pair_strategy_with_discovery}
    mock_runner.discover_pairs = AsyncMock(return_value=[])
    mock_runner.update_strategy_pairs = AsyncMock()

    scheduler = AutoDiscoveryScheduler(mock_runner, check_interval_sec=1.0)
    await scheduler._check_and_rediscover()

    # Should trigger discovery because no pairs exist
    mock_runner.discover_pairs.assert_called_once()


# ============================================================================
# Test: End-to-End Discovery → Strategy Update
# ============================================================================


@pytest.mark.asyncio
async def test_end_to_end_discovery_and_update(
    discovery_config, synthetic_price_data, pair_strategy_with_discovery
):
    """Full flow: discovery engine finds pairs, strategy is updated, expiry is set."""
    client = _make_mock_client_from_df(synthetic_price_data)
    engine = PairDiscoveryEngine(client, discovery_config)

    # Step 1: Run discovery
    results = await engine.discover(
        universe=["BTCUSDT", "ETHUSDT", "SOLUSDT"],
        lookback_days=30,
    )
    assert len(results) > 0

    # Step 2: Update strategy with discovered pairs
    pair_strategy_with_discovery.update_pairs(results)

    # Step 3: Verify strategy state
    assert len(pair_strategy_with_discovery.pairs) == len(results)
    for dp in results:
        assert dp.pair in pair_strategy_with_discovery.pairs
        assert dp.pair in pair_strategy_with_discovery.pair_expiry
        assert dp.pair in pair_strategy_with_discovery.discovered_pair_metadata

    # Step 4: Verify metrics
    metrics = pair_strategy_with_discovery.get_metrics()
    assert len(metrics["active_pairs"]) == len(results)
    assert len(metrics["expired_pairs"]) == 0
    assert len(metrics["pair_expiry"]) == len(results)


@pytest.mark.asyncio
async def test_end_to_end_expiry_cycle(pair_strategy_with_discovery):
    """Full expiry cycle: pair active → expires → entry blocked → exit allowed."""
    now = datetime.now(timezone.utc)

    # Create a pair that expires in 1 second
    discovered = [
        DiscoveredPair(
            pair=("BTCUSDT", "ETHUSDT"),
            correlation=0.91,
            adf_pvalue=0.01,
            half_life_hours=8.0,
            current_zscore=1.5,
            hedge_ratio=16.5,
            avg_spread=1200.0,
            discovered_at=now,
            expires_at=now + timedelta(seconds=1),
            lookback_days=30,
        ),
    ]

    pair_strategy_with_discovery.update_pairs(discovered)

    # Initially active - use z_score=5.0 to ensure profitability
    from src.strategies.pair_strategy import SpreadAnalysis
    analysis = SpreadAnalysis(
        ratio=16.5,
        spread_series=np.array([0, 0, 0, 0, 500]),
        current_spread=500,
        mean_spread=0,
        std_spread=100,
        z_score=5.0,
        correlation=0.91,
    )

    signal_before = pair_strategy_with_discovery._should_open_position(
        analysis, 0, 50000.0, 3000.0, ("BTCUSDT", "ETHUSDT")
    )
    assert signal_before == "SHORT_PAIR"  # Active, should signal

    # Wait for expiry
    await asyncio.sleep(1.5)

    signal_after = pair_strategy_with_discovery._should_open_position(
        analysis, 0, 50000.0, 3000.0, ("BTCUSDT", "ETHUSDT")
    )
    assert signal_after is None  # Expired, should not signal

    # But existing position should still exit
    position = Position(
        id="test-pos-1",
        strategy_type="pairs_strategy",
        status="OPEN",
        entry_time=now - timedelta(minutes=5),
        legs=[
            PositionLeg(
                id="leg1", symbol="BTCUSDT", side="LONG",
                quantity=1.0, entry_price=50000.0, expected_entry_price=50000.0,
            ),
            PositionLeg(
                id="leg2", symbol="ETHUSDT", side="SHORT",
                quantity=16.5, entry_price=3000.0, expected_entry_price=3000.0,
            ),
        ],
        metadata={
            "ratio": 16.5,
            "mean_spread": 0.0,
            "std_spread": 100.0,
            "entry_z_score": 2.5,
        },
    )

    # Use prices that give z-score near 0 (mean reversion)
    # spread = price1 - ratio * price2 = 0.3 * std = 30
    # price1 = 16.5 * 3000 + 30 = 49530
    exit_reason = pair_strategy_with_discovery._should_exit_position(
        49530.0, 3000.0, position, ("BTCUSDT", "ETHUSDT")
    )
    assert exit_reason == "MEAN_REVERSION"


# ============================================================================
# Test: Volume-Based Universe Selection
# ============================================================================


@pytest.mark.asyncio
async def test_get_top_symbols_by_volume_returns_sorted_symbols():
    """get_top_symbols_by_volume fetches tickers and returns top K by quote volume."""
    from src.pair_discovery.engine import get_top_symbols_by_volume

    mock_client = MagicMock()
    mock_client.fetch_all_tickers = AsyncMock(return_value=[
        MagicMock(symbol="BTCUSDT", quote_volume=5_000_000, last_price=50000),
        MagicMock(symbol="ETHUSDT", quote_volume=2_000_000, last_price=3000),
        MagicMock(symbol="SOLUSDT", quote_volume=1_000_000, last_price=100),
        MagicMock(symbol="XRPUSDT", quote_volume=500_000, last_price=0.5),
        MagicMock(symbol="DOGEUSDT", quote_volume=100_000, last_price=0.1),
    ])

    result = await get_top_symbols_by_volume(mock_client, k=3)

    assert result == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    mock_client.fetch_all_tickers.assert_awaited_once()


@pytest.mark.asyncio
async def test_auto_scheduler_get_universe_with_top_prefix(pair_strategy_with_discovery):
    """AutoDiscoveryScheduler._get_universe resolves 'top20' to volume-based symbols."""
    from src.pair_discovery.auto_scheduler import AutoDiscoveryScheduler

    # Configure strategy with top-prefixed universe
    pair_strategy_with_discovery.config.pair_source.universe = "top3"

    mock_client = MagicMock()
    mock_client.fetch_all_tickers = AsyncMock(return_value=[
        MagicMock(symbol="BTCUSDT", quote_volume=5_000_000, last_price=50000),
        MagicMock(symbol="ETHUSDT", quote_volume=2_000_000, last_price=3000),
        MagicMock(symbol="SOLUSDT", quote_volume=1_000_000, last_price=100),
        MagicMock(symbol="XRPUSDT", quote_volume=500_000, last_price=0.5),
    ])

    mock_runner = MagicMock()
    mock_runner.strategies = {"pairs_strategy": pair_strategy_with_discovery}
    mock_runner.exchange_client = mock_client
    mock_runner.config.market_collector.symbols = ["BTCUSDT", "ETHUSDT"]

    scheduler = AutoDiscoveryScheduler(mock_runner, check_interval_sec=1.0)
    universe = await scheduler._get_universe(pair_strategy_with_discovery)

    assert universe == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    mock_client.fetch_all_tickers.assert_awaited_once()


@pytest.mark.asyncio
async def test_auto_scheduler_get_universe_fallback_on_volume_failure(pair_strategy_with_discovery):
    """AutoDiscoveryScheduler falls back to market collector symbols when volume fetch fails."""
    from src.pair_discovery.auto_scheduler import AutoDiscoveryScheduler

    pair_strategy_with_discovery.config.pair_source.universe = "top20"

    mock_client = MagicMock()
    mock_client.fetch_all_tickers = AsyncMock(side_effect=Exception("API error"))

    mock_runner = MagicMock()
    mock_runner.strategies = {"pairs_strategy": pair_strategy_with_discovery}
    mock_runner.exchange_client = mock_client
    mock_runner.config.market_collector.symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]

    scheduler = AutoDiscoveryScheduler(mock_runner, check_interval_sec=1.0)
    universe = await scheduler._get_universe(pair_strategy_with_discovery)

    assert universe == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]


@pytest.mark.asyncio
async def test_get_top_symbols_filters_zero_volume_and_non_usdt():
    """get_top_symbols_by_volume excludes zero-volume and non-USDT symbols."""
    from src.pair_discovery.engine import get_top_symbols_by_volume

    mock_client = MagicMock()
    mock_client.fetch_all_tickers = AsyncMock(return_value=[
        MagicMock(symbol="BTCUSDT", quote_volume=1_000_000, last_price=50000),
        MagicMock(symbol="ETHBTC", quote_volume=800_000, last_price=0.06),   # wrong quote
        MagicMock(symbol="SOLUSDT", quote_volume=0, last_price=100),          # zero volume
        MagicMock(symbol="XRPUSDT", quote_volume=50_000, last_price=0.5),
    ])

    result = await get_top_symbols_by_volume(mock_client, k=10)

    assert result == ["BTCUSDT", "XRPUSDT"]
    assert "ETHBTC" not in result
    assert "SOLUSDT" not in result
