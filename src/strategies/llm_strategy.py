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
from typing import Dict, List, Optional
from uuid import uuid4

import numpy as np
from pydantic import BaseModel

from src.domain import Candlestick, Position, Signal, TickData, TradeLeg
from src.llm.openai_client import OpenAIClient
from src.monitoring.metrics import trading_signal_count
from src.position_manager import BasePositionManager
from src.strategies.price_tracker import PriceTracker
from src.streams.consumer import BaseConsumer
from src.streams.publisher import BasePublisher
from src.utils.logging import logger

from .trend_strategy import TrendStrategy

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


class LLMStrategyConfig(BaseModel):
    """Configuration for LLMStrategy."""

    # Trading symbols
    symbols: List[str] = ["BTCUSDT"]

    # EMA parameters
    fast_ema_period: int = 12  # Fast EMA period
    slow_ema_period: int = 26  # Slow EMA period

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

    # Position management
    max_positions: int = 1  # Maximum concurrent positions

    # Data processing
    stream_prefix: str = "market_data"
    ema_period: int = 1  # Period for price smoothing
    tick_accumulation_sec: float = 0.5  # Seconds to accumulate ticks
    backoff_entry_sec: float = 1.5  # Seconds to wait before re-entering a position

    # Logging
    log_interval: float = 30.0  # Seconds between periodic logs


# ============================================================================
# Main Strategy Class
# ============================================================================


