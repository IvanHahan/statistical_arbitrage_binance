"""Market Data Collector for real-time WebSocket price feed ingestion.

Handles:
- Real-time WebSocket connections for crypto pairs
- Data validation and anomaly detection
- Time-series database storage (TimescaleDB)
- Event publishing via Redis Streams
- Graceful reconnection and error recovery
"""

from collections import deque
from typing import Dict, Optional

from src.domain import TickData

from .data_model import ValidationResult


class DataValidator:
    """Validates incoming market data and detects anomalies."""

    def __init__(
        self,
        z_score_threshold: float = 3.0,
        volume_spike_threshold: float = 3.0,
        max_price_jump_percent: float = 10.0,
        max_timestamp_gap_seconds: float = 5.0,
    ):
        """Initialize data validator.

        Args:
            z_score_threshold: Z-score threshold for outlier detection
            volume_spike_threshold: Volume spike multiplier threshold
            max_price_jump_percent: Maximum allowed price jump percentage
            max_timestamp_gap_seconds: Maximum allowed gap between updates
        """
        self.z_score_threshold = z_score_threshold
        self.volume_spike_threshold = volume_spike_threshold
        self.max_price_jump_percent = max_price_jump_percent
        self.max_timestamp_gap_seconds = max_timestamp_gap_seconds

        # Keep rolling windows for statistical calculations
        self.price_window: Dict[str, deque] = {}
        self.volume_window: Dict[str, deque] = {}
        self.timestamp_window: Dict[str, deque] = {}
        self.window_size = 20

    def validate(self, tick: TickData) -> ValidationResult:
        """Validate a tick and detect anomalies.

        Args:
            tick: The tick data to validate

        Returns:
            ValidationResult with is_valid flag and list of anomalies
        """
        anomalies = []
        quality_flags = {
            "price_valid": True,
            "volume_valid": True,
            "bid_ask_valid": True,
            "timestamp_valid": True,
        }

        # Initialize windows if needed
        if tick.symbol not in self.price_window:
            self.price_window[tick.symbol] = deque(maxlen=self.window_size)
            self.volume_window[tick.symbol] = deque(maxlen=self.window_size)
            self.timestamp_window[tick.symbol] = deque(maxlen=self.window_size)

        # Validate price
        if tick.price <= 0:
            anomalies.append("negative_or_zero_price")
            quality_flags["price_valid"] = False
        else:
            price_anomaly = self._check_price_anomaly(tick)
            if price_anomaly:
                anomalies.append(price_anomaly)
                quality_flags["price_valid"] = False

        # Validate volume
        if tick.volume < 0:
            anomalies.append("negative_volume")
            quality_flags["volume_valid"] = False
        else:
            volume_anomaly = self._check_volume_anomaly(tick)
            if volume_anomaly:
                anomalies.append(volume_anomaly)
                quality_flags["volume_valid"] = False

        # Validate bid/ask spread
        if tick.ask <= 0 or tick.bid <= 0 or tick.bid > tick.ask:
            anomalies.append("invalid_bid_ask_spread")
            quality_flags["bid_ask_valid"] = False

        # Validate timestamp
        timestamp_anomaly = self._check_timestamp_anomaly(tick)
        if timestamp_anomaly:
            anomalies.append(timestamp_anomaly)
            quality_flags["timestamp_valid"] = False

        # Update windows
        self.price_window[tick.symbol].append(tick.price)
        self.volume_window[tick.symbol].append(tick.volume)
        self.timestamp_window[tick.symbol].append(tick.timestamp)

        return ValidationResult(
            is_valid=len(anomalies) == 0,
            anomalies=anomalies,
            quality_flags=quality_flags,
        )

    def _check_price_anomaly(self, tick: TickData) -> Optional[str]:
        """Check for price anomalies using z-score."""
        prices = list(self.price_window[tick.symbol])

        if len(prices) < 3:
            return None

        # Calculate z-score
        mean_price = sum(prices) / len(prices)
        variance = sum((p - mean_price) ** 2 for p in prices) / len(prices)
        std_dev = variance**0.5

        if std_dev == 0:
            return None

        z_score = abs(tick.price - mean_price) / std_dev

        if z_score > self.z_score_threshold:
            return f"price_outlier_zscore_{z_score:.2f}"

        # Check for excessive price jump
        if prices:
            last_price = prices[-1]
            price_change_percent = abs(tick.price - last_price) / last_price * 100
            if price_change_percent > self.max_price_jump_percent:
                return f"excessive_price_jump_{price_change_percent:.2f}%"

        return None

    def _check_volume_anomaly(self, tick: TickData) -> Optional[str]:
        """Check for volume anomalies."""
        volumes = list(self.volume_window[tick.symbol])

        if len(volumes) < 3:
            return None

        mean_volume = sum(volumes) / len(volumes)

        if mean_volume == 0:
            return None

        spike_ratio = tick.volume / mean_volume

        if spike_ratio > self.volume_spike_threshold:
            return f"volume_spike_{spike_ratio:.2f}x"

        return None

    def _check_timestamp_anomaly(self, tick: TickData) -> Optional[str]:
        """Check for timestamp anomalies."""
        timestamps = list(self.timestamp_window[tick.symbol])

        if not timestamps:
            return None

        # Check for timestamp gap
        last_timestamp = timestamps[-1]
        gap_seconds = (tick.timestamp - last_timestamp).total_seconds()

        if gap_seconds > self.max_timestamp_gap_seconds:
            return f"timestamp_gap_{gap_seconds:.1f}s"

        # Check for backwards timestamp
        if gap_seconds < 0:
            return "backwards_timestamp"

        return None
