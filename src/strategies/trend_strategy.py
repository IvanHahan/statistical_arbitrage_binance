"""Trend-following strategy implementation using momentum indicators.

This module implements a trend-following strategy that:
1. Monitors price trends using EMA crossovers (fast/slow)
2. Uses RSI for overbought/oversold filtering
3. Uses ADX for trend strength confirmation
4. Opens positions in the direction of the trend
5. Closes positions on trend reversal or take-profit/stop-loss
"""

import asyncio
import json
import time
import warnings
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
from src.strategies.price_tracker import PriceTracker
from src.streams.consumer import BaseConsumer
from src.streams.publisher import BasePublisher
from src.utils.logging import logger

warnings.filterwarnings("ignore", category=np.exceptions.RankWarning)


# ============================================================================
# Data Models
# ============================================================================


@dataclass(frozen=True)
class TrendAnalysis:
    """Results from trend analysis.

    Attributes:
        fast_ema: Current fast EMA value
        slow_ema: Current slow EMA value
        ema_diff: Difference between fast and slow EMA (fast - slow)
        ema_diff_pct: EMA difference as percentage of price
        rsi: Relative Strength Index (0-100)
        adx: Average Directional Index (0-100)
        trend_direction: 1 for uptrend, -1 for downtrend, 0 for neutral
        trend_strength: Strength of trend (0-1)
    """

    fast_ema: float
    slow_ema: float
    ema_diff: float
    ema_diff_pct: float
    rsi: float
    adx: float
    trend_direction: int
    trend_strength: float

    def __post_init__(self):
        """Validate trend analysis values."""
        if not 0 <= self.rsi <= 100:
            raise ValueError(f"RSI must be in [0, 100], got {self.rsi}")
        if not 0 <= self.adx <= 100:
            raise ValueError(f"ADX must be in [0, 100], got {self.adx}")
        if self.trend_direction not in (-1, 0, 1):
            raise ValueError(
                f"trend_direction must be -1, 0, or 1, got {self.trend_direction}"
            )


@dataclass(frozen=True)
class RiskAnalysis:
    """Risk analysis for position sizing and stop-loss.

    Attributes:
        atr: Average True Range
        volatility_pct: Volatility as percentage of price
        stop_loss_price: Calculated stop-loss price
        take_profit_price: Calculated take-profit price
        position_size_factor: Suggested position size adjustment (0-1)
    """

    atr: float
    volatility_pct: float
    stop_loss_price: float
    take_profit_price: float
    position_size_factor: float


class TrendStrategyConfig(BaseModel):
    """Configuration for TrendStrategy."""

    # Trading symbol
    symbol: str = "BTCUSDT"

    # EMA parameters
    fast_ema_period: int = 12  # Fast EMA period
    slow_ema_period: int = 26  # Slow EMA period
    signal_ema_period: int = 9  # Signal line period (for MACD-like behavior)

    # RSI parameters
    rsi_period: int = 14  # RSI calculation period
    rsi_overbought: float = 70.0  # RSI overbought threshold
    rsi_oversold: float = 30.0  # RSI oversold threshold

    # ADX parameters
    adx_period: int = 14  # ADX calculation period
    min_adx: float = 25.0  # Minimum ADX for trend confirmation

    # Entry parameters
    min_ema_diff_pct: float = 0.001  # Minimum EMA difference (0.1%)
    lookback_period: int = 100  # Number of price points for analysis

    # Risk management
    stop_loss_atr_multiplier: float = 2.0  # ATR multiplier for stop-loss
    stop_loss_pct: float = 0.02  # Stop-loss percentage (2%)
    take_profit_atr_multiplier: float = 3.0  # ATR multiplier for take-profit
    max_holding_period: int = 86400  # Maximum hold time in seconds (24h)
    trailing_stop_pct: float = 0.02  # Trailing stop percentage (2%)

    # Position management
    max_positions: int = 1  # Maximum concurrent positions

    # Data processing
    stream_prefix: str = "market_data"
    ema_period: int = 1  # Period for price smoothing
    tick_accumulation_period: float = 0.5  # Seconds to accumulate ticks

    # Commission and profitability
    commission_rate: float = 0.0005  # 0.05% per trade
    min_profit_margin_pct: float = 0.005  # 0.5% safety margin

    # Logging
    log_interval: float = 5.0  # Seconds between periodic logs


