from collections import deque
from time import time
from typing import Deque, Optional

import numpy as np
from pydantic import BaseModel

from src.domain import Candlestick, TickData


class TrendAnalysis(BaseModel):
    rsi: float
    adx: float
    atr: float
    trend_direction: int
    trend_strength: float
    ema_diff: float
    ema_diff_pct: float
    ema_slope: float
    momentum: float


class PriceTrackerConfig(BaseModel):
    # Trend indicators
    fast_ema_period: int = 8  # Fast EMA reacts to micro-momentum
    slow_ema_period: int = 21  # Slow EMA captures underlying trend

    # Candle accumulation
    tick_accumulation_sec: float = (
        10.0  # Candle length (seconds), larger than pure scalping
    )

    # Historical data
    lookback_period: int = 200  # ~200 candles for short-term trend analysis

    # Filters for stability & fee-aware trading
    min_ema_distance_pct: float = (
        0.15  # Only trade if fast EMA is 0.15% above/below slow EMA
    )

    # Volatility & momentum filters
    atr_period: int = 14  # Average True Range for volatility check
    volatility_threshold_multiplier: float = 0.8  # Only trade if ATR > 0.8 * avg ATR
    momentum_lookback: int = 3  # Look at last N candles for momentum
    min_momentum_pct: float = 0.2  # Only enter if momentum > 0.2%

    # RSI / ADX for optional additional filtering
    rsi_period: int = 14
    adx_period: int = 14


