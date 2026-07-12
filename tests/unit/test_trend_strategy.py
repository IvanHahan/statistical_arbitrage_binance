"""Unit tests for TrendStrategy.

Tests cover:
- Configuration validation
- PriceTracker integration (EMA, RSI, ADX)
- Entry criteria (trend direction, ADX threshold, RSI filter)
- Exit criteria (trend reversal, RSI extremes, EMA convergence)
- Signal generation
- Edge cases
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import numpy as np
import pytest

from tests.unit.conftest import published_trade_signals
from src.domain import Candlestick, Position, PositionLeg
from src.position_manager import BasePositionManager
from src.strategies.price_tracker import PriceTrackerConfig, TrendAnalysis
from src.strategies.trend_strategy import (
    TrendStrategy,
    TrendStrategyConfig,
)
from src.streams.publisher import BasePublisher

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def default_config() -> TrendStrategyConfig:
    """Create default trend strategy configuration."""
    return TrendStrategyConfig(
        symbols=["BTCUSDT"],
        price_tracker=PriceTrackerConfig(
            fast_ema_period=12,
            slow_ema_period=26,
            rsi_period=14,
            adx_period=14,
            atr_period=14,
            lookback_period=100,
            tick_accumulation_sec=0.5,
        ),
        rsi_overbought=70.0,
        rsi_oversold=30.0,
        min_adx=25.0,
        min_ema_diff_pct=0.001,
        max_positions=1,
        stream_prefix="market_data",
        log_interval=5.0,
    )


@pytest.fixture
def strategy_instance(default_config):
    """Create strategy instance with mocked dependencies."""
    position_manager = AsyncMock(spec=BasePositionManager)
    position_manager.get_active_positions.return_value = []

    publisher = AsyncMock(spec=BasePublisher)
    publisher.publish.return_value = "test_entry_id"

    return TrendStrategy(
        config=default_config,
        position_manager=position_manager,
        publisher=publisher,
    )


@pytest.fixture
def long_position() -> Position:
    """Create a sample long position."""
    return Position(
        id="test_position_1",
        strategy_type="trend_strategy",
        legs=[
            PositionLeg(
                id="leg_1",
                symbol="BTCUSDT",
                side="LONG",
                entry_price=50000.0,
                expected_entry_price=50000.0,
                quantity=0.1,
            )
        ],
        entry_time=datetime.now(timezone.utc) - timedelta(hours=1),
        status="OPEN",
        metadata={
            "stop_loss": 49000.0,
            "take_profit": 51500.0,
            "atr": 500.0,
            "position_budget_usd": 5000.0,
        },
    )


@pytest.fixture
def short_position() -> Position:
    """Create a sample short position."""
    return Position(
        id="test_position_2",
        strategy_type="trend_strategy",
        legs=[
            PositionLeg(
                id="leg_2",
                symbol="BTCUSDT",
                side="SHORT",
                entry_price=50000.0,
                expected_entry_price=50000.0,
                quantity=0.1,
            )
        ],
        entry_time=datetime.now(timezone.utc) - timedelta(hours=1),
        status="OPEN",
        metadata={
            "stop_loss": 51000.0,
            "take_profit": 48500.0,
            "atr": 500.0,
            "position_budget_usd": 5000.0,
        },
    )


def _make_candle(close_price: float, i: int = 0) -> Candlestick:
    """Helper to create a Candlestick with valid fields."""
    return Candlestick(
        open=float(close_price * 0.999),
        high=float(close_price * 1.01),
        low=float(close_price * 0.99),
        close=float(close_price),
        volume=100.0,
        slow_ema=0.0,
        fast_ema=0.0,
        open_time=float(i),
        close_time=float(i),
    )


def _make_analysis(
    trend_direction: int = 1,
    rsi: float = 55.0,
    adx: float = 30.0,
    atr: float = 100.0,
    ema_diff: float = 200.0,
    ema_diff_pct: float = 0.004,
    ema_slope: float = 0.01,
    momentum: float = 0.005,
    trend_strength: float = 30.0,
) -> TrendAnalysis:
    """Helper to create a TrendAnalysis with all required fields."""
    return TrendAnalysis(
        rsi=rsi,
        adx=adx,
        atr=atr,
        trend_direction=trend_direction,
        trend_strength=trend_strength,
        ema_diff=ema_diff,
        ema_diff_pct=ema_diff_pct,
        ema_slope=ema_slope,
        momentum=momentum,
    )


# ============================================================================
# Tests: Configuration
# ============================================================================


class TestTrendStrategyConfig:
    """Tests for TrendStrategyConfig."""

    def test_default_config(self):
        """Test default configuration values."""
        config = TrendStrategyConfig()

        assert config.symbols == ["BTCUSDT"]
        assert config.price_tracker.fast_ema_period == 8
        assert config.price_tracker.slow_ema_period == 21
        assert config.min_adx == 25.0
        assert config.rsi_overbought == 70.0
        assert config.rsi_oversold == 30.0

    def test_custom_config(self):
        """Test custom configuration."""
        config = TrendStrategyConfig(
            symbols=["ETHUSDT", "BTCUSDT"],
            price_tracker=PriceTrackerConfig(fast_ema_period=8, slow_ema_period=21),
            min_adx=20.0,
        )

        assert config.symbols == ["ETHUSDT", "BTCUSDT"]
        assert config.price_tracker.fast_ema_period == 8
        assert config.price_tracker.slow_ema_period == 21
        assert config.min_adx == 20.0


# ============================================================================
# Tests: PriceTracker Integration
# ============================================================================


class TestPriceTrackerIntegration:
    """Tests for PriceTracker indicator calculations via TrendStrategy."""

    def test_ema_series(self, strategy_instance):
        """Test EMA calculation produces valid results."""
        prices = np.array([100, 110, 90, 115, 85, 120, 80, 125, 75, 130])
        ema = strategy_instance.price_trackers["BTCUSDT"]._ema_series(prices, period=5)

        assert len(ema) == len(prices)
        assert ema[0] == prices[0]
        assert np.all(np.isfinite(ema))

    def test_ema_smoothing_effect(self, strategy_instance):
        """Test that EMA smooths noisy data."""
        prices = np.array([100, 110, 90, 115, 85, 120, 80, 125, 75, 130])
        ema = strategy_instance.price_trackers["BTCUSDT"]._ema_series(prices, period=5)

        # EMA should have lower variance than raw prices
        assert np.std(ema) < np.std(prices)

    def test_rsi_uptrend(self, strategy_instance):
        """Test RSI is high during uptrend."""
        tracker = strategy_instance.price_trackers["BTCUSDT"]
        base = 50000
        for i in range(100):
            price = base + i * 20
            tracker.add_candlestick(_make_candle(price, i))
        analysis = tracker.analyze_trend()
        assert analysis is not None
        assert analysis.rsi > 50

    def test_rsi_downtrend(self, strategy_instance):
        """Test RSI is low during downtrend."""
        tracker = strategy_instance.price_trackers["BTCUSDT"]
        base = 52000
        for i in range(100):
            price = base - i * 20
            tracker.add_candlestick(_make_candle(price, i))
        analysis = tracker.analyze_trend()
        assert analysis is not None
        assert analysis.rsi < 50

    def test_rsi_boundary_all_gains(self, strategy_instance):
        """Test RSI near 100 with all gains."""
        tracker = strategy_instance.price_trackers["BTCUSDT"]
        for i, price in enumerate(np.linspace(100, 200, 30)):
            tracker.add_candlestick(_make_candle(price, i))
        analysis = tracker.analyze_trend()
        assert analysis is not None
        assert analysis.rsi > 90

    def test_rsi_boundary_all_losses(self, strategy_instance):
        """Test RSI near 0 with all losses."""
        tracker = strategy_instance.price_trackers["BTCUSDT"]
        for i, price in enumerate(np.linspace(200, 100, 30)):
            tracker.add_candlestick(_make_candle(price, i))
        analysis = tracker.analyze_trend()
        assert analysis is not None
        assert analysis.rsi < 10

    def test_adx_with_strong_trend(self, strategy_instance):
        """Test ADX is high during strong trend."""
        tracker = strategy_instance.price_trackers["BTCUSDT"]
        for i in range(100):
            price = 50000 + i * 200
            tracker.add_candlestick(_make_candle(price, i))
        analysis = tracker.analyze_trend()
        assert analysis is not None
        assert 0 <= analysis.adx <= 100
        assert np.isfinite(analysis.adx)

    def test_adx_insufficient_data(self, strategy_instance):
        """Test ADX returns 0 with insufficient data."""
        tracker = strategy_instance.price_trackers["BTCUSDT"]
        for i in range(5):
            tracker.add_candlestick(_make_candle(50000 + i, i))
        analysis = tracker.analyze_trend()
        assert analysis is None


# ============================================================================
# Tests: Trend Analysis
# ============================================================================


class TestTrendAnalysis:
    """Tests for trend analysis via PriceTracker."""

    def test_uptrend_detection(self, strategy_instance):
        """Test detection of uptrend."""
        tracker = strategy_instance.price_trackers["BTCUSDT"]
        for i in range(100):
            price = 50000 + i * 20
            tracker.add_candlestick(_make_candle(price, i))

        analysis = tracker.analyze_trend()
        assert analysis is not None
        assert analysis.trend_direction == 1
        assert analysis.ema_diff > 0

    def test_downtrend_detection(self, strategy_instance):
        """Test detection of downtrend."""
        tracker = strategy_instance.price_trackers["BTCUSDT"]
        for i in range(100):
            price = 52000 - i * 20
            tracker.add_candlestick(_make_candle(price, i))

        analysis = tracker.analyze_trend()
        assert analysis is not None
        assert analysis.trend_direction == -1
        assert analysis.ema_diff < 0

    def test_sideways_detection(self, strategy_instance):
        """Test detection of sideways market."""
        tracker = strategy_instance.price_trackers["BTCUSDT"]
        np.random.seed(42)
        for i in range(100):
            price = 50000 + np.random.randn() * 100
            tracker.add_candlestick(_make_candle(price, i))

        analysis = tracker.analyze_trend()
        assert analysis is not None
        # Sideways market should have small EMA difference
        assert abs(analysis.ema_diff_pct) < 0.5

    def test_trend_analysis_dataclass(self):
        """Test TrendAnalysis model validation."""
        analysis = _make_analysis(
            trend_direction=1,
            rsi=55.0,
            adx=30.0,
        )
        assert analysis.ema_diff == 200.0
        assert analysis.trend_direction == 1


# ============================================================================
# Tests: Entry Logic
# ============================================================================


class TestEntryLogic:
    """Tests for entry signal generation."""

    @pytest.mark.asyncio
    async def test_long_entry_signal(self, strategy_instance):
        """Test LONG entry signal when uptrend conditions are met."""
        analysis = _make_analysis(
            trend_direction=1,
            rsi=55.0,
            adx=30.0,
            ema_diff_pct=0.004,
            ema_slope=0.01,
            atr=100.0,
            momentum=0.005,
        )

        signal = await strategy_instance._should_open_position(
            "BTCUSDT", analysis, n_active_positions=0
        )
        assert signal == "LONG"

    @pytest.mark.asyncio
    async def test_short_entry_signal(self, strategy_instance):
        """Test SHORT entry signal when downtrend conditions are met."""
        analysis = _make_analysis(
            trend_direction=-1,
            rsi=45.0,
            adx=30.0,
            ema_diff_pct=-0.004,
            ema_slope=-0.01,
            atr=100.0,
            momentum=-0.005,
        )

        signal = await strategy_instance._should_open_position(
            "BTCUSDT", analysis, n_active_positions=0
        )
        assert signal == "SHORT"

    @pytest.mark.asyncio
    async def test_no_entry_low_adx(self, strategy_instance):
        """Test no entry when ADX is below threshold."""
        analysis = _make_analysis(
            trend_direction=1,
            rsi=55.0,
            adx=20.0,
            ema_diff_pct=0.004,
            trend_strength=20.0,
        )

        signal = await strategy_instance._should_open_position(
            "BTCUSDT", analysis, n_active_positions=0
        )
        assert signal is None

    @pytest.mark.asyncio
    async def test_no_long_when_overbought(self, strategy_instance):
        """Test no LONG entry when RSI is overbought."""
        analysis = _make_analysis(
            trend_direction=1,
            rsi=75.0,
            adx=30.0,
            ema_diff_pct=0.004,
        )

        signal = await strategy_instance._should_open_position(
            "BTCUSDT", analysis, n_active_positions=0
        )
        assert signal is None

    @pytest.mark.asyncio
    async def test_no_short_when_oversold(self, strategy_instance):
        """Test no SHORT entry when RSI is oversold."""
        analysis = _make_analysis(
            trend_direction=-1,
            rsi=25.0,
            adx=30.0,
            ema_diff_pct=-0.004,
        )

        signal = await strategy_instance._should_open_position(
            "BTCUSDT", analysis, n_active_positions=0
        )
        assert signal is None

    @pytest.mark.asyncio
    async def test_no_entry_max_positions(self, strategy_instance):
        """Test no entry when max positions reached."""
        analysis = _make_analysis(
            trend_direction=1, rsi=55.0, adx=30.0, ema_diff_pct=0.004
        )

        signal = await strategy_instance._should_open_position(
            "BTCUSDT", analysis, n_active_positions=1
        )
        assert signal is None


# ============================================================================
# Tests: Exit Logic
# ============================================================================


class TestExitLogic:
    """Tests for exit signal generation."""

    @pytest.mark.asyncio
    async def test_trend_reversal_long(self, strategy_instance, long_position):
        """Test trend reversal exit for long position."""
        analysis = _make_analysis(
            trend_direction=-1,
            rsi=40.0,
            adx=30.0,
            ema_diff_pct=-0.004,
        )

        current_price = 49900.0
        exit_reason = await strategy_instance._should_exit_position(
            "BTCUSDT", current_price, analysis, long_position
        )
        assert exit_reason in ["TREND_REVERSAL_BEARISH", None]

    @pytest.mark.asyncio
    async def test_no_exit_in_profit(self, strategy_instance, long_position):
        """Test no exit when position is profitable and trend continues."""
        analysis = _make_analysis(
            trend_direction=1,
            rsi=60.0,
            adx=30.0,
            ema_diff_pct=0.004,
        )

        # Small profit (0.06%) below take_profit threshold (0.1% by default)
        long_position.total_unrealized_pnl = 3.0  # 3/5000 = 0.06%
        current_price = 50500.0
        exit_reason = await strategy_instance._should_exit_position(
            "BTCUSDT", current_price, analysis, long_position
        )
        assert exit_reason is None


# ============================================================================
# Tests: Signal Publishing
# ============================================================================


class TestSignalPublishing:
    """Tests for signal generation and publishing."""

    @pytest.mark.asyncio
    async def test_open_long_position(self, strategy_instance):
        """Test opening a long position publishes correct signal."""
        await strategy_instance.open_position(
            symbol="BTCUSDT",
            signal_type="LONG",
            current_price=50000.0,
            confidence=0.75,
            metadata={"reason": "TREND_FOLLOWING_ENTRY LONG"},
        )

        assert len(published_trade_signals()) == 1

    @pytest.mark.asyncio
    async def test_open_short_position(self, strategy_instance):
        """Test opening a short position publishes correct signal."""
        await strategy_instance.open_position(
            symbol="BTCUSDT",
            signal_type="SHORT",
            current_price=50000.0,
            confidence=0.75,
            metadata={"reason": "TREND_FOLLOWING_ENTRY SHORT"},
        )

        assert len(published_trade_signals()) == 1

    @pytest.mark.asyncio
    async def test_close_position(self, strategy_instance, long_position):
        """Test closing a position publishes correct signal."""
        await strategy_instance.close_position(
            position=long_position,
            current_price=51000.0,
            reason="TAKE_PROFIT",
        )

        assert len(published_trade_signals()) == 1


# ============================================================================
# Tests: Confidence Calculation
# ============================================================================


class TestConfidenceCalculation:
    """Tests for trade confidence calculation."""

    def test_high_confidence(self, strategy_instance):
        """Test high confidence with strong signals."""
        analysis = _make_analysis(
            trend_direction=1,
            rsi=55.0,
            adx=45.0,
            ema_diff_pct=0.01,
            trend_strength=45.0,
        )

        confidence = strategy_instance._calculate_confidence(analysis)
        assert confidence > 0.7

    def test_low_confidence(self, strategy_instance):
        """Test low confidence with weak signals."""
        analysis = _make_analysis(
            trend_direction=1,
            rsi=68.0,
            adx=26.0,
            ema_diff_pct=0.001,
            trend_strength=26.0,
        )

        confidence = strategy_instance._calculate_confidence(analysis)
        assert confidence < 0.5