# ============================================================================
# Main Strategy Class
# ============================================================================


class TrendStrategy(BaseStrategy):
    """Trend-following strategy using EMA crossovers and momentum indicators."""

    strategy_name = "trend_strategy"

    def __init__(
        self,
        config: TrendStrategyConfig,
        position_manager: PositionManager,
        publisher: Optional[BasePublisher] = None,
        consumer: Optional[BaseConsumer] = None,
    ):
        super().__init__()

        # Core configuration
        self.symbol = config.symbol
        self.fast_ema_period = config.fast_ema_period
        self.slow_ema_period = config.slow_ema_period
        self.signal_ema_period = config.signal_ema_period
        self.rsi_period = config.rsi_period
        self.rsi_overbought = config.rsi_overbought
        self.rsi_oversold = config.rsi_oversold
        self.adx_period = config.adx_period
        self.min_adx = config.min_adx
        self.min_ema_diff_pct = config.min_ema_diff_pct
        self.lookback_period = config.lookback_period
        self.stop_loss_atr_multiplier = config.stop_loss_atr_multiplier
        self.stop_loss_pct = config.stop_loss_pct
        self.take_profit_atr_multiplier = config.take_profit_atr_multiplier
        self.max_holding_period = config.max_holding_period
        self.trailing_stop_pct = config.trailing_stop_pct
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
                f"{config.stream_prefix}:{self.symbol}", self.on_tick
            )

        # Price tracker
        self.price_tracker = PriceTracker(
            symbol=self.symbol,
            lookback_period=max(
                self.lookback_period, self.slow_ema_period * 3
            ),  # Need extra for indicators
            ema_period=config.ema_period,
            tick_accumulation_period=config.tick_accumulation_period,
        )

        # High/Low tracking for ATR
        self.high_prices: List[float] = []
        self.low_prices: List[float] = []
        self.close_prices: List[float] = []

        # Trailing stop tracking
        self.highest_since_entry: Dict[str, float] = {}  # position_id -> highest price
        self.lowest_since_entry: Dict[str, float] = {}  # position_id -> lowest price

        # Logging timers
        self.log_interval = config.log_interval
        self.last_log_time: Dict[str, float] = {
            "market": 0,
            "insufficient_data": 0,
            "exit_eval": 0,
            "entry_eval": 0,
        }

        logger.info(
            f"TrendStrategy initialized: {self.symbol}, "
            f"fast_ema={self.fast_ema_period}, slow_ema={self.slow_ema_period}, "
            f"rsi_period={self.rsi_period}, adx_period={self.adx_period}, "
            f"min_adx={self.min_adx}, "
            f"commission={self.commission_rate*100:.2f}%"
        )

    # ========================================================================
    # Public API
    # ========================================================================

    def start_listening(self) -> None:
        """Start listening for tick data from consumer."""
        if not self.consumer:
            logger.error("Consumer not configured; cannot start listening.")
            return

        logger.info("TrendStrategy starting to listen for tick data")
        self.is_listening = True
        self.consumer.start()

    def stop_listening(self) -> None:
        """Stop listening for tick data."""
        self.is_listening = False
        if self.consumer:
            self.consumer.stop()
            logger.info("TrendStrategy stopped listening for tick data")

    async def on_tick(self, tick: TickData) -> None:
        """Handle incoming tick data and react immediately."""
        try:
            # Add tick to tracker
            price_stored = self.price_tracker.add_tick(tick.price)

            # Update high/low tracking when price is stored
            if price_stored:
                self._update_high_low(tick.price)

            # React if we have sufficient historical data
            if self._has_sufficient_data():
                await self.process()
            else:
                self._log_throttled(
                    "insufficient_data",
                    f"Insufficient data: {self.price_tracker.get_buffer_size()}/"
                    f"{self.lookback_period} for {self.symbol}",
                )
        except (ValueError, KeyError) as e:
            logger.error(f"Error processing tick for {tick.symbol}: {e}")

    async def process(self) -> Optional[Signal]:
        """Main strategy processing: analyze trend and manage positions."""
        try:
            # Step 1: Get price data
            prices = self.price_tracker.get_prices_with_current()
            current_price = float(prices[-1])

            # Step 2: Analyze trend
            analysis = self._analyze_trend(prices)

            # Step 3: Calculate risk metrics
            risk = self._calculate_risk(prices, current_price, analysis.trend_direction)

            # Step 4: Get active positions
            active_positions = await self.position_manager.get_active_positions(
                self.strategy_name
            )

            # Step 5: Update trailing stops
            self._update_trailing_stops(current_price, active_positions)

            # Step 6: Manage exits (close existing positions if needed)
            await self._manage_exits(current_price, analysis, risk, active_positions)

            # Step 7: Manage entries (open new positions if criteria met)
            await self._manage_entries(
                analysis, risk, current_price, len(active_positions)
            )

        except Exception as e:
            logger.error(f"Error in process(): {e}", exc_info=True)
            raise

    def get_metrics(self) -> Dict:
        """Get strategy state and metrics."""
        return {
            "strategy": self.strategy_name,
            "symbol": self.symbol,
            "buffer_size": self.price_tracker.get_buffer_size(),
            "ema_initialized": self.price_tracker.ema_initialized,
        }

    # ========================================================================
    # Price Data Access
    # ========================================================================

    def _has_sufficient_data(self) -> bool:
        """Check if we have enough data for analysis."""
        return (
            self.price_tracker.has_sufficient_data()
            and len(self.close_prices) >= self.slow_ema_period
        )

    def _update_high_low(self, price: float) -> None:
        """Update high/low price buffers for ATR calculation."""
        self.high_prices.append(price)
        self.low_prices.append(price)
        self.close_prices.append(price)

        # Keep buffer size manageable
        max_len = self.lookback_period * 2
        if len(self.high_prices) > max_len:
            self.high_prices = self.high_prices[-max_len:]
            self.low_prices = self.low_prices[-max_len:]
            self.close_prices = self.close_prices[-max_len:]

    # ========================================================================
    # Trend Analysis
    # ========================================================================

    def _analyze_trend(self, prices: np.ndarray) -> TrendAnalysis:
        """Analyze trend using EMA crossovers, RSI, and ADX.

        Args:
            prices: Historical price array

        Returns:
            TrendAnalysis with all trend metrics
        """
        # Calculate EMAs
        fast_ema = self._calculate_ema(prices, self.fast_ema_period)
        slow_ema = self._calculate_ema(prices, self.slow_ema_period)

        current_fast = float(fast_ema[-1])
        current_slow = float(slow_ema[-1])
        ema_diff = current_fast - current_slow
        current_price = float(prices[-1])
        ema_diff_pct = ema_diff / current_price

        # Calculate RSI
        rsi = self._calculate_rsi(prices, self.rsi_period)

        # Calculate ADX
        adx = self._calculate_adx()

        # Determine trend direction
        if ema_diff_pct > self.min_ema_diff_pct:
            trend_direction = 1  # Uptrend
        elif ema_diff_pct < -self.min_ema_diff_pct:
            trend_direction = -1  # Downtrend
        else:
            trend_direction = 0  # Neutral

        # Calculate trend strength (0-1)
        trend_strength = min(1.0, adx / 50.0)  # Normalize ADX to 0-1

        # Log periodically
        self._log_throttled(
            "market",
            f"Market: {self.symbol}, price={current_price:.2f}, "
            f"fast_ema={current_fast:.2f}, slow_ema={current_slow:.2f}, "
            f"ema_diff_pct={ema_diff_pct*100:.4f}%, rsi={rsi:.2f}, adx={adx:.2f}, "
            f"trend={'UP' if trend_direction == 1 else 'DOWN' if trend_direction == -1 else 'NEUTRAL'}",
        )

        return TrendAnalysis(
            fast_ema=current_fast,
            slow_ema=current_slow,
            ema_diff=ema_diff,
            ema_diff_pct=ema_diff_pct,
            rsi=rsi,
            adx=adx,
            trend_direction=trend_direction,
            trend_strength=trend_strength,
        )

    def _calculate_ema(self, prices: np.ndarray, period: int) -> np.ndarray:
        """Calculate Exponential Moving Average.

        Args:
            prices: Price array
            period: EMA period

        Returns:
            Array of EMA values
        """
        alpha = 2 / (period + 1)
        ema = np.zeros_like(prices)
        ema[0] = prices[0]

        for i in range(1, len(prices)):
            ema[i] = prices[i] * alpha + ema[i - 1] * (1 - alpha)

        return ema

    def _calculate_rsi(self, prices: np.ndarray, period: int) -> float:
        """Calculate Relative Strength Index.

        RSI = 100 - (100 / (1 + RS))
        RS = Average Gain / Average Loss

        Args:
            prices: Price array
            period: RSI period

        Returns:
            Current RSI value (0-100)
        """
        if len(prices) < period + 1:
            return 50.0  # Neutral

        # Calculate price changes
        deltas = np.diff(prices)

        # Separate gains and losses
        gains = np.where(deltas > 0, deltas, 0)
        losses = np.where(deltas < 0, -deltas, 0)

        # Calculate average gain and loss (exponential)
        avg_gain = self._calculate_ema(gains, period)[-1]
        avg_loss = self._calculate_ema(losses, period)[-1]

        if avg_loss == 0:
            return 100.0

        rs = avg_gain / avg_loss
        rsi = 100 - (100 / (1 + rs))

        return float(np.clip(rsi, 0, 100))

    def _calculate_adx(self) -> float:
        """Calculate Average Directional Index.

        ADX measures trend strength regardless of direction.

        Returns:
            Current ADX value (0-100)
        """
        if len(self.high_prices) < self.adx_period + 1:
            return 0.0

        high = np.array(self.high_prices[-self.adx_period - 1 :])
        low = np.array(self.low_prices[-self.adx_period - 1 :])
        close = np.array(self.close_prices[-self.adx_period - 1 :])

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

    def _calculate_atr(self, period: int = 14) -> float:
        """Calculate Average True Range.

        Args:
            period: ATR period

        Returns:
            Current ATR value
        """
        if len(self.high_prices) < period + 1:
            return 0.0

        high = np.array(self.high_prices[-period - 1 :])
        low = np.array(self.low_prices[-period - 1 :])
        close = np.array(self.close_prices[-period - 1 :])

        # True Range
        tr = np.maximum(
            high[1:] - low[1:],
            np.maximum(np.abs(high[1:] - close[:-1]), np.abs(low[1:] - close[:-1])),
        )

        return float(np.mean(tr))

    # ========================================================================
    # Risk Analysis
    # ========================================================================

    def _calculate_position_exit_levels(
        self, entry_price: float, is_long: bool
    ) -> tuple[float, float]:
        """Calculate stop-loss and take-profit levels based on actual entry price.

        Stop-loss uses the maximum of ATR-based and percentage-based approaches.

        Args:
            entry_price: Actual position entry price
            is_long: True if long position, False if short

        Returns:
            Tuple of (stop_loss, take_profit) prices
        """
        atr = self._calculate_atr()

        # Total commission cost for round-trip (entry + exit)
        total_commission_pct = 2 * self.commission_rate
        min_profit_pct = total_commission_pct + self.min_profit_margin_pct

        if is_long:
            # Stop-loss: use maximum of ATR-based and percentage-based
            atr_stop_loss = entry_price - (atr * self.stop_loss_atr_multiplier)
            pct_stop_loss = entry_price * (1 - self.stop_loss_pct)
            stop_loss = min(atr_stop_loss, pct_stop_loss)  # More protective (lower)

            atr_adjusted = atr * self.take_profit_atr_multiplier
            take_profit = entry_price + max(atr_adjusted, entry_price * min_profit_pct)
        else:
            # Stop-loss: use maximum of ATR-based and percentage-based
            atr_stop_loss = entry_price + (atr * self.stop_loss_atr_multiplier)
            pct_stop_loss = entry_price * (1 + self.stop_loss_pct)
            stop_loss = max(atr_stop_loss, pct_stop_loss)  # More protective (higher)

            atr_adjusted = atr * self.take_profit_atr_multiplier
            take_profit = entry_price - max(atr_adjusted, entry_price * min_profit_pct)

        return stop_loss, take_profit

    def _calculate_risk(
        self, prices: np.ndarray, current_price: float, trend_direction: int
    ) -> RiskAnalysis:
        """Calculate risk metrics for position sizing.

        Args:
            prices: Price array
            current_price: Current price
            trend_direction: 1 for long, -1 for short

        Returns:
            RiskAnalysis with stop-loss and take-profit levels
        """
        atr = self._calculate_atr()
        volatility_pct = atr / current_price if current_price > 0 else 0

        # Total commission cost for round-trip (entry + exit)
        total_commission_pct = 2 * self.commission_rate
        min_profit_pct = total_commission_pct + self.min_profit_margin_pct

        # Calculate stop-loss and take-profit based on trend direction
        if trend_direction == 1:  # Long position
            # Stop-loss: use maximum of ATR-based and percentage-based
            atr_stop_loss = current_price - (atr * self.stop_loss_atr_multiplier)
            pct_stop_loss = current_price * (1 - self.stop_loss_pct)
            stop_loss_price = min(
                atr_stop_loss, pct_stop_loss
            )  # More protective (lower)

            # Adjust take-profit to account for commission and profit margin
            atr_adjusted = atr * self.take_profit_atr_multiplier
            take_profit_price = current_price + max(
                atr_adjusted, current_price * min_profit_pct
            )
        elif trend_direction == -1:  # Short position
            # Stop-loss: use maximum of ATR-based and percentage-based
            atr_stop_loss = current_price + (atr * self.stop_loss_atr_multiplier)
            pct_stop_loss = current_price * (1 + self.stop_loss_pct)
            stop_loss_price = max(
                atr_stop_loss, pct_stop_loss
            )  # More protective (higher)

            # Adjust take-profit to account for commission and profit margin
            atr_adjusted = atr * self.take_profit_atr_multiplier
            take_profit_price = current_price - max(
                atr_adjusted, current_price * min_profit_pct
            )
        else:  # Neutral
            stop_loss_price = current_price
            take_profit_price = current_price

        # Position size factor based on volatility (lower for higher volatility)
        position_size_factor = max(0.1, min(1.0, 0.02 / (volatility_pct + 0.001)))

        return RiskAnalysis(
            atr=atr,
            volatility_pct=volatility_pct,
            stop_loss_price=stop_loss_price,
            take_profit_price=take_profit_price,
            position_size_factor=position_size_factor,
        )

    # ========================================================================
    # Entry Logic
    # ========================================================================

    async def _manage_entries(
        self,
        analysis: TrendAnalysis,
        risk: RiskAnalysis,
        current_price: float,
        n_active_positions: int,
    ) -> None:
        """Evaluate and potentially open new positions."""
        entry_signal = self._should_open_position(analysis, n_active_positions)

        if entry_signal is not None:
            confidence = self._calculate_confidence(analysis)
            await self.open_position(
                entry_signal,
                current_price,
                risk,
                confidence,
                metadata={
                    "fast_ema": analysis.fast_ema,
                    "slow_ema": analysis.slow_ema,
                    "rsi": analysis.rsi,
                    "adx": analysis.adx,
                    "atr": risk.atr,
                    "stop_loss": risk.stop_loss_price,
                    "take_profit": risk.take_profit_price,
                },
            )
            await asyncio.sleep(5)  # Rate limiting

    def _should_open_position(
        self,
        analysis: TrendAnalysis,
        n_active_positions: int,
    ) -> Optional[str]:
        """Determine if position should be opened.

        Entry criteria (all must be met):
        1. Clear trend direction (EMA crossover)
        2. ADX > min_adx (strong trend)
        3. RSI not extreme (avoid overbought/oversold entries)
        4. n_active_positions < max_positions

        Returns:
            "LONG" if uptrend entry
            "SHORT" if downtrend entry
            None otherwise
        """
        # Check position capacity
        if n_active_positions >= self.max_positions:
            return None

        # Check trend strength (ADX)
        if analysis.adx < self.min_adx:
            self._log_throttled(
                "entry_eval",
                f"Entry rejected: ADX={analysis.adx:.2f} < min_adx={self.min_adx}",
            )
            return None

        # Check for uptrend entry
        if analysis.trend_direction == 1:
            # Avoid buying when overbought
            if analysis.rsi > self.rsi_overbought:
                self._log_throttled(
                    "entry_eval",
                    f"LONG rejected: RSI={analysis.rsi:.2f} > overbought={self.rsi_overbought}",
                )
                return None

            self._log_throttled(
                "entry_eval",
                f"LONG signal: ema_diff={analysis.ema_diff_pct*100:.4f}%, "
                f"rsi={analysis.rsi:.2f}, adx={analysis.adx:.2f}",
            )
            return "LONG"

        # Check for downtrend entry
        if analysis.trend_direction == -1:
            # Avoid selling when oversold
            if analysis.rsi < self.rsi_oversold:
                self._log_throttled(
                    "entry_eval",
                    f"SHORT rejected: RSI={analysis.rsi:.2f} < oversold={self.rsi_oversold}",
                )
                return None

            self._log_throttled(
                "entry_eval",
                f"SHORT signal: ema_diff={analysis.ema_diff_pct*100:.4f}%, "
                f"rsi={analysis.rsi:.2f}, adx={analysis.adx:.2f}",
            )
            return "SHORT"

        return None

    def _calculate_confidence(self, analysis: TrendAnalysis) -> float:
        """Calculate trade confidence score (0 to 1).

        Components:
        - ADX strength relative to threshold
        - EMA separation magnitude
        - RSI distance from extremes
        """
        adx_confidence = min(1.0, analysis.adx / 50.0)
        ema_confidence = min(1.0, abs(analysis.ema_diff_pct) / 0.005)

        # RSI confidence (higher when not at extremes)
        rsi_distance = min(
            abs(analysis.rsi - self.rsi_overbought),
            abs(analysis.rsi - self.rsi_oversold),
        )
        rsi_confidence = min(1.0, rsi_distance / 20.0)

        return (adx_confidence + ema_confidence + rsi_confidence) / 3

    # ========================================================================
    # Exit Logic
    # ========================================================================

    def _update_trailing_stops(
        self, current_price: float, active_positions: List[Position]
    ) -> None:
        """Update trailing stop tracking for active positions."""
        for position in active_positions:
            pos_id = position.id

            if pos_id not in self.highest_since_entry:
                self.highest_since_entry[pos_id] = current_price
                self.lowest_since_entry[pos_id] = current_price
            else:
                self.highest_since_entry[pos_id] = max(
                    self.highest_since_entry[pos_id], current_price
                )
                self.lowest_since_entry[pos_id] = min(
                    self.lowest_since_entry[pos_id], current_price
                )

    async def _manage_exits(
        self,
        current_price: float,
        analysis: TrendAnalysis,
        risk: RiskAnalysis,
        active_positions: List[Position],
    ) -> None:
        """Evaluate and potentially close existing positions."""
        for position in active_positions:

            exit_reason = self._should_exit_position(current_price, analysis, position)
            if exit_reason is not None:
                await self.close_position(position, current_price, reason=exit_reason)
                # Clean up tracking
                self.highest_since_entry.pop(position.id, None)
                self.lowest_since_entry.pop(position.id, None)
                await asyncio.sleep(5)  # Rate limiting

    def _should_exit_position(
        self,
        current_price: float,
        analysis: TrendAnalysis,
        position: Position,
    ) -> Optional[str]:
        """Determine if position should be exited.

        Exit criteria (any one triggers exit):
        1. Stop-loss hit
        2. Take-profit hit
        3. Trailing stop triggered
        4. Trend reversal (EMA crossover in opposite direction)
        5. Holding period exceeded

        Returns:
            Exit reason string or None if should hold
        """
        # Get position info
        entry_price = position.legs[0].entry_price
        is_long = position.legs[0].side == "LONG"

        # Recalculate stop_loss and take_profit based on actual entry price
        # since execution price may differ from signal price
        stop_loss, take_profit = self._calculate_position_exit_levels(
            entry_price, is_long
        )

        # Holding time
        holding_period = (
            datetime.now(timezone.utc) - position.entry_time
        ).total_seconds()

        # Current P&L
        if is_long:
            pnl_pct = (current_price - entry_price) / entry_price
        else:
            pnl_pct = (entry_price - current_price) / entry_price

        # Log evaluation
        self._log_throttled(
            "exit_eval",
            f"Exit eval for {position.id}: is_long={is_long}, "
            f"entry={entry_price:.2f}, current={current_price:.2f}, "
            f"pnl={pnl_pct*100:.2f}%, holding={holding_period:.0f}s",
        )

        # Check stop-loss
        if is_long and current_price <= stop_loss:
            return "STOP_LOSS"
        if not is_long and current_price >= stop_loss:
            return "STOP_LOSS"

        # Check take-profit
        if is_long and current_price >= take_profit:
            return "TAKE_PROFIT"
        if not is_long and current_price <= take_profit:
            return "TAKE_PROFIT"

        # Check trailing stop
        if is_long:
            highest = self.highest_since_entry.get(position.id, entry_price)
            trailing_stop = highest * (1 - self.trailing_stop_pct)
            if current_price < trailing_stop and current_price > entry_price:
                return "TRAILING_STOP"
        else:
            lowest = self.lowest_since_entry.get(position.id, entry_price)
            trailing_stop = lowest * (1 + self.trailing_stop_pct)
            if current_price > trailing_stop and current_price < entry_price:
                return "TRAILING_STOP"

        # Check trend reversal
        if is_long and analysis.trend_direction == -1:
            return "TREND_REVERSAL"
        if not is_long and analysis.trend_direction == 1:
            return "TREND_REVERSAL"

        # Check holding period
        if holding_period > self.max_holding_period:
            return "TIMEOUT"

        return None

    # ========================================================================
    # Position Management
    # ========================================================================

    async def open_position(
        self,
        signal_type: str,
        current_price: float,
        risk: RiskAnalysis,
        confidence: float,
        metadata: Optional[Dict] = None,
    ) -> None:
        """Open new trend-following position.

        LONG: Buy the asset (expect price to increase)
        SHORT: Sell the asset (expect price to decrease)
        """
        side = "BUY" if signal_type == "LONG" else "SELL"

        leg = TradeLeg(
            symbol=self.symbol,
            side=side,
            price=current_price,
        )

        signal = Signal(
            id=str(uuid4()),
            strategy=self.strategy_name,
            signal_type="OPEN",
            legs=[leg],
            confidence=confidence,
            metadata=metadata or {},
        )

        await self._publish_signal(signal)
        trading_signal_count.labels(symbol=self.symbol, signal_type=signal_type).inc()

    async def close_position(
        self,
        position: Position,
        current_price: float,
        reason: str = "",
    ) -> None:
        """Close existing trend position."""
        leg = position.legs[0]
        closing_side = "SELL" if leg.side == "LONG" else "BUY"

        closing_leg = TradeLeg(
            id=leg.id,
            symbol=leg.symbol,
            side=closing_side,
            quantity=leg.quantity,
            price=current_price,
        )

        signal = Signal(
            id=position.id,
            strategy=self.strategy_name,
            signal_type="CLOSE",
            legs=[closing_leg],
            confidence=1.0,
            metadata={"reason": reason},
        )

        await self._publish_signal(signal)
        trading_signal_count.labels(symbol=self.symbol, signal_type="CLOSE").inc()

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
