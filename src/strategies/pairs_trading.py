"""Pairs trading strategy implementation using correlation and z-score analysis."""

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, Optional

import numpy as np

from src.data.operations import ActivePairsCRUD
from src.data.redis_client import get_redis_client
from src.monitoring.metrics import trading_signal_count
from src.strategies.base_strategy import (
    BaseStrategy,
    PairLeg,
    SignalType,
    StrategySignal,
)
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
        self.max_holding_period = config.get("max_holding_period", 86400)  # Default 24h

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
        self.active_pair_id: Optional[str] = None  # Track if we have an open pair

        logger.info(
            f"PairsStrategy initialized for {self.pair[0]}/{self.pair[1]} "
            f"with lookback={self.lookback_period}, "
            f"zscore_entry={self.zscore_entry}, "
            f"zscore_exit={self.zscore_exit}, "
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
            timestamp = tick_data.get("timestamp", datetime.now(timezone.utc))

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
            prices1 = np.array(prices1)
            prices2 = np.array(prices2)

            # Check for existing active pair and reuse beta if available
            has_active_pair, entry_time, existing_beta = await self._check_active_pair()

            # Estimate hedge ratio: use existing beta from active pair if available
            if existing_beta is not None:
                beta = existing_beta
                logger.debug(f"Reusing beta from active pair: {beta:.4f}")
            else:
                # Calculate new beta via linear regression
                beta, _ = np.polyfit(prices2, prices1, 1)
                logger.debug(f"Calculated new beta: {beta:.4f}")

            # Compute spread and rolling z-score
            spread = prices1 - beta * prices2
            window = min(len(spread), 100)
            spread_window = spread[-window:]
            z_score = (spread_window[-1] - np.mean(spread_window)) / (
                np.std(spread_window) + 1e-10
            )

            logger.debug(
                f"Analysis: correlation={correlation:.3f}, "
                f"z_score={z_score:.3f}, "
                f"last_signal={self.last_signal}, "
                f"active_pair_id={self.active_pair_id}, "
                f"beta={beta:.4f} (reused={existing_beta is not None})"
            )

            # Generate signal based on z-score and pair state
            signal_result = await self._determine_signal(
                z_score, has_active_pair, entry_time
            )

            # Handle both 3-tuple (entry) and 4-tuple (exit with reason) returns
            if len(signal_result) == 4:
                signal_type, leg1, leg2, exit_reason = signal_result
            else:
                signal_type, leg1, leg2 = signal_result
                exit_reason = None

            if signal_type is not None:
                # Calculate confidence based on correlation and z-score magnitude
                correlation_confidence = min(1.0, correlation / self.min_correlation)
                zscore_confidence = min(1.0, abs(z_score) / self.zscore_entry)
                confidence = correlation_confidence * 0.5 + zscore_confidence * 0.5

                # Build metadata
                metadata = {
                    "spread_mean": float(np.mean(spread)),
                    "spread_std": float(np.std(spread)),
                    "price_ratio": float(prices1[-1] / prices2[-1]),
                    "beta": float(beta),
                }

                # Add exit_reason for PAIR_EXIT signals
                if exit_reason is not None:
                    metadata["exit_reason"] = exit_reason

                signal = StrategySignal(
                    signal=signal_type,
                    pair=self.pair,
                    z_score=z_score,
                    correlation=correlation,
                    timestamp=datetime.now(timezone.utc),
                    confidence=confidence,
                    leg1=leg1,
                    leg2=leg2,
                    pair_id=(
                        self.active_pair_id
                        if signal_type == SignalType.PAIR_EXIT
                        else None
                    ),
                    metadata=metadata,
                )

                if self.validate_signal(signal):
                    logger.info(
                        f"Generated {signal_type.value} signal: "
                        f"correlation={correlation:.3f}, "
                        f"z_score={z_score:.3f}, "
                        f"confidence={confidence:.2f}, "
                        f"leg1={leg1.symbol if leg1 else None}:{leg1.side if leg1 else None}, "
                        f"leg2={leg2.symbol if leg2 else None}:{leg2.side if leg2 else None}"
                    )
                    await self._publish_signal(signal)
                    self.last_signal = signal_type
                    self.last_signal_time = signal.timestamp
                    self.signal_count += 1

                    # Track active pair ID for entry signals
                    # Note: For PAIR_EXIT, we keep active_pair_id until _check_active_pair()
                    # confirms the pair is closed in the database (prevents race conditions)
                    if signal_type == SignalType.PAIR_ENTRY:
                        self.active_pair_id = str(signal.pair_id)

                    # Emit Prometheus metric
                    try:
                        # Use pair symbols for the metric label
                        symbol_label = f"{symbol1}/{symbol2}"
                        trading_signal_count.labels(
                            symbol=symbol_label, signal_type=signal_type.value
                        ).inc()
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

    async def _check_active_pair(
        self,
    ) -> tuple[bool, Optional[datetime], Optional[float]]:
        """Check if an active pair exists for these symbols.

        Returns:
            Tuple of (has_active_pair, entry_time, beta)
            - has_active_pair: True if active pair exists
            - entry_time: Entry timestamp if pair exists, None otherwise
            - beta: Hedge ratio from active pair entry, None if no active pair
        """
        try:
            symbol1, symbol2 = self.pair
            active_pair = await ActivePairsCRUD.check_active_pair_exists(
                symbol1, symbol2
            )

            entry_time = None
            beta = None
            # Update internal state
            if active_pair and not self.active_pair_id:
                # Found active pair we weren't tracking
                pair_data = await ActivePairsCRUD.get_active_pair_by_symbols(
                    symbol1, symbol2, status="OPEN"
                )
                if pair_data:
                    self.active_pair_id = str(pair_data["pair_id"])
                    entry_time = pair_data.get("entry_time")
                    beta = (
                        float(pair_data["beta"])
                        if pair_data.get("beta") is not None
                        else None
                    )
                    logger.info(
                        f"Found existing active pair: {self.active_pair_id}, beta={beta}"
                    )
            elif active_pair and self.active_pair_id:
                # We're tracking an active pair, verify it still exists with same ID
                pair_data = await ActivePairsCRUD.get_active_pair_by_symbols(
                    symbol1, symbol2, status="OPEN"
                )
                if pair_data:
                    db_pair_id = str(pair_data["pair_id"])
                    if db_pair_id != self.active_pair_id:
                        logger.warning(
                            f"Pair ID mismatch: tracking {self.active_pair_id} "
                            f"but DB has {db_pair_id}. Syncing to DB value."
                        )
                        self.active_pair_id = db_pair_id
                    entry_time = pair_data.get("entry_time")
                    beta = (
                        float(pair_data["beta"])
                        if pair_data.get("beta") is not None
                        else None
                    )
                else:
                    # Active pair exists per check_active_pair_exists but query returned None
                    # This shouldn't happen, but handle defensively
                    logger.warning(
                        f"Active pair check returned True but query found nothing. "
                        f"Clearing tracked pair_id {self.active_pair_id}"
                    )
                    self.active_pair_id = None
            elif not active_pair and self.active_pair_id:
                # Strategy thinks it has an active pair but database says no
                # This can happen if:
                # 1. Database insert failed (orphaned pair)
                # 2. Pair was closed externally
                # 3. Pair expired/timed out
                logger.warning(
                    f"Pair ID {self.active_pair_id} tracked locally but NOT in database. "
                    f"Possible orphaned pair. Clearing local state."
                )
                self.active_pair_id = None

            return active_pair, entry_time, beta
        except Exception as e:
            logger.error(f"Error checking active pair: {e}")
            return False, None, None

    async def _determine_signal(
        self,
        z_score: float,
        has_active_pair: bool,
        entry_time: Optional[datetime] = None,
    ) -> tuple[Optional[SignalType], Optional[PairLeg], Optional[PairLeg]]:
        """Determine trading signal from z-score and pair state.

        Logic:
        - PAIR_ENTRY when no active pair and z-score crosses entry threshold:
          - z_score < -entry_threshold: BUY symbol1 + SELL symbol2 (pair undervalued)
          - z_score > entry_threshold: SELL symbol1 + BUY symbol2 (pair overvalued)
        - PAIR_EXIT when active pair exists and:
          - Time-based: holding period > max_holding_period (takes priority)
          - Mean reversion: abs(z_score) < exit_threshold

        Args:
            z_score: Current z-score of the spread
            has_active_pair: Whether an active pair exists
            entry_time: Entry timestamp of active pair (if exists)

        Returns:
            Tuple of (SignalType, leg1, leg2) if signal triggered, (None, None, None) otherwise
        """
        symbol1, symbol2 = self.pair

        # Exit signal: Check time-based exit first (priority)
        if has_active_pair and entry_time:
            # Handle timezone-aware vs naive datetime comparison
            current_time = datetime.now(timezone.utc)
            if entry_time.tzinfo is None:
                # entry_time is naive, make it aware
                current_time = current_time.replace(tzinfo=None)

            holding_period = (current_time - entry_time).total_seconds()
            if holding_period > self.max_holding_period:
                logger.info(
                    f"Time-based exit: holding_period={holding_period:.0f}s > "
                    f"max_holding_period={self.max_holding_period}s"
                )
                # Exit signals reverse the entry: close both legs
                # Execution engine will determine exact sides based on active_pairs record
                # Store exit_reason in metadata for execution engine
                leg1 = PairLeg(
                    symbol=symbol1, side="SELL"
                )  # Placeholder, engine determines
                leg2 = PairLeg(
                    symbol=symbol2, side="BUY"
                )  # Placeholder, engine determines
                # Return with exit_reason marker
                return (SignalType.PAIR_EXIT, leg1, leg2, "TIMEOUT")

        # Exit signal: Mean reversion detected
        if has_active_pair and abs(z_score) < self.zscore_exit:
            logger.debug(
                f"Mean reversion exit: z_score={z_score:.3f} < exit_threshold={self.zscore_exit}"
            )
            # Exit signals reverse the entry: close both legs
            # Execution engine will determine exact sides based on active_pairs record
            leg1 = PairLeg(
                symbol=symbol1, side="SELL"
            )  # Placeholder, engine determines
            leg2 = PairLeg(symbol=symbol2, side="BUY")  # Placeholder, engine determines
            # Return with exit_reason marker
            return (SignalType.PAIR_EXIT, leg1, leg2, "MEAN_REVERSION")

        # Entry signal: New pair opportunity
        if not has_active_pair:
            if z_score < -self.zscore_entry:
                # Pair undervalued: BUY symbol1, SELL symbol2
                logger.debug(
                    f"Entry signal (undervalued): z_score={z_score:.3f} < "
                    f"-entry_threshold={-self.zscore_entry}"
                )
                leg1 = PairLeg(symbol=symbol1, side="BUY")
                leg2 = PairLeg(symbol=symbol2, side="SELL")
                return SignalType.PAIR_ENTRY, leg1, leg2

            elif z_score > self.zscore_entry:
                # Pair overvalued: SELL symbol1, BUY symbol2
                logger.debug(
                    f"Entry signal (overvalued): z_score={z_score:.3f} > "
                    f"entry_threshold={self.zscore_entry}"
                )
                leg1 = PairLeg(symbol=symbol1, side="SELL")
                leg2 = PairLeg(symbol=symbol2, side="BUY")
                return SignalType.PAIR_ENTRY, leg1, leg2

        # No signal
        return None, None, None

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

            # Add pair-specific fields
            if signal.is_pair_signal():
                signal_data["pair_id"] = str(signal.pair_id)
                if signal.leg1:
                    signal_data["leg1_symbol"] = signal.leg1.symbol
                    signal_data["leg1_side"] = signal.leg1.side
                    if signal.leg1.quantity:
                        signal_data["leg1_quantity"] = str(signal.leg1.quantity)
                    if signal.leg1.price:
                        signal_data["leg1_price"] = str(signal.leg1.price)
                if signal.leg2:
                    signal_data["leg2_symbol"] = signal.leg2.symbol
                    signal_data["leg2_side"] = signal.leg2.side
                    if signal.leg2.quantity:
                        signal_data["leg2_quantity"] = str(signal.leg2.quantity)
                    if signal.leg2.price:
                        signal_data["leg2_price"] = str(signal.leg2.price)

            # Publish to Redis Stream
            stream_key = f"market_data:signals"
            await redis_client.xadd(stream_key, signal_data)
            logger.debug(f"Published {signal.signal.value} signal to {stream_key}")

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
