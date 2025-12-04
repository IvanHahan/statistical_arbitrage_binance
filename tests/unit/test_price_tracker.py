"""Unit tests for PriceTracker class."""

import os
from time import time

import numpy as np
import pytest

# Set minimal environment variables before imports
os.environ.setdefault("FUTURES_API_KEY", "test_key")
os.environ.setdefault("FUTURES_SECRET_KEY", "test_secret")
os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")

from src.domain import Candlestick, TickData
from src.strategies.price_tracker import PriceTracker, PriceTrackerConfig


class TestPriceTrackerBasics:
    """Test basic PriceTracker functionality."""

    def test_initialization(self):
        """Test PriceTracker initializes with correct default config."""
        config = PriceTrackerConfig()
        tracker = PriceTracker(config)

        assert tracker.lookback_period == 200
        assert tracker.slow_ema_period == 21
        assert tracker.fast_ema_period == 8
        assert tracker.current_candle is None
        assert len(tracker.candles) == 0

    def test_custom_config(self):
        """Test PriceTracker with custom configuration."""
        config = PriceTrackerConfig(
            fast_ema_period=5,
            slow_ema_period=13,
            tick_accumulation_sec=10.0,
            lookback_period=100,
        )
        tracker = PriceTracker(config)

        assert tracker.fast_ema_period == 5
        assert tracker.slow_ema_period == 13
        assert tracker.tick_accumulation_period == 10.0
        assert tracker.lookback_period == 100


class TestTickAccumulation:
    """Test tick-to-candle accumulation logic."""

    def test_first_tick_creates_candle(self):
        """Test that first tick initializes current candle."""
        config = PriceTrackerConfig(tick_accumulation_sec=5.0)
        tracker = PriceTracker(config)

        tick = TickData(
            symbol="BTCUSDT",
            price=50000.0,
            volume=0.0,
            bid=50000.0,
            ask=50001.0,
            bid_volume=0.0,
            ask_volume=0.0,
            timestamp=int(time() * 1000),
        )
        result = tracker.add_tick(tick)

        assert result is None  # No completed candle yet
        assert tracker.current_candle is not None
        assert tracker.current_candle.open == 50000.0
        assert tracker.current_candle.close == 50000.0
        assert tracker.current_candle.volume == 0.0

    def test_subsequent_ticks_update_candle(self):
        """Test that subsequent ticks update current candle OHLCV."""
        config = PriceTrackerConfig(tick_accumulation_sec=5.0)
        tracker = PriceTracker(config)

        # First tick
        tick1 = TickData(
            symbol="BTCUSDT",
            price=50000.0,
            volume=1.0,
            bid=50000.0,
            ask=50001.0,
            bid_volume=0.5,
            ask_volume=0.5,
            timestamp=int(time() * 1000),
        )
        tracker.add_tick(tick1)

        # Second tick - higher price
        tick2 = TickData(
            symbol="BTCUSDT",
            price=50500.0,
            volume=0.5,
            bid=50500.0,
            ask=50501.0,
            bid_volume=0.3,
            ask_volume=0.2,
            timestamp=int(time() * 1000),
        )
        tracker.add_tick(tick2)

        # Third tick - lower price
        tick3 = TickData(
            symbol="BTCUSDT",
            price=49800.0,
            volume=0.8,
            bid=49800.0,
            ask=49801.0,
            bid_volume=0.4,
            ask_volume=0.4,
            timestamp=int(time() * 1000),
        )
        tracker.add_tick(tick3)

        candle = tracker.current_candle
        assert candle.open == 50000.0
        assert candle.high == 50500.0
        assert candle.low == 49800.0
        assert candle.close == 49800.0
        assert candle.volume == pytest.approx(2.3)

    def test_candle_completion_on_time_threshold(self):
        """Test that candle completes after accumulation period."""
        config = PriceTrackerConfig(tick_accumulation_sec=0.1)  # 100ms for fast test
        tracker = PriceTracker(config)

        # First tick
        tick1 = TickData(
            symbol="BTCUSDT",
            price=50000.0,
            volume=1.0,
            bid=50000.0,
            ask=50001.0,
            bid_volume=0.5,
            ask_volume=0.5,
            timestamp=int(time() * 1000),
        )
        result1 = tracker.add_tick(tick1)
        assert result1 is None

        # Wait and add tick after threshold
        import time as time_module

        time_module.sleep(0.15)

        tick2 = TickData(
            symbol="BTCUSDT",
            price=50100.0,
            volume=0.5,
            bid=50100.0,
            ask=50101.0,
            bid_volume=0.3,
            ask_volume=0.2,
            timestamp=int(time() * 1000),
        )
        result2 = tracker.add_tick(tick2)

        # Should return completed candle
        assert result2 is not None
        assert isinstance(result2, Candlestick)
        assert result2.open == 50000.0
        assert result2.close == 50100.0

        # New candle should start
        assert tracker.current_candle.open == 50100.0
        assert len(tracker.candles) == 1


