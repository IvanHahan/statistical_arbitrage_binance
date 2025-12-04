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


class PriceTrackerConfig(BaseModel):
    rsi_period: int = 14
    fast_ema_period: int = 12  # Fast EMA period
    slow_ema_period: int = 26
    lookback_period: int = 100
    adx_period: int = 14
    atr_period: int = 14
    tick_accumulation_sec: float = 300


class PriceTracker:
    def __init__(self, config: PriceTrackerConfig):
        self.lookback_period = config.lookback_period
        self.slow_ema_period = config.slow_ema_period
        self.fast_ema_period = config.fast_ema_period
        self.tick_accumulation_period = config.tick_accumulation_sec
        self.rsi_period = config.rsi_period
        self.adx_period = config.adx_period
        self.atr_period = config.atr_period

        self.current_candle: Optional[Candlestick] = None

        self.candles: Deque[Candlestick] = deque(maxlen=config.lookback_period)

    def add_tick(self, tick: TickData) -> Optional[Candlestick]:

        # Normalize input to price/volume/timestamp
        current_time = time()
        price = float(tick.price)
        volume = float(tick.volume) if tick.volume is not None else 0.0
        # Initialize current OHLCV if first tick in this accumulation
        if self.current_candle is None:
            self.current_candle = Candlestick(
                open=price,
                close=price,
                high=price,
                low=price,
                volume=volume,
                slow_ema=price,
                fast_ema=price,
                open_time=current_time,
                close_time=current_time,
            )
        else:
            # Update OHLCV
            self.current_candle.high = max(self.current_candle.high, price)
            self.current_candle.low = min(self.current_candle.low, price)
            self.current_candle.close = price
            self.current_candle.volume += volume
            self.current_candle.close_time = current_time

        if (
            self.current_candle.close_time - self.current_candle.open_time
        ) >= self.tick_accumulation_period:

            candle = self.current_candle
            self.add_candlestick(candle)

            # Reset OHLCV state - prepare for next accumulation window
            self.current_candle = Candlestick(
                open=price,
                close=price,
                high=price,
                low=price,
                volume=volume,
                slow_ema=price,
                fast_ema=price,
                open_time=current_time,
                close_time=current_time,
            )

            return candle

        return None

    def add_candlestick(self, candle: Candlestick):
        if self.candles:
            prev_candle: Candlestick = self.candles[-1]
            candle.slow_ema = self._calculate_ema(
                candle.avg, self.slow_ema_period, prev_candle.slow_ema
            )
            candle.fast_ema = self._calculate_ema(
                candle.avg, self.fast_ema_period, prev_candle.fast_ema
            )
        self.candles.append(candle)

    def _calculate_ema(self, price: float, ema_period: int, prev_ema: float) -> float:
        alpha = 2 / (ema_period + 1)
        ema = price * alpha + prev_ema * (1 - alpha)
        return ema

    @property
    def has_sufficient_data(self) -> bool:
        return len(self.candles) >= self.lookback_period

    @property
    def avg_prices(self) -> np.ndarray:
        return np.array([c.avg for c in self.candles])

    @property
    def current_price(self) -> Optional[float]:
        return self.current_candle.close

    def calculate_atr(self) -> float:
        if len(self.candles) < self.atr_period + 1:
            return 0.0

        candles = list(self.candles)[-self.atr_period - 1 :]
        high = np.array([c.high for c in candles])
        low = np.array([c.low for c in candles])
        close = np.array([c.close for c in candles])

        # True Range
        tr = np.maximum(
            high[1:] - low[1:],
            np.maximum(np.abs(high[1:] - close[:-1]), np.abs(low[1:] - close[:-1])),
        )

        return float(np.mean(tr))

    def calculate_rsi(self) -> float:
        prices = self.avg_prices
        if len(prices) < self.rsi_period + 1:
            return 50.0  # Neutral

        # Calculate price changes
        deltas = np.diff(prices)

        # Separate gains and losses
        gains = np.where(deltas > 0, deltas, 0)
        losses = np.where(deltas < 0, -deltas, 0)

        # Calculate average gain and loss (exponential)
        avg_gain = self._calculate_ema(gains, self.rsi_period)[-1]
        avg_loss = self._calculate_ema(losses, self.rsi_period)[-1]

        if avg_loss == 0:
            return 100.0

        rs = avg_gain / avg_loss
        rsi = 100 - (100 / (1 + rs))

        return float(np.clip(rsi, 0, 100))

    def calculate_adx(self) -> float:
        if len(self.candles) < self.adx_period + 1:
            return 0.0

        candles = list(self.candles)[-self.adx_period - 1 :]
        high = np.array([c.high for c in candles])
        low = np.array([c.low for c in candles])
        close = np.array([c.close for c in candles])

        # Calculate True Range
        tr = np.maximum(
            high[1:] - low[1:],
            np.maximum(np.abs(high[1:] - close[:-1]), np.abs(low[1:] - close[:-1])),
        )

        # Calculate +DM and -DM
        up_move = high[1:] - high[:-1]
        down_move = low[:-1] - low[1:]

        plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0)
        minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0)

        # Calculate smoothed values
        atr = np.mean(tr)
        plus_di = 100 * np.mean(plus_dm) / (atr + 1e-10)
        minus_di = 100 * np.mean(minus_dm) / (atr + 1e-10)

        # Calculate DX and ADX
        dx = 100 * np.abs(plus_di - minus_di) / (plus_di + minus_di + 1e-10)
        adx = float(dx)

        return float(np.clip(adx, 0, 100))

    def analyze_trend(self):
        if not self.has_sufficient_data:
            return None

        rsi = self.calculate_rsi()
        adx = self.calculate_adx()
        atr = self.calculate_atr()

        latest_candle = self.candles[-1]
        ema_diff = latest_candle.fast_ema - latest_candle.slow_ema
        ema_diff_pct = (
            (ema_diff / latest_candle.slow_ema) * 100
            if latest_candle.slow_ema != 0
            else 0
        )

        trend_direction = 0
        if ema_diff > 0:
            trend_direction = 1
        elif ema_diff < 0:
            trend_direction = -1

        trend_strength = adx

        return TrendAnalysis(
            rsi=rsi,
            adx=adx,
            atr=atr,
            ema_diff=ema_diff,
            ema_diff_pct=ema_diff_pct,
            trend_direction=trend_direction,
            trend_strength=trend_strength,
        )
