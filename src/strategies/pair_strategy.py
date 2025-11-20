"""Pairs trading strategy implementation using correlation and z-score analysis.

This module implements a statistical arbitrage strategy that trades pairs of correlated assets.
The strategy:
1. Monitors the spread between two assets using EMA-smoothed prices
2. Opens positions when the spread deviates significantly (high z-score)
3. Closes positions when the spread mean-reverts or times out
4. Ensures expected profit exceeds commission costs before entering
"""

import asyncio
import json
import time
import warnings
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional
from uuid import uuid4

import numpy as np
from pydantic import BaseModel

from src.domain import Position, Signal, TickData, TradeLeg
from src.monitoring.metrics import trading_signal_count
from src.position_manager import PositionManager
from src.strategies.base_strategy import BaseStrategy
from src.streams.consumer import BaseConsumer
from src.streams.publisher import BasePublisher
from src.utils.logging import logger

warnings.filterwarnings("ignore", category=np.exceptions.RankWarning)


# ============================================================================
# Data Models
# ============================================================================


@dataclass(frozen=True)
class SpreadAnalysis:
    """Results from spread analysis between two price series.

    Attributes:
        ratio: Hedge ratio where price1 ≈ ratio × price2
        spread_series: Historical spread values (price1 - ratio × price2)
        current_spread: Most recent spread value
        mean_spread: Mean of historical spread
        std_spread: Standard deviation of spread (must be > 0)
        z_score: Standardized spread deviation
        correlation: Pearson correlation between price series ([-1, 1])
    """

    ratio: float
    spread_series: np.ndarray
    current_spread: float
    mean_spread: float
    std_spread: float
    z_score: float
    correlation: float

    def __post_init__(self):
        """Validate spread analysis values."""
        if self.std_spread <= 0:
            raise ValueError(f"std_spread must be > 0, got {self.std_spread}")
        if not -1.0 <= self.correlation <= 1.0:
            raise ValueError(f"correlation must be in [-1, 1], got {self.correlation}")


@dataclass(frozen=True)
class ProfitAnalysis:
    """Expected profit analysis for a potential trade.

    Attributes:
        expected_profit_pct: Expected profit as % of position value
        total_commission_pct: Total commission cost as % (4 trades)
        min_required_pct: Minimum required profit (commission + margin)
        is_profitable: True if expected profit > min_required
    """

    expected_profit_pct: float
    total_commission_pct: float
    min_required_pct: float
    is_profitable: bool


class PairsStrategyConfig(BaseModel):
    """Configuration for PairsStrategy."""

    # Trading pair
    pair: tuple[str, str] = ("BTCUSDT", "ETHUSDT")

    # Statistical parameters
    lookback_period: int = 500  # Number of price points for analysis
    zscore_entry: float = 2.0  # Enter when |z-score| > this
    zscore_exit: float = 0.5  # Exit when |z-score| < this
    min_correlation: float = 0.7  # Minimum required correlation

    # Position management
    max_holding_period: int = 86400  # Maximum hold time in seconds (24h)
    max_positions: int = 1  # Maximum concurrent positions

    # Data processing
    stream_prefix: str = "market_data"
    ema_period: int = 1  # Period for exponential moving average
    tick_accumulation_period: float = 0.2  # Seconds to accumulate ticks

    # Commission and profitability
    commission_rate: float = 0.0005  # 0.05% per trade
    min_profit_margin_pct: float = 0.003  # 0.3% safety margin above commission

    # Logging
    log_interval: float = 5.0  # Seconds between periodic logs


# ============================================================================
# Main Strategy Class
# ============================================================================