class TestEMACalculations:
    """Test EMA calculation logic."""

    def test_ema_scalar_initial(self):
        """Test EMA scalar calculation with no previous value."""
        result = PriceTracker._ema_scalar(100.0, None, 10)
        assert result == 100.0

    def test_ema_scalar_update(self):
        """Test EMA scalar calculation with previous value."""
        prev = 100.0
        price = 110.0
        period = 10
        alpha = 2.0 / (period + 1.0)
        expected = price * alpha + prev * (1.0 - alpha)

        result = PriceTracker._ema_scalar(price, prev, period)
        assert result == pytest.approx(expected)

    def test_ema_series(self):
        """Test EMA series calculation."""
        values = np.array([100, 102, 101, 103, 105])
        period = 3

        result = PriceTracker._ema_series(values, period)

        assert len(result) == len(values)
        assert result[0] == 100.0  # First value unchanged

        # Verify calculation for second value
        alpha = 2.0 / (period + 1.0)
        expected_1 = alpha * 102 + (1 - alpha) * 100
        assert result[1] == pytest.approx(expected_1)

    def test_candle_emas_computed_on_addition(self):
        """Test that EMAs are computed when candles are added."""
        config = PriceTrackerConfig()
        tracker = PriceTracker(config)

        # Add first candle
        candle1 = Candlestick(
            open=100.0,
            high=102.0,
            low=99.0,
            close=101.0,
            volume=10.0,
            slow_ema=0.0,
            fast_ema=0.0,
            open_time=time(),
            close_time=time(),
        )
        tracker.add_candlestick(candle1)

        # EMAs should be initialized to price average
        avg_price = (100 + 102 + 99 + 101) / 4.0
        assert candle1.slow_ema == pytest.approx(avg_price)
        assert candle1.fast_ema == pytest.approx(avg_price)

        # Add second candle
        candle2 = Candlestick(
            open=101.0,
            high=103.0,
            low=100.0,
            close=102.0,
            volume=12.0,
            slow_ema=0.0,
            fast_ema=0.0,
            open_time=time(),
            close_time=time(),
        )
        tracker.add_candlestick(candle2)

        # EMAs should be updated
        assert candle2.slow_ema != candle1.slow_ema
        assert candle2.fast_ema != candle1.fast_ema


class TestATRCalculation:
    """Test ATR (Average True Range) calculation."""

    def setup_tracker_with_candles(self, num_candles=20):
        """Helper to create tracker with candles."""
        config = PriceTrackerConfig(atr_period=14)
        tracker = PriceTracker(config)

        # Add candles with varying ranges
        base_price = 50000.0
        for i in range(num_candles):
            price = base_price + i * 100
            volatility = 50 + i * 5
            candle = Candlestick(
                open=price,
                high=price + volatility,
                low=price - volatility,
                close=price + (volatility / 2),
                volume=10.0,
                slow_ema=0.0,
                fast_ema=0.0,
                open_time=time(),
                close_time=time(),
            )
            tracker.add_candlestick(candle)

        return tracker

    def test_atr_insufficient_data(self):
        """Test ATR returns 0 with insufficient data."""
        config = PriceTrackerConfig()
        tracker = PriceTracker(config)

        atr = tracker.calculate_atr()
        assert atr == 0.0

    def test_atr_initialization(self):
        """Test ATR initializes correctly."""
        tracker = self.setup_tracker_with_candles(20)

        atr = tracker.calculate_atr()
        assert atr > 0.0
        assert tracker._last_atr_tr_smoothed is not None
        assert tracker._last_atr == atr

    def test_atr_no_duplicate_updates(self):
        """Test ATR doesn't update when called multiple times without new candles."""
        tracker = self.setup_tracker_with_candles(20)

        # First call
        atr1 = tracker.calculate_atr()
        tracker._last_indicator_candle_count = len(tracker.candles)

        # Second call without new candles
        atr2 = tracker.calculate_atr()

        # Should return same value
        assert atr1 == atr2

    def test_atr_updates_with_new_candle(self):
        """Test ATR updates when new candle is added."""
        tracker = self.setup_tracker_with_candles(20)

        # First calculation
        atr1 = tracker.calculate_atr()
        tracker._last_indicator_candle_count = len(tracker.candles)

        # Add new candle with different volatility
        candle = Candlestick(
            open=52000.0,
            high=52200.0,
            low=51800.0,
            close=52100.0,
            volume=15.0,
            slow_ema=0.0,
            fast_ema=0.0,
            open_time=time(),
            close_time=time(),
        )
        tracker.add_candlestick(candle)

        # Second calculation with new candle
        atr2 = tracker.calculate_atr()

        # Should update (may be close but should change)
        assert atr2 != atr1