class LLMStrategy(TrendStrategy):
    """Trend-following strategy using EMA crossovers and momentum indicators."""

    strategy_name = "trend_strategy"

    def __init__(
        self,
        config: LLMStrategyConfig,
        position_manager: BasePositionManager,
        openai_client: OpenAIClient,
        publisher: Optional[BasePublisher] = None,
        consumer: Optional[BaseConsumer] = None,
    ):
        super().__init__()

        # Core configuration
        self.symbols = config.symbols
        self.fast_ema_period = config.fast_ema_period
        self.slow_ema_period = config.slow_ema_period
        self.rsi_period = config.rsi_period
        self.rsi_overbought = config.rsi_overbought
        self.rsi_oversold = config.rsi_oversold
        self.adx_period = config.adx_period
        self.min_adx = config.min_adx
        self.min_ema_diff_pct = config.min_ema_diff_pct
        self.lookback_period = config.lookback_period
        self.max_positions = config.max_positions
        self.config = config
        # Components
        self.position_manager = position_manager
        self.publisher = publisher
        self.consumer = consumer
        self.is_listening = False
        self.openai_client = openai_client

        # Per-symbol state tracking
        self._last_entry_time = 0.0

        # Configure consumer if provided
        if self.consumer:
            consumer.parser = lambda data: TickData(**json.loads(data["data"]))
            # Register callback for each symbol
            for symbol in self.symbols:
                self.consumer.register_callback(
                    f"{config.stream_prefix}:{symbol}", self.on_tick
                )

        # Price trackers - one per symbol
        self.price_trackers: Dict[str, PriceTracker] = {
            symbol: PriceTracker(
                symbol=symbol,
                lookback_period=self.lookback_period,
                ema_period=config.ema_period,
                tick_accumulation_period=config.tick_accumulation_sec,
            )
            for symbol in self.symbols
        }

        # Logging timers - per symbol
        self.log_interval = config.log_interval
        self.last_log_time: Dict[str, Dict[str, float]] = {
            symbol: {
                "market": 0,
                "insufficient_data": 0,
                "exit_eval": 0,
                "entry_eval": 0,
            }
            for symbol in self.symbols
        }

        logger.info(
            f"TrendStrategy initialized: symbols={self.symbols}, "
            f"fast_ema={self.fast_ema_period}, slow_ema={self.slow_ema_period}, "
            f"rsi_period={self.rsi_period}, adx_period={self.adx_period}, "
            f"min_adx={self.min_adx}, "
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

    def load_historical_data(self, ticks_histories: Dict[str, Candlestick]) -> None:
        """Load historical tick data into the price trackers.

        Args:
            ticks_histories: Mapping of symbol to list of Candlestick data
        """
        for symbol in self.symbols:
            if symbol not in ticks_histories:
                logger.warning(
                    f"No historical data for {symbol} to load into TrendStrategy"
                )
                continue

            historical_data = ticks_histories[symbol]
            for candle in historical_data:
                self.price_trackers[symbol].add_candlestick(candle)

            logger.info(
                f"Loaded {len(historical_data)} historical data points for {symbol}"
            )

    async def on_tick(self, tick: TickData) -> None:
        """Handle incoming tick data and react immediately."""
        try:
            symbol = tick.symbol
            if symbol not in self.price_trackers:
                logger.warning(f"Received tick for untracked symbol: {symbol}")
                return

            # Add tick to the appropriate tracker
            new_candle = self.price_trackers[symbol].add_tick(tick)

            # Only process when a new candlestick is formed
            if new_candle is not None:
                if self._has_sufficient_data(symbol):
                    await self.process_symbol(symbol)
                else:
                    self._log_throttled(
                        symbol,
                        "insufficient_data",
                        f"Insufficient data: {self.price_trackers[symbol].get_buffer_size()}/"
                        f"{self.lookback_period} for {symbol}",
                    )
        except (ValueError, KeyError) as e:
            logger.error(f"Error processing tick for {tick.symbol}: {e}")

    async def process(self) -> Optional[Signal]:
        """Main strategy processing: analyze trend and manage positions for all symbols."""
        for symbol in self.symbols:
            if self._has_sufficient_data(symbol):
                await self.process_symbol(symbol)

    async def process_symbol(self, symbol: str) -> Optional[Signal]:
        """Process strategy for a specific symbol.

        Args:
            symbol: The trading symbol to process
        """
        try:
            # Step 1: Get price data for this symbol
            prices = self.price_trackers[symbol].get_prices()
            current_price = float(prices[-1])

            # Step 2: Analyze trend
            analysis = self._analyze_trend(symbol, prices)

            # Step 3: Get active positions for this symbol
            all_positions = await self.position_manager.get_active_positions(
                strategy_type=self.strategy_name
            )
            symbol_positions = [p for p in all_positions if p.legs[0].symbol == symbol]

            # Step 4: Manage exits (close existing positions if needed)
            await self._manage_exits(symbol, current_price, analysis, symbol_positions)

            # Step 5: Manage entries (open new positions if criteria met)
            now = time.time()
            if now - self._last_entry_time >= self.config.backoff_entry_sec:
                await self._manage_entries(
                    symbol,
                    analysis,
                    current_price,
                    len(symbol_positions),
                )
                self._last_entry_time = now
            else:
                logger.debug(
                    f"Skipping entry management for {symbol}: only {now - self._last_entry_time[symbol]:.1f}s since last entry."
                )

        except Exception as e:
            logger.error(f"Error in process_symbol({symbol}): {e}", exc_info=True)
            raise

    def get_metrics(self) -> Dict:
        """Get strategy state and metrics."""
        return {
            "strategy": self.strategy_name,
            "symbols": {
                symbol: {
                    "buffer_size": self.price_trackers[symbol].get_buffer_size(),
                    "ema_initialized": self.price_trackers[symbol].ema_initialized,
                }
                for symbol in self.symbols
            },
        }

    # ========================================================================
    # Price Data Access
    # ========================================================================

    def _has_sufficient_data(self, symbol: str) -> bool:
        """Check if we have enough data for analysis.

        Args:
            symbol: The trading symbol to check
        """
        tracker = self.price_trackers[symbol]
        return (
            tracker.has_sufficient_data()
            and len(tracker.candles) >= self.slow_ema_period
        )

    # ========================================================================
    # Trend Analysis
    # ========================================================================

    def _analyze_trend(self, symbol: str, prices: np.ndarray) -> TrendAnalysis:
        """Analyze trend using EMA crossovers, RSI, and ADX.

        Args:
            symbol: Trading symbol being analyzed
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
        adx = self._calculate_adx(symbol)

        # Determine trend direction
        if current_fast > current_slow:
            trend_direction = 1  # Uptrend
        elif current_fast < current_slow:
            trend_direction = -1  # Downtrend
        else:
            trend_direction = 0  # Neutral

        # Calculate trend strength (0-1)
        trend_strength = min(1.0, adx / 50.0)  # Normalize ADX to 0-1

        # Log periodically
        self._log_throttled(
            symbol,
            "market",
            f"Market: {symbol}, price={current_price:.2f}, "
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

    def _calculate_adx(self, symbol: str) -> float:
        """Calculate Average Directional Index.

        ADX measures trend strength regardless of direction.

        Args:
            symbol: Trading symbol for which to calculate ADX

        Returns:
            Current ADX value (0-100)
        """
        tracker = self.price_trackers[symbol]
        if len(tracker.candles) < self.adx_period + 1:
            return 0.0

        candles = list(tracker.candles)[-self.adx_period - 1 :]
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

    def _calculate_atr(self, symbol: str, period: int = 14) -> float:
        """Calculate Average True Range.

        Args:
            symbol: Trading symbol for which to calculate ATR
            period: ATR period

        Returns:
            Current ATR value
        """
        tracker = self.price_trackers[symbol]
        if len(tracker.candles) < period + 1:
            return 0.0

        candles = list(tracker.candles)[-period - 1 :]
        high = np.array([c.high for c in candles])
        low = np.array([c.low for c in candles])
        close = np.array([c.close for c in candles])

        # True Range
        tr = np.maximum(
            high[1:] - low[1:],
            np.maximum(np.abs(high[1:] - close[:-1]), np.abs(low[1:] - close[:-1])),
        )

        return float(np.mean(tr))

    # ========================================================================
    # Entry Logic
    # ========================================================================

    async def _manage_entries(
        self,
        symbol: str,
        analysis: TrendAnalysis,
        current_price: float,
        n_active_positions: int,
    ) -> None:
        """Evaluate and potentially open new positions.

        Args:
            symbol: Trading symbol to potentially open position for
            analysis: Trend analysis results
            current_price: Current price
            n_active_positions: Number of active positions for this symbol
        """
        entry_signal = self._should_open_position(symbol, analysis, n_active_positions)

        if entry_signal is not None:
            confidence = self._calculate_confidence(analysis)
            await self.open_position(
                symbol,
                entry_signal,
                current_price,
                confidence,
                metadata={
                    "reason": f"TREND_FOLLOWING_ENTRY {entry_signal}",
                    "fast_ema": analysis.fast_ema,
                    "slow_ema": analysis.slow_ema,
                    "rsi": analysis.rsi,
                    "adx": analysis.adx,
                },
            )
            # await asyncio.sleep(30)  # Rate limiting

    def _should_open_position(
        self,
        symbol: str,
        analysis: TrendAnalysis,
        n_active_positions: int,
    ) -> Optional[str]:
        """Determine if position should be opened.

        Entry criteria (all must be met):
        1. Clear trend direction (EMA crossover)
        2. ADX > min_adx (strong trend)
        3. RSI not extreme (avoid overbought/oversold entries)
        4. n_active_positions < max_positions

        Args:
            symbol: Trading symbol to evaluate
            analysis: Trend analysis results
            n_active_positions: Number of active positions for this symbol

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
                symbol,
                "entry_eval",
                f"[{symbol}] Entry rejected: ADX={analysis.adx:.2f} < min_adx={self.min_adx}",
            )
            return None

        # Check for uptrend entry
        if analysis.trend_direction == 1:
            # Avoid buying when overbought
            if analysis.rsi > self.rsi_overbought:
                self._log_throttled(
                    symbol,
                    "entry_eval",
                    f"[{symbol}] LONG rejected: RSI={analysis.rsi:.2f} > overbought={self.rsi_overbought}",
                )
                return None

            self._log_throttled(
                symbol,
                "entry_eval",
                f"[{symbol}] LONG signal: ema_diff={analysis.ema_diff_pct*100:.4f}%, "
                f"rsi={analysis.rsi:.2f}, adx={analysis.adx:.2f}",
            )
            return "LONG"

        # Check for downtrend entry
        if analysis.trend_direction == -1:
            # Avoid selling when oversold
            if analysis.rsi < self.rsi_oversold:
                self._log_throttled(
                    symbol,
                    "entry_eval",
                    f"[{symbol}] SHORT rejected: RSI={analysis.rsi:.2f} < oversold={self.rsi_oversold}",
                )
                return None

            self._log_throttled(
                symbol,
                "entry_eval",
                f"[{symbol}] SHORT signal: ema_diff={analysis.ema_diff_pct*100:.4f}%, "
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

    async def _manage_exits(
        self,
        symbol: str,
        current_price: float,
        analysis: TrendAnalysis,
        active_positions: List[Position],
    ) -> None:
        """Evaluate and potentially close existing positions.

        Args:
            symbol: Trading symbol being evaluated
            current_price: Current price
            analysis: Trend analysis results
            active_positions: List of active positions for this symbol
        """
        for position in active_positions:

            exit_reason = self._should_exit_position(
                symbol, current_price, analysis, position
            )
            if exit_reason is not None:
                await self.close_position(position, current_price, reason=exit_reason)
                await asyncio.sleep(5)  # Rate limiting

    def _should_exit_position(
        self,
        symbol: str,
        current_price: float,
        analysis: TrendAnalysis,
        position: Position,
    ) -> Optional[str]:
        """Determine if position should be exited.

        Exit criteria:
        1. Trend reversal (EMA crossover in opposite direction)

        Note: Stop-loss, take-profit, and other risk management is handled by RiskManager.

        Args:
            symbol: Trading symbol being evaluated
            current_price: Current price
            analysis: Trend analysis results
            position: Position to evaluate for exit

        Returns:
            Exit reason string or None if should hold
        """
        # Get position info
        entry_price = position.legs[0].entry_price
        is_long = position.legs[0].side == "LONG"

        # Log evaluation
        self._log_throttled(
            symbol,
            "exit_eval",
            f"[{symbol}] Exit eval for {position.id}: is_long={is_long}, "
            f"entry={entry_price:.2f}, current={current_price:.2f}, "
            f"pnl={position.total_unrealized_pnl:.2f}",
        )

        # Check trend reversal (only risk-related check for strategy)
        # Only exit on trend reversal if PnL is positive
        if position.total_unrealized_pnl > 1:
            if is_long and analysis.trend_direction == -1:
                return "TREND_REVERSAL"
            if not is_long and analysis.trend_direction == 1:
                return "TREND_REVERSAL"

        return None

    # ========================================================================
    # Position Management
    # ========================================================================

    async def open_position(
        self,
        symbol: str,
        signal_type: str,
        current_price: float,
        confidence: float,
        metadata: Optional[Dict] = None,
    ) -> None:
        """Open new trend-following position.

        LONG: Buy the asset (expect price to increase)
        SHORT: Sell the asset (expect price to decrease)

        Args:
            symbol: Trading symbol for the position
            signal_type: "LONG" or "SHORT"
            current_price: Current market price
            confidence: Confidence score (0-1)
            metadata: Additional metadata for the signal
        """
        side = "BUY" if signal_type == "LONG" else "SELL"

        leg = TradeLeg(
            symbol=symbol,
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
        trading_signal_count.labels(symbol=symbol, signal_type=signal_type).inc()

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
        trading_signal_count.labels(symbol=leg.symbol, signal_type="CLOSE").inc()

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

    def _log_throttled(self, symbol: str, key: str, message: str) -> None:
        """Log message only if log_interval has elapsed since last log.

        Args:
            symbol: Trading symbol for throttling context
            key: Log category key
            message: Message to log
        """
        current_time = time.time()
        if current_time - self.last_log_time[symbol].get(key, 0) >= self.log_interval:
            logger.info(message)
            self.last_log_time[symbol][key] = current_time