class PriceTracker:
    def __init__(self, config: PriceTrackerConfig):
        self.config = config

        self.lookback_period = config.lookback_period
        self.slow_ema_period = config.slow_ema_period
        self.fast_ema_period = config.fast_ema_period
        self.tick_accumulation_period = config.tick_accumulation_sec
        self.rsi_period = config.rsi_period
        self.adx_period = config.adx_period
        self.atr_period = config.atr_period
        self.momentum_lookback = config.momentum_lookback

        # Current accumulating candle (wall-clock times)
        self.current_candle: Optional[Candlestick] = None

        # Completed candles
        self.candles: Deque[Candlestick] = deque(maxlen=self.lookback_period)

        # internal state for ADX/ATR/RSI smoothing (store last smoothed values)
        self._last_atr: Optional[float] = None
        self._last_atr_tr_smoothed: Optional[float] = None  # TR smoothing for ATR
        self._last_plus_dm: Optional[float] = None
        self._last_minus_dm: Optional[float] = None
        self._last_adx_tr_smoothed: Optional[float] = None  # TR smoothing for ADX
        self._last_dx_ema: Optional[float] = None  # for ADX smoothing
        self._last_avg_gain: Optional[float] = None  # for RSI Wilder smoothing
        self._last_avg_loss: Optional[float] = None

        # Track last candle count to detect when to update indicators
        self._last_indicator_candle_count: int = 0

    # -------------------------
    # Tick -> Candle accumulation
    # -------------------------
    def add_tick(self, tick: TickData) -> Optional[Candlestick]:
        """
        Add a raw tick. Returns a completed Candle if the accumulation window closed,
        otherwise None.
        """
        current_time = time()
        price = float(tick.price)
        volume = float(tick.volume) if tick.volume is not None else 0.0

        if self.current_candle is None:
            # initialize candle with zero volume (then add this tick's volume)
            self.current_candle = Candlestick(
                open=price,
                high=price,
                low=price,
                close=price,
                volume=0.0,
                slow_ema=0.0,
                fast_ema=0.0,
                open_time=current_time,
                close_time=current_time,
            )

        # update candle OHLCV
        c = self.current_candle
        c.high = max(c.high, price)
        c.low = min(c.low, price)
        c.close = price
        c.volume = (c.volume or 0.0) + volume
        c.close_time = current_time

        # check if accumulation interval elapsed (wall-clock seconds)
        if (c.close_time - c.open_time) >= self.tick_accumulation_period:
            completed = c
            # add to history (will compute EMAs inside add_candlestick)
            self.add_candlestick(completed)

            # create new candle starting now
            # (reset volume to 0 because future ticks will fill it)
            self.current_candle = Candlestick(
                open=price,
                high=price,
                low=price,
                close=price,
                volume=0.0,
                slow_ema=0.0,
                fast_ema=0.0,
                open_time=current_time,
                close_time=current_time,
            )
            return completed

        return None

    # -------------------------
    # EMA helpers
    # -------------------------
    @staticmethod
    def _ema_scalar(price: float, prev_ema: Optional[float], period: int) -> float:
        """
        Compute single-step EMA value. If prev_ema is None, return price as initial EMA.
        """
        if prev_ema is None:
            return price
        alpha = 2.0 / (period + 1.0)
        return price * alpha + prev_ema * (1.0 - alpha)

    @staticmethod
    def _ema_series(values: np.ndarray, period: int) -> np.ndarray:
        """
        Vectorized-like EMA for an array of values. Returns array of same length.
        Uses standard EMA (alpha = 2/(N+1)), seed = first value.
        """
        if len(values) == 0:
            return np.array([])
        alpha = 2.0 / (period + 1.0)
        out = np.empty_like(values, dtype=float)
        out[0] = values[0]
        for i in range(1, len(values)):
            out[i] = alpha * values[i] + (1 - alpha) * out[i - 1]
        return out

    # -------------------------
    # Add candlestick + compute EMAs (stateful)
    # -------------------------
    def add_candlestick(self, candle: Candlestick) -> None:
        """
        Append completed candle and compute stateful fast/slow EMAs
        on a chosen price measure.
        We use OHLC average (O+H+L+C)/4 by default to smooth noise.
        """
        # compute representative price for the candle
        price = (candle.open + candle.high + candle.low + candle.close) / 4.0
        # determine previous ema states
        if self.candles:
            prev = self.candles[-1]
            prev_slow = prev.slow_ema if getattr(prev, "slow_ema", None) else None
            prev_fast = prev.fast_ema if getattr(prev, "fast_ema", None) else None
        else:
            prev_slow = None
            prev_fast = None

        candle.slow_ema = self._ema_scalar(price, prev_slow, self.slow_ema_period)
        candle.fast_ema = self._ema_scalar(price, prev_fast, self.fast_ema_period)

        # append to deque after EMAs computed
        self.candles.append(candle)

    # -------------------------
    # Price arrays / properties
    # -------------------------
    def get_buffer_size(self) -> int:
        """Return the number of completed candles in the buffer."""
        return len(self.candles)

    @property
    def has_sufficient_data(self) -> bool:
        return len(self.candles) >= self.lookback_period

    @property
    def close_prices(self) -> np.ndarray:
        return np.array([c.close for c in self.candles], dtype=float)

    @property
    def avg_prices(self) -> np.ndarray:
        return np.array(
            [(c.open + c.high + c.low + c.close) / 4.0 for c in self.candles],
            dtype=float,
        )

    @property
    def current_price(self) -> Optional[float]:
        return None if self.current_candle is None else self.current_candle.close

    def _calculate_recent_momentum(self) -> float:
        candles = list(self.candles)[-self.momentum_lookback - 1 :]
        if len(candles) < self.momentum_lookback + 1:
            return 0.0

        start_price = candles[0].close
        end_price = candles[-1].close

        momentum_pct = (end_price - start_price) / start_price
        return momentum_pct

    # -------------------------
    # ATR (Wilder smoothing)
    # -------------------------
    def calculate_atr(self) -> float:
        """
        ATR with Wilder smoothing. Returns latest ATR (float).
        If not enough candles, returns simple mean of TRs available or 0.0 if none.
        """
        n = self.atr_period
        if len(self.candles) < 2:
            return 0.0

        highs = np.array([c.high for c in self.candles], dtype=float)
        lows = np.array([c.low for c in self.candles], dtype=float)
        closes = np.array([c.close for c in self.candles], dtype=float)

        tr = np.maximum(
            highs[1:] - lows[1:],
            np.maximum(np.abs(highs[1:] - closes[:-1]), np.abs(lows[1:] - closes[:-1])),
        )

        if len(tr) == 0:
            return 0.0

        # If we don't yet have a smoothed ATR state,
        # compute initial ATR as mean of first n TRs (or mean of available)
        if self._last_atr_tr_smoothed is None:
            if len(tr) >= n:
                init = float(np.mean(tr[-n:]))
            else:
                init = float(np.mean(tr))
            self._last_atr_tr_smoothed = init
            self._last_atr = init
            return init

        # Only update if new candles have been added since last calculation
        if len(self.candles) > self._last_indicator_candle_count:
            # Wilder smoothing: ATR_t = (ATR_prev*(n-1) + TR_current) / n
            latest_tr = float(tr[-1])
            smoothed = (self._last_atr_tr_smoothed * (n - 1) + latest_tr) / n
            self._last_atr_tr_smoothed = smoothed
            self._last_atr = smoothed

        return self._last_atr if self._last_atr is not None else 0.0

    # -------------------------
    # RSI (Wilder)
    # -------------------------
    def calculate_rsi(self) -> float:
        """
        RSI using Wilder smoothing. Uses close prices.
        Returns RSI in [0,100]. If not enough data, returns 50.0
        """
        n = self.rsi_period
        prices = self.close_prices
        if len(prices) < n + 1:
            return 50.0

        deltas = np.diff(prices)
        gains = np.where(deltas > 0, deltas, 0.0)
        losses = np.where(deltas < 0, -deltas, 0.0)

        # For Wilder smoothing, compute initial avg_gain/loss
        # as simple mean of first n values
        if self._last_avg_gain is None or self._last_avg_loss is None:
            if len(gains) >= n:
                init_avg_gain = float(np.mean(gains[-n:]))
                init_avg_loss = float(np.mean(losses[-n:]))
            else:
                init_avg_gain = float(np.mean(gains))
                init_avg_loss = float(np.mean(losses))
            self._last_avg_gain = init_avg_gain
            self._last_avg_loss = init_avg_loss
        elif len(self.candles) > self._last_indicator_candle_count:
            # Only update if new candles have been added
            latest_gain = float(gains[-1])
            latest_loss = float(losses[-1])
            self._last_avg_gain = (self._last_avg_gain * (n - 1) + latest_gain) / n
            self._last_avg_loss = (self._last_avg_loss * (n - 1) + latest_loss) / n

        if self._last_avg_loss == 0:
            return 100.0
        rs = self._last_avg_gain / (self._last_avg_loss + 1e-12)
        rsi = 100.0 - (100.0 / (1.0 + rs))
        return float(np.clip(rsi, 0.0, 100.0))

    # -------------------------
    # ADX (Wilder) - correct implementation
    # -------------------------
    def calculate_adx(self) -> float:
        """
        Compute ADX using classic procedure with Wilder smoothing.
        Returns ADX (0..100). If not enough data, returns 0.0
        """
        n = self.adx_period
        if len(self.candles) < n + 1:
            return 0.0

        highs = np.array([c.high for c in self.candles], dtype=float)
        lows = np.array([c.low for c in self.candles], dtype=float)
        closes = np.array([c.close for c in self.candles], dtype=float)

        # True Range series
        tr = np.maximum(
            highs[1:] - lows[1:],
            np.maximum(np.abs(highs[1:] - closes[:-1]), np.abs(lows[1:] - closes[:-1])),
        )

        up_move = highs[1:] - highs[:-1]
        down_move = lows[:-1] - lows[1:]

        plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
        minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

        # Smooth TR, +DM, -DM using Wilder smoothing.
        # We'll perform incremental smoothing using stored states;
        # if missing, initialize from last n values.
        if (
            self._last_adx_tr_smoothed is None
            or self._last_plus_dm is None
            or self._last_minus_dm is None
        ):
            # initialize with mean of last n if available
            if len(tr) >= n:
                start_tr = float(np.sum(tr[-n:]))
                start_plus = float(np.sum(plus_dm[-n:]))
                start_minus = float(np.sum(minus_dm[-n:]))
                # Wilder initial-smoothed values are usually simply the sum
                # of first n TR/+DM/-DM (some implementations use mean)
                self._last_adx_tr_smoothed = start_tr / n
                self._last_plus_dm = start_plus / n
                self._last_minus_dm = start_minus / n
            else:
                self._last_adx_tr_smoothed = float(np.mean(tr))
                self._last_plus_dm = float(np.mean(plus_dm))
                self._last_minus_dm = float(np.mean(minus_dm))
        elif len(self.candles) > self._last_indicator_candle_count:
            # Only update if new candles have been added
            latest_tr = float(tr[-1])
            latest_plus = float(plus_dm[-1])
            latest_minus = float(minus_dm[-1])

            self._last_adx_tr_smoothed = (
                self._last_adx_tr_smoothed * (n - 1) + latest_tr
            ) / n
            self._last_plus_dm = (self._last_plus_dm * (n - 1) + latest_plus) / n
            self._last_minus_dm = (self._last_minus_dm * (n - 1) + latest_minus) / n

        # DI values
        plus_di = 100.0 * (self._last_plus_dm / (self._last_adx_tr_smoothed + 1e-12))
        minus_di = 100.0 * (self._last_minus_dm / (self._last_adx_tr_smoothed + 1e-12))

        # DX
        dx = 100.0 * (abs(plus_di - minus_di) / (plus_di + minus_di + 1e-12))

        # ADX smoothing: Wilder EMA of DX; initialize if missing
        if self._last_dx_ema is None:
            # find recent DX values to initialize
            # (use mean of last n dx values if possible)
            # For simplicity, initialize with current dx
            self._last_dx_ema = dx
        elif len(self.candles) > self._last_indicator_candle_count:
            # Only update if new candles have been added
            self._last_dx_ema = (self._last_dx_ema * (n - 1) + dx) / n

        adx = float(np.clip(self._last_dx_ema, 0.0, 100.0))
        return adx

    # -------------------------
    # Trend analysis (final fusion)
    # -------------------------
    def analyze_trend(self) -> Optional[TrendAnalysis]:
        """
        Return TrendAnalysis if enough data, else None.
        """
        if (
            len(self.candles)
            < max(self.rsi_period, self.atr_period, self.adx_period) + 1
        ):
            return None

        rsi = self.calculate_rsi()
        atr = self.calculate_atr()
        adx = self.calculate_adx()

        latest = self.candles[-1]
        prev = self.candles[-2] if len(self.candles) >= 2 else latest

        # use EMAs computed on candle addition
        ema_diff = float(latest.fast_ema - latest.slow_ema)
        ema_diff_pct = float((ema_diff / (latest.slow_ema + 1e-12)) * 100.0)

        # ema slope over last candle (fast EMA change)
        ema_slope = float(latest.fast_ema - prev.fast_ema)

        trend_direction = 0
        if ema_diff > 0 and adx > 20:  # require some ADX to trust direction
            trend_direction = 1
        elif ema_diff < 0 and adx > 20:
            trend_direction = -1

        trend_strength = float(adx)

        analysis = TrendAnalysis(
            rsi=float(rsi),
            adx=float(adx),
            atr=float(atr),
            trend_direction=int(trend_direction),
            trend_strength=float(trend_strength),
            ema_diff=float(ema_diff),
            ema_diff_pct=float(ema_diff_pct),
            ema_slope=float(ema_slope),
            momentum=self._calculate_recent_momentum(),
        )

        # Update candle count tracker after all indicators calculated
        self._last_indicator_candle_count = len(self.candles)

        return analysis