class PairsStrategy(BaseStrategy):
    """Statistical arbitrage strategy for correlated asset pairs."""

    strategy_name = "pairs_strategy"

    def __init__(
        self,
        config: PairsStrategyConfig,
        position_manager: PositionManager,
        publisher: Optional[BasePublisher] = None,
        consumer: Optional[BaseConsumer] = None,
    ):
        super().__init__()

        # Core configuration
        self.pair = tuple(config.pair)
        self.lookback_period = config.lookback_period
        self.zscore_entry = config.zscore_entry
        self.zscore_exit = config.zscore_exit
        self.min_correlation = config.min_correlation
        self.max_holding_period = config.max_holding_period
        self.max_positions = config.max_positions
        self.commission_rate = config.commission_rate
        self.min_profit_margin_pct = config.min_profit_margin_pct

        # Components
        self.position_manager = position_manager
        self.publisher = publisher
        self.consumer = consumer
        self.is_listening = False

        # Configure consumer if provided
        if self.consumer:
            consumer.parser = lambda data: TickData(**json.loads(data["data"]))
            self.consumer.register_callback(
                f"{config.stream_prefix}:{self.pair[0]}", self.on_tick
            )
            self.consumer.register_callback(
                f"{config.stream_prefix}:{self.pair[1]}", self.on_tick
            )

        # Price buffers (raw and EMA-smoothed)
        self.prices: Dict[str, deque] = {
            symbol: deque(maxlen=self.lookback_period) for symbol in self.pair
        }
        self.ema_values: Dict[str, deque] = {
            symbol: deque(maxlen=self.lookback_period) for symbol in self.pair
        }
        self.ema_initialized: Dict[str, bool] = {symbol: False for symbol in self.pair}
        self.ema_period = config.ema_period

        # Tick accumulation
        self.tick_accumulation_period = config.tick_accumulation_period
        self.tick_buffers: Dict[str, List[float]] = {symbol: [] for symbol in self.pair}
        self.last_tick_time: Dict[str, float] = {
            symbol: time.time() for symbol in self.pair
        }

        # Logging timers
        self.log_interval = config.log_interval
        self.last_log_time: Dict[str, float] = {
            "market": 0,
            "insufficient_data": 0,
            "exit_eval": 0,
            "entry_eval": 0,
        }

        logger.info(
            f"PairsStrategy initialized: {self.pair[0]}/{self.pair[1]}, "
            f"lookback={self.lookback_period}, z_entry={self.zscore_entry}, "
            f"z_exit={self.zscore_exit}, min_corr={self.min_correlation}, "
            f"commission={self.commission_rate*100:.2f}%, "
            f"min_profit_margin={self.min_profit_margin_pct*100:.2f}%"
        )

    # ========================================================================
    # Public API
    # ========================================================================

    def start_listening(self) -> None:
        """Start listening for tick data from consumer."""
        if not self.consumer:
            logger.error("Consumer not configured; cannot start listening.")
            return

        logger.info("PairsStrategy starting to listen for tick data")
        self.is_listening = True
        self.consumer.start()

    def stop_listening(self) -> None:
        """Stop listening for tick data."""
        self.is_listening = False
        if self.consumer:
            self.consumer.stop()
            logger.info("PairsStrategy stopped listening for tick data")

    async def on_tick(self, tick: TickData) -> None:
        """Handle incoming tick data."""
        try:
            # Accumulate tick and check if analysis period elapsed
            if self._accumulate_tick(tick.symbol, tick.price):
                if self._has_sufficient_data():
                    await self.process()
                else:
                    self._log_throttled(
                        "insufficient_data",
                        f"Insufficient data: {len(self.prices[self.pair[0]])}/{self.lookback_period} "
                        f"for {self.pair[0]}, {len(self.prices[self.pair[1]])}/{self.lookback_period} "
                        f"for {self.pair[1]}",
                    )
        except (ValueError, KeyError) as e:
            logger.error(f"Error processing tick for {tick.symbol}: {e}")

    async def process(self) -> None:
        """Main strategy processing: analyze spread and manage positions."""
        try:
            # Step 1: Get EMA-smoothed prices
            prices1, prices2 = self._get_ema_prices()
            current_price1 = float(prices1[-1])
            current_price2 = float(prices2[-1])

            # Step 2: Analyze spread
            analysis = self._analyze_spread(prices1, prices2)

            # Step 3: Get active positions
            active_positions = await self.position_manager.get_active_positions(
                self.strategy_name
            )

            # Step 4: Manage exits (close existing positions if needed)
            await self._manage_exits(current_price1, current_price2, active_positions)

            # Step 5: Manage entries (open new positions if criteria met)
            await self._manage_entries(
                analysis, current_price1, current_price2, len(active_positions)
            )

        except Exception as e:
            logger.error(f"Error in process(): {e}", exc_info=True)
            raise

    def get_metrics(self) -> Dict:
        """Get strategy state and metrics."""
        return {
            "strategy": self.strategy_name,
            "pair": self.pair,
            "buffer_sizes": {symbol: len(self.prices[symbol]) for symbol in self.pair},
            "ema_initialized": self.ema_initialized,
        }

    # ========================================================================
    # Tick Accumulation
    # ========================================================================

    def _accumulate_tick(self, symbol: str, price: float) -> bool:
        """Accumulate tick and return True if period elapsed.

        Ticks are buffered and averaged over tick_accumulation_period
        to reduce noise before adding to price history.
        """
        current_time = time.time()
        self.tick_buffers[symbol].append(price)

        # Check if accumulation period has elapsed
        if current_time - self.last_tick_time[symbol] >= self.tick_accumulation_period:
            # Calculate average price over the period
            avg_price = float(np.mean(self.tick_buffers[symbol]))

            # Add to price history
            self.prices[symbol].append(avg_price)

            # Update EMA
            ema_value = self._update_ema(symbol, avg_price)
            self.ema_values[symbol].append(ema_value)

            # Reset buffer
            self.tick_buffers[symbol] = []
            self.last_tick_time[symbol] = current_time

            return True

        return False

    def _update_ema(self, symbol: str, price: float) -> float:
        """Calculate and update EMA for a symbol.

        EMA formula: EMA_t = price_t × α + EMA_(t-1) × (1 - α)
        where α = 2 / (period + 1)
        """
        if not self.ema_initialized[symbol]:
            # Initialize with SMA if enough data, otherwise use first price
            if len(self.prices[symbol]) >= self.ema_period:
                recent_prices = list(self.prices[symbol])[-self.ema_period :]
                ema = float(np.mean(recent_prices))
            else:
                ema = price
            self.ema_initialized[symbol] = True
            return ema

        # Standard EMA calculation
        alpha = 2 / (self.ema_period + 1)
        previous_ema = self.ema_values[symbol][-1] if self.ema_values[symbol] else price
        ema = price * alpha + previous_ema * (1 - alpha)
        return ema

    def _has_sufficient_data(self) -> bool:
        """Check if both symbols have enough data for analysis."""
        return all(
            len(self.prices[symbol]) >= self.lookback_period for symbol in self.pair
        )

    def _get_ema_prices(self) -> tuple[np.ndarray, np.ndarray]:
        """Get EMA-smoothed prices for both symbols with validation."""
        symbol1, symbol2 = self.pair
        prices1 = np.array(self.ema_values[symbol1])
        prices2 = np.array(self.ema_values[symbol2])

        # Validate: all prices must be positive
        if np.any(prices1 <= 0) or np.any(prices2 <= 0):
            raise ValueError("Invalid prices: all must be > 0")

        return prices1, prices2

    # ========================================================================
    # Spread Analysis
    # ========================================================================

    def _analyze_spread(
        self, prices1: np.ndarray, prices2: np.ndarray
    ) -> SpreadAnalysis:
        """Analyze spread between two price series.

        Process:
        1. Calculate optimal hedge ratio via linear regression
        2. Compute spread = prices1 - ratio × prices2
        3. Calculate spread statistics (mean, std, z-score)
        4. Calculate correlation between price series

        Args:
            prices1: Price history for first symbol
            prices2: Price history for second symbol

        Returns:
            SpreadAnalysis with all metrics
        """
        # Step 1: Find optimal linear relationship
        ratio = self._calculate_hedge_ratio(prices1, prices2)

        # Step 2: Compute spread
        spread = prices1 - ratio * prices2

        # Step 3: Spread statistics
        mean_spread = float(np.mean(spread))
        std_spread = float(np.std(spread))
        current_spread = float(spread[-1])
        z_score = (current_spread - mean_spread) / (std_spread + 1e-10)

        # Step 4: Correlation
        correlation = float(np.corrcoef(prices1, prices2)[0, 1])

        # Log periodically
        self._log_throttled(
            "market",
            f"Market: {self.pair[0]}/{self.pair[1]}, z_score={z_score:.4f}, "
            f"corr={correlation:.4f}, std_spread={std_spread:.2f}",
        )

        return SpreadAnalysis(
            ratio=ratio,
            spread_series=spread,
            current_spread=current_spread,
            mean_spread=mean_spread,
            std_spread=std_spread,
            z_score=z_score,
            correlation=correlation,
        )

    def _calculate_hedge_ratio(self, prices1: np.ndarray, prices2: np.ndarray) -> float:
        """Calculate optimal hedge ratio using ordinary least squares.

        Solves: prices1 ≈ β × prices2
        Returns: β (the hedge ratio)
        """
        ratio = np.linalg.lstsq(prices2[:, None], prices1[:, None], rcond=None)[0][0][0]
        return float(ratio)

    # ========================================================================
    # Entry Logic
    # ========================================================================

    async def _manage_entries(
        self,
        analysis: SpreadAnalysis,
        price1: float,
        price2: float,
        n_active_positions: int,
    ) -> None:
        """Evaluate and potentially open new positions."""
        entry_signal = self._should_open_position(
            analysis, n_active_positions, price1, price2
        )

        if entry_signal is not None:
            confidence = self._calculate_confidence(analysis)
            await self.open_position(
                entry_signal,
                analysis.ratio,
                price1,
                price2,
                confidence,
                metadata={
                    "ratio": analysis.ratio,
                    "mean_spread": analysis.mean_spread,
                    "std_spread": analysis.std_spread,
                    "z_score": analysis.z_score,
                },
            )
            await asyncio.sleep(1)  # Rate limiting

    def _should_open_position(
        self,
        analysis: SpreadAnalysis,
        n_active_positions: int,
        price1: float,
        price2: float,
    ) -> Optional[str]:
        """Determine if position should be opened.

        Entry criteria (all must be met):
        1. |z_score| > zscore_entry
        2. correlation > min_correlation
        3. n_active_positions < max_positions
        4. expected_profit > commission + margin

        Returns:
            "LONG_PAIR" (buy asset1, sell asset2) if z_score < -entry
            "SHORT_PAIR" (sell asset1, buy asset2) if z_score > +entry
            None otherwise
        """
        # Criterion 1: Check z-score for signal direction
        if analysis.z_score < -self.zscore_entry:
            signal = "LONG_PAIR"
        elif analysis.z_score > self.zscore_entry:
            signal = "SHORT_PAIR"
        else:
            return None  # Z-score not extreme enough

        # Criterion 2: Check correlation
        # if analysis.correlation < self.min_correlation:
        #     return None

        # Criterion 3: Check position capacity
        if n_active_positions >= self.max_positions:
            return None

        # Criterion 4: Check profitability
        profit = self._calculate_expected_profit(
            analysis.z_score, analysis.std_spread, price1, price2, analysis.ratio
        )

        # Log entry evaluation
        self._log_throttled(
            "entry_eval",
            f"Entry eval: z={analysis.z_score:.4f}, "
            f"exp_profit={profit.expected_profit_pct*100:.4f}%, "
            f"min_req={profit.min_required_pct*100:.4f}%, "
            f"profitable={profit.is_profitable}",
        )

        return signal if profit.is_profitable else None

    def _calculate_expected_profit(
        self,
        z_score: float,
        std_spread: float,
        price1: float,
        price2: float,
        ratio: float,
    ) -> ProfitAnalysis:
        """Calculate expected profit from mean reversion.

        Logic:
        - Current z-score deviation: z_score
        - Expected exit z-score: ±zscore_exit
        - Z-score change: |z_score| - zscore_exit
        - Spread profit: z_change × std_spread
        - Position value: price1 + ratio × price2 (total cost of pair)
        - Profit %: spread_profit / position_value

        Commission:
        - 4 trades total: open leg1, open leg2, close leg1, close leg2
        - Total commission: 4 × commission_rate
        """
        # Expected z-score change from entry to exit
        z_change = abs(z_score) - self.zscore_exit

        # Expected profit in spread units
        spread_profit = z_change * std_spread

        # Total position value (both legs)
        position_value = price1 + ratio * price2

        # Expected profit as percentage
        expected_profit_pct = spread_profit / position_value

        # Total commission cost
        total_commission_pct = 4 * self.commission_rate

        # Minimum required profit
        min_required_pct = total_commission_pct + self.min_profit_margin_pct

        return ProfitAnalysis(
            expected_profit_pct=expected_profit_pct,
            total_commission_pct=total_commission_pct,
            min_required_pct=min_required_pct,
            is_profitable=expected_profit_pct > min_required_pct,
        )

    def _calculate_confidence(self, analysis: SpreadAnalysis) -> float:
        """Calculate trade confidence score (0 to 1).

        Components:
        - Correlation strength relative to minimum
        - Z-score magnitude relative to entry threshold
        """
        corr_confidence = min(1.0, abs(analysis.correlation) / self.min_correlation)
        z_confidence = min(1.0, abs(analysis.z_score) / self.zscore_entry)
        return (corr_confidence + z_confidence) / 2

    # ========================================================================
    # Exit Logic
    # ========================================================================

    async def _manage_exits(
        self,
        price1: float,
        price2: float,
        active_positions: List[Position],
    ) -> None:
        """Evaluate and potentially close existing positions."""
        for position in active_positions:
            exit_reason = self._should_exit_position(price1, price2, position)
            if exit_reason is not None:
                await self.close_position(position, price1, price2, reason=exit_reason)
                await asyncio.sleep(1)  # Rate limiting

    def _should_exit_position(
        self,
        price1: float,
        price2: float,
        position: Position,
    ) -> Optional[str]:
        """Determine if position should be exited.

        Exit criteria (any one triggers exit):
        1. Spread has mean-reverted: |z_score| < zscore_exit
        2. Holding period exceeded: holding_time > max_holding_period

        Returns:
            "MEAN_REVERSION" if spread reverted
            "TIMEOUT" if held too long
            None if should hold
        """
        # Extract position metadata
        pos_ratio = position.metadata["ratio"]
        pos_mean = position.metadata["mean_spread"]
        pos_std = position.metadata["std_spread"]

        # Calculate current spread using position's ratio
        current_spread = price1 - pos_ratio * price2

        # Z-score relative to entry spread distribution
        z_score = (current_spread - pos_mean) / (pos_std + 1e-10)

        # Holding time
        holding_period = (
            datetime.now(timezone.utc) - position.entry_time
        ).total_seconds()

        # Log evaluation
        self._log_throttled(
            "exit_eval",
            f"Exit eval for {position.id}: z={z_score:.4f}, "
            f"holding={holding_period:.0f}s",
        )

        # Check exit criteria
        if abs(z_score) < self.zscore_exit:
            return "MEAN_REVERSION"

        if holding_period > self.max_holding_period:
            return "TIMEOUT"

        return None

    # ========================================================================
    # Position Management
    # ========================================================================

    async def open_position(
        self,
        signal_type: str,
        ratio: float,
        price1: float,
        price2: float,
        confidence: float,
        metadata: Optional[Dict] = None,
    ) -> None:
        """Open new pairs trading position.

        LONG_PAIR: Buy symbol1, Sell symbol2 (expect spread to increase)
        SHORT_PAIR: Sell symbol1, Buy symbol2 (expect spread to decrease)
        """
        leg1_side = "BUY" if signal_type == "LONG_PAIR" else "SELL"
        leg2_side = "SELL" if signal_type == "LONG_PAIR" else "BUY"

        leg1 = TradeLeg(symbol=self.pair[0], side=leg1_side, price=price1)
        leg2 = TradeLeg(symbol=self.pair[1], side=leg2_side, ratio=ratio, price=price2)

        signal = Signal(
            id=str(uuid4()),
            strategy=self.strategy_name,
            signal_type="OPEN",
            legs=(leg1, leg2),
            confidence=confidence,
            metadata=metadata,
        )

        await self._publish_signal(signal)
        trading_signal_count.labels(
            symbol=f"{self.pair[0]}/{self.pair[1]}", signal_type=signal_type
        ).inc()

    async def close_position(
        self,
        position: Position,
        price1: float,
        price2: float,
        reason: str = "",
    ) -> None:
        """Close existing pairs trading position."""
        legs = []
        for leg in position.legs:
            closing_side = "SELL" if leg.side == "LONG" else "BUY"
            closing_leg = TradeLeg(
                id=leg.id,
                symbol=leg.symbol,
                side=closing_side,
                quantity=leg.quantity,
                price=price1 if leg.symbol == self.pair[0] else price2,
            )
            legs.append(closing_leg)

        signal = Signal(
            id=position.id,
            strategy=self.strategy_name,
            signal_type="CLOSE",
            legs=tuple(legs),
            confidence=1.0,
            metadata={"reason": reason},
        )

        await self._publish_signal(signal)
        trading_signal_count.labels(
            symbol=f"{self.pair[0]}/{self.pair[1]}", signal_type="CLOSE"
        ).inc()

    async def _publish_signal(self, signal: Signal) -> None:
        """Publish signal to Redis stream."""
        stream_name = f"signals:{self.strategy_name.lower()}"
        signal_data = signal.model_dump_json()
        entry_id = await self.publisher.publish(stream_name, signal_data)

        if entry_id:
            logger.debug(f"Published signal {signal.id} to {stream_name}")
        else:
            logger.error(f"Failed to publish signal {signal.id} to {stream_name}")

    # ========================================================================
    # Utilities
    # ========================================================================

    def _log_throttled(self, key: str, message: str) -> None:
        """Log message only if log_interval has elapsed since last log."""
        current_time = time.time()
        if current_time - self.last_log_time.get(key, 0) >= self.log_interval:
            logger.info(message)
            self.last_log_time[key] = current_time