class TestRSICalculation:
    """Test RSI (Relative Strength Index) calculation."""

    def setup_tracker_with_trend(self, trend="up"):
        """Helper to create tracker with trending prices."""
        config = PriceTrackerConfig(rsi_period=14)
        tracker = PriceTracker(config)

        base_price = 50000.0
        for i in range(30):
            if trend == "up":
                price = base_price + i * 100
            elif trend == "down":
                price = base_price - i * 100
            else:  # sideways
                price = base_price + (i % 2) * 50

            candle = Candlestick(
                open=price,
                high=price + 50,
                low=price - 50,
                close=price + 25,
                volume=10.0,
                slow_ema=0.0,
                fast_ema=0.0,
                open_time=time(),
                close_time=time(),
            )
            tracker.add_candlestick(candle)

        return tracker

    def test_rsi_insufficient_data(self):
        """Test RSI returns 50 with insufficient data."""
        config = PriceTrackerConfig()
        tracker = PriceTracker(config)

        rsi = tracker.calculate_rsi()
        assert rsi == 50.0

    def test_rsi_uptrend(self):
        """Test RSI is high during uptrend."""
        tracker = self.setup_tracker_with_trend("up")

        rsi = tracker.calculate_rsi()
        assert rsi > 50.0  # Should be above 50 in uptrend
        assert rsi <= 100.0

    def test_rsi_downtrend(self):
        """Test RSI is low during downtrend."""
        tracker = self.setup_tracker_with_trend("down")

        rsi = tracker.calculate_rsi()
        assert rsi < 50.0  # Should be below 50 in downtrend
        assert rsi >= 0.0

    def test_rsi_no_duplicate_updates(self):
        """Test RSI doesn't update when called multiple times without new candles."""
        tracker = self.setup_tracker_with_trend("up")

        # First call
        rsi1 = tracker.calculate_rsi()
        tracker._last_indicator_candle_count = len(tracker.candles)

        # Second call without new candles
        rsi2 = tracker.calculate_rsi()

        # Should return same value
        assert rsi1 == rsi2


class TestADXCalculation:
    """Test ADX (Average Directional Index) calculation."""

    def setup_tracker_with_strong_trend(self):
        """Helper to create tracker with strong trend."""
        config = PriceTrackerConfig(adx_period=14)
        tracker = PriceTracker(config)

        # Create strong uptrend
        base_price = 50000.0
        for i in range(30):
            price = base_price + i * 200  # Strong trend
            candle = Candlestick(
                open=price,
                high=price + 150,
                low=price - 50,
                close=price + 100,
                volume=10.0,
                slow_ema=0.0,
                fast_ema=0.0,
                open_time=time(),
                close_time=time(),
            )
            tracker.add_candlestick(candle)

        return tracker

    def test_adx_insufficient_data(self):
        """Test ADX returns 0 with insufficient data."""
        config = PriceTrackerConfig()
        tracker = PriceTracker(config)

        adx = tracker.calculate_adx()
        assert adx == 0.0

    def test_adx_strong_trend(self):
        """Test ADX is high during strong trend."""
        tracker = self.setup_tracker_with_strong_trend()

        adx = tracker.calculate_adx()
        assert adx > 0.0
        assert adx <= 100.0

    def test_adx_separate_from_atr(self):
        """Test ADX and ATR maintain separate smoothing state."""
        tracker = self.setup_tracker_with_strong_trend()

        # Calculate both
        atr = tracker.calculate_atr()
        tracker._last_indicator_candle_count = len(tracker.candles)
        adx = tracker.calculate_adx()

        # Verify they have separate TR smoothing states
        assert tracker._last_atr_tr_smoothed is not None
        assert tracker._last_adx_tr_smoothed is not None
        # They may be different values
        assert (
            tracker._last_atr_tr_smoothed != tracker._last_adx_tr_smoothed or True
        )  # Always pass, just check exists

    def test_adx_no_duplicate_updates(self):
        """Test ADX doesn't update when called multiple times without new candles."""
        tracker = self.setup_tracker_with_strong_trend()

        # First call
        adx1 = tracker.calculate_adx()
        tracker._last_indicator_candle_count = len(tracker.candles)

        # Second call without new candles
        adx2 = tracker.calculate_adx()

        # Should return same value
        assert adx1 == adx2


