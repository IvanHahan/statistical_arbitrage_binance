"""Price tracking with EMA smoothing and tick accumulation.

Manages historical price buffers and running EMA calculation for real-time
trading strategies.
"""

import time
from collections import deque
from typing import Optional

import numpy as np

from src.domain import Candlestick, TickData


class PriceTracker:
    """Tracks prices with EMA smoothing and period-based accumulation.

    Maintains:
    - Historical raw prices
    - Historical EMA values
    - Running EMA for current accumulation period
    """

    def __init__(
        self,
        symbol: str,
        lookback_period: int,
        ema_period: int,
        tick_accumulation_period: float,
    ):
        """Initialize price tracker.

        Args:
            symbol: Symbol identifier (e.g., "BTCUSDT")
            lookback_period: Number of historical price points to keep
            ema_period: Period for exponential moving average
            tick_accumulation_period: Seconds to accumulate ticks before storage
        """
        self.symbol = symbol
        self.lookback_period = lookback_period
        self.ema_period = ema_period
        self.tick_accumulation_period = tick_accumulation_period

        # Historical buffers
        self.prices: deque = deque(maxlen=lookback_period)
        self.ema_values: deque = deque(maxlen=lookback_period)
        self.ema_initialized: bool = False

        # Current period tracking
        self.current_ema: Optional[float] = None
        self.tick_count: int = 0
        self.last_tick_time: float = time.time()

        # Current accumulation's OHLCV values
        self.current_open: Optional[float] = None
        self.current_high: Optional[float] = None
        self.current_low: Optional[float] = None
        self.current_close: Optional[float] = None
        self.current_volume: float = 0.0
        self.current_start_ts_ms: Optional[int] = None

        # Stored candlestick history (OHLCV)
        self.candles: deque = deque(maxlen=lookback_period)

    def add_tick(self, tick: TickData) -> Optional[Candlestick]:
        """Add a tick price and update running EMA.

        Args:
            price: Current tick price

        Returns:
            True if accumulation period elapsed and price was stored, False otherwise
        """
        current_time = time.time()

        # Normalize input to price/volume/timestamp
        price = float(tick.price)
        volume = float(tick.volume) if tick.volume is not None else 0.0
        timestamp_ms = int(tick.timestamp)
        # Initialize current OHLCV if first tick in this accumulation
        if self.current_open is None:
            self.current_open = price
            self.current_high = price
            self.current_low = price
            self.current_close = price
            self.current_volume = volume
            self.current_start_ts_ms = timestamp_ms
        else:
            # Update OHLCV
            self.current_high = max(self.current_high, price)
            self.current_low = min(self.current_low, price)
            self.current_close = price
            self.current_volume += volume

        # Update running EMA for current period
        if self.current_ema is None:
            # First tick in this period - initialize
            self.current_ema = price
        else:
            # Update running EMA using standard EMA formula
            alpha = 2 / (self.ema_period + 1)
            self.current_ema = price * alpha + self.current_ema * (1 - alpha)

        self.tick_count += 1

        # Check if accumulation period has elapsed
        if current_time - self.last_tick_time >= self.tick_accumulation_period:
            # Store current EMA in historical buffers
            stored_price = self.current_ema
            self.prices.append(stored_price)

            # Update historical EMA
            historical_ema = self._calculate_historical_ema(stored_price)
            self.ema_values.append(historical_ema)

            # Build candlestick for the elapsed period
            candle_ts = self.current_start_ts_ms or int(current_time * 1000)
            candle = Candlestick(
                timestamp=candle_ts,
                open=self.current_open or price,
                high=self.current_high or price,
                low=self.current_low or price,
                close=self.current_close or price,
                volume=self.current_volume or 0.0,
            )

            # Append to candlestick history
            self.candles.append(candle)

            # Reset for next period - start with current price
            self.current_ema = price
            self.tick_count = 0
            self.last_tick_time = current_time

            # Reset OHLCV state - prepare for next accumulation window
            self.current_open = None
            self.current_high = None
            self.current_low = None
            self.current_close = None
            self.current_volume = 0.0
            self.current_start_ts_ms = None

            return candle

        return None

    def add_candlestick(self, candle: Candlestick) -> None:
        """Add a historical candlestick directly.

        Args:
            candle: Candlestick to add
        """
        # Append candlestick to history
        self.candles.append(candle)

        # Use close price for EMA calculation
        stored_price = candle.close
        self.prices.append(stored_price)

        # Update historical EMA
        historical_ema = self._calculate_historical_ema(stored_price)
        self.ema_values.append(historical_ema)

    def _calculate_historical_ema(self, price: float) -> float:
        """Calculate and update historical EMA.

        EMA formula: EMA_t = price_t × α + EMA_(t-1) × (1 - α)
        where α = 2 / (period + 1)

        Args:
            price: New price to incorporate into EMA

        Returns:
            Updated EMA value
        """
        if not self.ema_initialized:
            # Initialize with SMA if enough data, otherwise use first price
            if len(self.prices) >= self.ema_period:
                recent_prices = list(self.prices)[-self.ema_period :]
                ema = float(np.mean(recent_prices))
            else:
                ema = price
            self.ema_initialized = True
            return ema

        # Standard EMA calculation
        alpha = 2 / (self.ema_period + 1)
        previous_ema = self.ema_values[-1] if self.ema_values else price
        ema = price * alpha + previous_ema * (1 - alpha)
        return ema

    def has_sufficient_data(self) -> bool:
        """Check if tracker has enough data for analysis.

        Requires both historical data AND current period data.

        Returns:
            True if sufficient data available
        """
        return len(self.prices) >= self.lookback_period and self.current_ema is not None

    def get_prices_with_current(self) -> np.ndarray:
        """Get all EMA prices including current period's running EMA.

        Returns:
            Array of historical EMA values + current running EMA
        """
        historical = np.array(self.ema_values)
        if self.current_ema is not None:
            return np.append(historical, self.current_ema)
        return historical

    def get_historical_prices(self) -> np.ndarray:
        """Get historical EMA prices only (excludes current period).

        Returns:
            Array of historical EMA values
        """
        return np.array(self.ema_values)

    def get_historical_candles(self) -> list[Candlestick]:
        """Return historical candlesticks (OHLCV) stored so far.

        Returns:
            List of Candlestick objects containing recent OHLCV periods
        """
        return list(self.candles)

    def get_latest_candle(self) -> Optional[Candlestick]:
        """Return the latest completed candlestick, if available."""
        if not self.candles:
            return None
        return self.candles[-1]

    def get_current_price(self) -> Optional[float]:
        """Get current period's running EMA.

        Returns:
            Current running EMA or None if no ticks in current period
        """
        return self.current_ema

    def get_buffer_size(self) -> int:
        """Get number of historical price points stored.

        Returns:
            Length of historical price buffer
        """
        # Historically this returned the number of raw prices stored; keep backward compat
        # but prefer the number of completed candlesticks for OHLCV tracking
        return len(self.prices)

    def __repr__(self) -> str:
        return (
            f"PriceTracker(symbol={self.symbol}, "
            f"buffer_size={len(self.prices)}/{self.lookback_period}, "
            f"current_ema={self.current_ema}, "
            f"ema_initialized={self.ema_initialized})"
        )
