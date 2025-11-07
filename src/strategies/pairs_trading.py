"""Pairs trading strategy implementation using correlation and z-score analysis."""

from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Optional

import numpy as np

from src.data.redis_client import get_redis_client
from src.monitoring.metrics import trading_signal_count
from src.strategies.base_strategy import BaseStrategy, SignalType, StrategySignal
from src.utils.logging import logger


@dataclass
class PairPrice:
    """Price data for a trading pair."""

    symbol: str
    price: float
    timestamp: datetime


class PairsStrategy(BaseStrategy):
    """Statistical arbitrage pairs trading strategy.

    Implements mean reversion trading on correlated pairs (BTCUSDT/ETHUSDT).
    Calculates rolling correlation and z-score of the spread to identify
    mean reversion opportunities.

    Algorithm:
    1. Maintain rolling window of prices for both symbols
    2. Calculate correlation coefficient between pair prices
    3. Compute normalized spread (z-score) between pair prices
    4. Generate signals when z-score crosses thresholds:
       - BUY signal: z-score < -entry_threshold (pair undervalued)
       - SELL signal: z-score > entry_threshold (pair overvalued)
       - EXIT signal: z-score crosses exit_threshold (reversion)

    Configuration:
        pair: [symbol1, symbol2] - Trading pair
        lookback_period: int - Number of ticks for rolling window
        correlation_threshold: float - Min correlation to trade (0-1)
        zscore_entry: float - Z-score threshold for entry (>0)
        zscore_exit: float - Z-score threshold for exit (>0, < entry)
        min_correlation: float - Minimum correlation to generate signals

    Risk Management:
        - Requires configurable correlation threshold
        - Limits position sizing based on signal confidence
        - Logs all signal calculations for audit trail
    """

    def __init__(self, config: Dict):
        """Initialize pairs trading strategy.

        Args:
            config: Strategy config with pair, lookback, thresholds, etc.

        Raises:
            ValueError: If config missing required fields
        """
        super().__init__(config)

        # Validate config
        required_fields = [
            "pair",
            "lookback_period",
            "zscore_entry",
            "zscore_exit",
            "min_correlation",
        ]
        for field in required_fields:
            if field not in config:
                raise ValueError(f"Missing required config field: {field}")

        self.pair = tuple(config["pair"])  # e.g., ("BTCUSDT", "ETHUSDT")
        self.lookback_period = config["lookback_period"]
        self.zscore_entry = config["zscore_entry"]
        self.zscore_exit = config["zscore_exit"]
        self.min_correlation = config.get("min_correlation", 0.7)

        # Validate thresholds
        if self.zscore_exit >= self.zscore_entry:
            raise ValueError(
                f"zscore_exit ({self.zscore_exit}) must be < "
                f"zscore_entry ({self.zscore_entry})"
            )

        # Price history buffers (FIFO)
        self.prices: Dict[str, deque] = {
            symbol: deque(maxlen=self.lookback_period) for symbol in self.pair
        }

        # State tracking
        self.last_signal: Optional[SignalType] = None
        self.last_signal_time: Optional[datetime] = None
        self.signal_count = 0

        logger.info(
            f"PairsStrategy initialized for {self.pair[0]}/{self.pair[1]} "
            f"with lookback={self.lookback_period}, "
            f"zscore_entry={self.zscore_entry}, "
            f"min_correlation={self.min_correlation}"
        )

    async def on_tick(self, symbol: str, tick_data: Dict) -> None:
        """Process incoming tick data.

        Updates price buffers and analyzes for trading signals.

        Args:
            symbol: Symbol with new tick (e.g., "BTCUSDT")
            tick_data: Tick data with 'price' and 'timestamp' keys
        """
        if symbol not in self.pair:
            logger.debug(f"Ignoring tick for non-tracked symbol: {symbol}")
            return

        try:
            price = float(tick_data.get("price"))
            timestamp = tick_data.get("timestamp", datetime.utcnow())

            # Add to price history
            self.prices[symbol].append(price)

            logger.debug(
                f"Updated price buffer for {symbol}: "
                f"{len(self.prices[symbol])}/{self.lookback_period} ticks"
            )

            # Only analyze once we have enough data for both symbols
            if self._has_sufficient_data():
                await self.analyze(tick_data)

        except (ValueError, KeyError) as e:
            logger.error(f"Error processing tick for {symbol}: {e}")

    async def analyze(self, market_data: Dict) -> Optional[StrategySignal]:
        """Analyze current market state and generate signal.

        Args:
            market_data: Current market data (used for timestamp)

        Returns:
            StrategySignal if signal generated, None otherwise
        """
        try:
            # Get current prices
            symbol1, symbol2 = self.pair
            prices1 = list(self.prices[symbol1])
            prices2 = list(self.prices[symbol2])

            if len(prices1) < 2 or len(prices2) < 2:
                logger.debug("Insufficient data for analysis")
                return None

            # Calculate correlation
            correlation = np.corrcoef(prices1, prices2)[0, 1]

            # Check correlation threshold
            if np.isnan(correlation):
                logger.warning(f"Invalid correlation (NaN) for {symbol1}/{symbol2}")
                return None

            if correlation < self.min_correlation:
                logger.debug(
                    f"Correlation {correlation:.3f} < threshold "
                    f"{self.min_correlation}, skipping signal"
                )
                return None

            # Calculate z-score of the spread
            # Normalize both series and compute spread
            norm_prices1 = np.array(prices1)
            norm_prices2 = np.array(prices2)

            # Standardize to same scale (z-score normalization)
            z_prices1 = (norm_prices1 - np.mean(norm_prices1)) / (
                np.std(norm_prices1) + 1e-10
            )
            z_prices2 = (norm_prices2 - np.mean(norm_prices2)) / (
                np.std(norm_prices2) + 1e-10
            )

            # Calculate spread and its z-score
            spread = z_prices1 - z_prices2
            z_score = (spread[-1] - np.mean(spread)) / (np.std(spread) + 1e-10)

            logger.debug(
                f"Analysis: correlation={correlation:.3f}, "
                f"z_score={z_score:.3f}, "
                f"last_signal={self.last_signal}"
            )

            # Generate signal based on z-score
            signal_type = self._determine_signal(z_score)

            if signal_type is not None:
                # Calculate confidence based on correlation and z-score magnitude
                correlation_confidence = min(1.0, correlation / self.min_correlation)
                zscore_confidence = min(1.0, abs(z_score) / self.zscore_entry)
                confidence = correlation_confidence * 0.5 + zscore_confidence * 0.5

                signal = StrategySignal(
                    signal=signal_type,
                    pair=self.pair,
                    z_score=z_score,
                    correlation=correlation,
                    timestamp=datetime.utcnow(),
                    confidence=confidence,
                    metadata={
                        "spread_mean": float(np.mean(spread)),
                        "spread_std": float(np.std(spread)),
                        "price_ratio": float(prices1[-1] / prices2[-1]),
                    },
                )

                if self.validate_signal(signal):
                    logger.info(
                        f"Generated {signal_type.value} signal: "
                        f"correlation={correlation:.3f}, "
                        f"z_score={z_score:.3f}, "
                        f"confidence={confidence:.2f}"
                    )
                    await self._publish_signal(signal)
                    self.last_signal = signal_type
                    self.last_signal_time = signal.timestamp
                    self.signal_count += 1

                    # Emit Prometheus metric
                    try:
                        trading_signal_count.labels(signal_type=signal_type.value).inc()
                    except Exception as e:
                        logger.warning(f"Failed to record signal metric: {e}")

                    return signal

        except Exception as e:
            logger.error(f"Error during analysis: {e}", exc_info=True)

        return None

    def _has_sufficient_data(self) -> bool:
        """Check if we have enough price data to analyze.

        Returns:
            True if both symbols have minimum lookback data
        """
        symbol1, symbol2 = self.pair
        return (
            len(self.prices[symbol1]) >= self.lookback_period
            and len(self.prices[symbol2]) >= self.lookback_period
        )

    def _determine_signal(self, z_score: float) -> Optional[SignalType]:
        """Determine trading signal from z-score.

        Logic:
        - BUY when z_score drops below -entry_threshold
          (pair significantly undervalued relative to mean)
        - SELL when z_score rises above entry_threshold
          (pair significantly overvalued relative to mean)
        - EXIT when z_score crosses exit_threshold
          (mean reversion opportunity closing)

        Args:
            z_score: Current z-score of the spread

        Returns:
            SignalType if signal triggered, None otherwise
        """
        # No signal if insufficient z-score magnitude
        if abs(z_score) < self.zscore_exit:
            return None

        # Entry signals
        if z_score < -self.zscore_entry:
            return SignalType.BUY  # Pair undervalued
        elif z_score > self.zscore_entry:
            return SignalType.SELL  # Pair overvalued

        # Could add exit logic here (e.g., when last_signal != HOLD)
        # For now, only generate entry signals

        return None

    async def _publish_signal(self, signal: StrategySignal) -> None:
        """Publish signal to Redis Streams.

        Args:
            signal: StrategySignal to publish
        """
        try:
            redis_client = await get_redis_client()
            if redis_client is None:
                logger.warning("Redis not available, signal not published")
                return

            # Format signal data
            signal_data = {
                "signal": signal.signal.value,
                "pair": f"{signal.pair[0]}/{signal.pair[1]}",
                "z_score": str(signal.z_score),
                "correlation": str(signal.correlation),
                "confidence": str(signal.confidence),
                "timestamp": signal.timestamp.isoformat(),
                "metadata": str(signal.metadata),
            }

            # Publish to Redis Stream
            stream_key = f"market_data:signals"
            await redis_client.xadd(stream_key, signal_data)
            logger.debug(f"Published signal to {stream_key}")

        except Exception as e:
            logger.error(f"Error publishing signal: {e}")

    def get_metrics(self) -> Dict:
        """Get strategy metrics and state.

        Returns:
            Dict with metrics including signal counts, buffers, state
        """
        return {
            "strategy": self.strategy_name,
            "pair": self.pair,
            "buffer_sizes": {symbol: len(self.prices[symbol]) for symbol in self.pair},
            "last_signal": self.last_signal.value if self.last_signal else None,
            "signal_count": self.signal_count,
            "last_signal_time": (
                self.last_signal_time.isoformat() if self.last_signal_time else None
            ),
        }