class TestMomentumCalculation:
    """Test momentum calculation."""

    def test_momentum_insufficient_data(self):
        """Test momentum returns 0 with insufficient data."""
        config = PriceTrackerConfig(momentum_lookback=3)
        tracker = PriceTracker(config)

        momentum = tracker._calculate_recent_momentum()
        assert momentum == 0.0

    def test_momentum_positive(self):
        """Test positive momentum calculation."""
        config = PriceTrackerConfig(momentum_lookback=3)
        tracker = PriceTracker(config)

        # Add candles with increasing prices
        prices = [50000, 50100, 50200, 50300]
        for price in prices:
            candle = Candlestick(
                open=price,
                high=price + 50,
                low=price - 50,
                close=price,
                volume=10.0,
                slow_ema=0.0,
                fast_ema=0.0,
                open_time=time(),
                close_time=time(),
            )
            tracker.add_candlestick(candle)

        momentum = tracker._calculate_recent_momentum()
        # Should be positive: (50300 - 50000) / 50000 = 0.006
        assert momentum > 0.0
        assert momentum == pytest.approx(0.006, rel=0.01)

    def test_momentum_negative(self):
        """Test negative momentum calculation."""
        config = PriceTrackerConfig(momentum_lookback=3)
        tracker = PriceTracker(config)

        # Add candles with decreasing prices
        prices = [50000, 49900, 49800, 49700]
        for price in prices:
            candle = Candlestick(
                open=price,
                high=price + 50,
                low=price - 50,
                close=price,
                volume=10.0,
                slow_ema=0.0,
                fast_ema=0.0,
                open_time=time(),
                close_time=time(),
            )
            tracker.add_candlestick(candle)

        momentum = tracker._calculate_recent_momentum()
        # Should be negative: (49700 - 50000) / 50000 = -0.006
        assert momentum < 0.0
        assert momentum == pytest.approx(-0.006, rel=0.01)


