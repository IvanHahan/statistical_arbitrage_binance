"""Price tracking with EMA smoothing and tick accumulation.

Manages historical price buffers and running EMA calculation for real-time
trading strategies.
"""

import time
from collections import deque
from typing import Optional

import numpy as np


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

    def add_tick(self, price: float) -> bool:
        """Add a tick price and update running EMA.

        Args:
            price: Current tick price

        Returns:
            True if accumulation period elapsed and price was stored, False otherwise
        """
        current_time = time.time()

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

            # Reset for next period - start with current price
            self.current_ema = price
            self.tick_count = 0
            self.last_tick_time = current_time

            return True

        return False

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
        return len(self.prices)

    def __repr__(self) -> str:
        return (
            f"PriceTracker(symbol={self.symbol}, "
            f"buffer_size={len(self.prices)}/{self.lookback_period}, "
            f"current_ema={self.current_ema}, "
            f"ema_initialized={self.ema_initialized})"
        )