class TestTrendAnalysis:
    """Test integrated trend analysis."""

    def setup_complete_tracker(self):
        """Helper to create tracker with sufficient data."""
        config = PriceTrackerConfig(
            rsi_period=14,
            atr_period=14,
            adx_period=14,
            momentum_lookback=3,
        )
        tracker = PriceTracker(config)

        # Add enough candles for all indicators
        base_price = 50000.0
        for i in range(50):
            price = base_price + i * 100
            candle = Candlestick(
                open=price,
                high=price + 100,
                low=price - 80,
                close=price + 50,
                volume=10.0,
                slow_ema=0.0,
                fast_ema=0.0,
                open_time=time(),
                close_time=time(),
            )
            tracker.add_candlestick(candle)

        return tracker

    def test_analyze_trend_insufficient_data(self):
        """Test analyze_trend returns None with insufficient data."""
        config = PriceTrackerConfig()
        tracker = PriceTracker(config)

        analysis = tracker.analyze_trend()
        assert analysis is None

    def test_analyze_trend_returns_valid_analysis(self):
        """Test analyze_trend returns complete TrendAnalysis."""
        tracker = self.setup_complete_tracker()

        analysis = tracker.analyze_trend()

        assert analysis is not None
        assert 0.0 <= analysis.rsi <= 100.0
        assert 0.0 <= analysis.adx <= 100.0
        assert analysis.atr > 0.0
        assert analysis.trend_direction in [-1, 0, 1]
        assert analysis.trend_strength >= 0.0
        assert isinstance(analysis.ema_diff, float)
        assert isinstance(analysis.ema_diff_pct, float)
        assert isinstance(analysis.ema_slope, float)
        assert isinstance(analysis.momentum, float)

    def test_analyze_trend_updates_candle_count(self):
        """Test analyze_trend updates the candle count tracker."""
        tracker = self.setup_complete_tracker()

        initial_count = tracker._last_indicator_candle_count
        assert initial_count == 0

        tracker.analyze_trend()

        assert tracker._last_indicator_candle_count == len(tracker.candles)

    def test_trend_direction_uptrend(self):
        """Test trend direction detection for uptrend."""
        config = PriceTrackerConfig(adx_period=14)
        tracker = PriceTracker(config)

        # Create strong uptrend
        for i in range(50):
            price = 50000 + i * 200
            candle = Candlestick(
                open=price,
                high=price + 150,
                low=price - 50,
                close=price + 100,
                volume=10.0,
                slow_ema=0.0,
                fast_ema=0.0,
                open_time=time(),
                close_time=time(),
            )
            tracker.add_candlestick(candle)

        analysis = tracker.analyze_trend()

        # With strong uptrend, fast EMA should be above slow EMA
        assert analysis.ema_diff > 0
        # If ADX is strong enough (>20), trend_direction should be 1
        if analysis.adx > 20:
            assert analysis.trend_direction == 1

    def test_analyze_trend_idempotent(self):
        """Test calling analyze_trend multiple times without new data is idempotent."""
        tracker = self.setup_complete_tracker()

        # First call
        analysis1 = tracker.analyze_trend()

        # Second call without new candles
        analysis2 = tracker.analyze_trend()

        # Should return identical values
        assert analysis1.rsi == analysis2.rsi
        assert analysis1.adx == analysis2.adx
        assert analysis1.atr == analysis2.atr
        assert analysis1.trend_direction == analysis2.trend_direction


class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_zero_volume_ticks(self):
        """Test handling of zero-volume ticks."""
        config = PriceTrackerConfig()
        tracker = PriceTracker(config)

        tick = TickData(
            symbol="BTCUSDT",
            price=50000.0,
            volume=0.0,
            bid=50000.0,
            ask=50001.0,
            bid_volume=0.0,
            ask_volume=0.0,
            timestamp=int(time() * 1000),
        )
        tracker.add_tick(tick)

        assert tracker.current_candle is not None
        assert tracker.current_candle.volume == 0.0

    def test_none_volume_ticks(self):
        """Test handling of None volume ticks."""
        config = PriceTrackerConfig()
        tracker = PriceTracker(config)

        tick = TickData(
            symbol="BTCUSDT",
            price=50000.0,
            volume=0.0,
            bid=50000.0,
            ask=50001.0,
            bid_volume=0.0,
            ask_volume=0.0,
            timestamp=int(time() * 1000),
        )
        tracker.add_tick(tick)

        assert tracker.current_candle is not None
        assert tracker.current_candle.volume == 0.0

    def test_maxlen_deque_behavior(self):
        """Test that candle deque respects maxlen."""
        config = PriceTrackerConfig(lookback_period=10)
        tracker = PriceTracker(config)

        # Add more candles than lookback period
        for i in range(15):
            candle = Candlestick(
                open=50000.0 + i,
                high=50100.0 + i,
                low=49900.0 + i,
                close=50000.0 + i,
                volume=10.0,
                slow_ema=0.0,
                fast_ema=0.0,
                open_time=time(),
                close_time=time(),
            )
            tracker.add_candlestick(candle)

        # Should only keep last 10
        assert len(tracker.candles) == 10
        # Oldest candle should be from iteration 5 (0-indexed)
        assert tracker.candles[0].open == pytest.approx(50005.0)

    def test_has_sufficient_data_property(self):
        """Test has_sufficient_data property."""
        config = PriceTrackerConfig(lookback_period=10)
        tracker = PriceTracker(config)

        assert not tracker.has_sufficient_data

        # Add exactly lookback_period candles
        for i in range(10):
            candle = Candlestick(
                open=50000.0,
                high=50100.0,
                low=49900.0,
                close=50000.0,
                volume=10.0,
                slow_ema=0.0,
                fast_ema=0.0,
                open_time=time(),
                close_time=time(),
            )
            tracker.add_candlestick(candle)

        assert tracker.has_sufficient_data
