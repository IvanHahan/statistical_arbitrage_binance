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
from typing import Dict, List, Optional
from uuid import uuid4

import numpy as np
from pydantic import BaseModel

from src.domain import Candlestick, Position, Signal, TickData, TradeLeg
from src.monitoring.metrics import trading_signal_count
from src.position_manager import BasePositionManager
from src.strategies.base_strategy import BaseStrategy
from src.strategies.price_tracker import PriceTracker, PriceTrackerConfig, TrendAnalysis
from src.streams.consumer import BaseConsumer
from src.streams.publisher import BasePublisher
from src.utils.logging import logger

warnings.filterwarnings("ignore", category=np.exceptions.RankWarning)


class TrendStrategyConfig(BaseModel):
    """Configuration for TrendStrategy."""

    # Trading symbols
    symbols: List[str] = ["BTCUSDT"]

    rsi_overbought: float = 70.0  # RSI overbought threshold
    rsi_oversold: float = 30.0  # RSI oversold threshold

    min_adx: float = 25.0  # Minimum ADX for trend confirmation

    min_ema_diff_pct: float = 0.001  # Minimum EMA difference (0.1%)
    price_tracker: PriceTrackerConfig

    # Position management
    max_positions: int = 1  # Maximum concurrent positions

    # Data processing
    stream_prefix: str = "market_data"
    backoff_entry_sec: float = 1.5  # Seconds to wait before re-entering a position

    # Logging
    log_interval: float = 30.0  # Seconds between periodic logs


# ============================================================================
# Main Strategy Class
# ============================================================================


class TrendStrategy(BaseStrategy):
    """Trend-following strategy using EMA crossovers and momentum indicators."""

    strategy_name = "trend_strategy"

    def __init__(
        self,
        config: TrendStrategyConfig,
        position_manager: BasePositionManager,
        publisher: Optional[BasePublisher] = None,
        consumer: Optional[BaseConsumer] = None,
    ):
        super().__init__()

        # Core configuration
        self.symbols = config.symbols
        self.rsi_overbought = config.rsi_overbought
        self.rsi_oversold = config.rsi_oversold
        self.min_adx = config.min_adx
        self.min_ema_diff_pct = config.min_ema_diff_pct
        self.max_positions = config.max_positions
        self.config = config
        # Components
        self.position_manager = position_manager
        self.publisher = publisher
        self.consumer = consumer
        self.is_listening = False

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
            symbol: PriceTracker(config.price_tracker) for symbol in self.symbols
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
                        f"Insufficient data: {len(self.price_trackers[symbol].candles)}/"
                        f"{self.config.price_tracker.lookback_period} for {symbol}",
                    )
        except (ValueError, KeyError) as e:
            logger.error(f"Error processing tick for {tick.symbol}: {e}")

    async def process(self) -> Optional[Signal]:
        """Main strategy processing: analyze trend and manage positions for all symbols."""
        for symbol in self.symbols:
            if self._has_sufficient_data(symbol):
                await self.process_symbol(symbol)

    async def process_symbol(self, symbol: str) -> Optional[Signal]:
        try:
            current_price = self.price_trackers[symbol].current_candle.close
            analysis = self.price_trackers[symbol].analyze_trend()

            all_positions = await self.position_manager.get_active_positions(
                strategy_type=self.strategy_name
            )
            symbol_positions = [p for p in all_positions if p.legs[0].symbol == symbol]

            await self._manage_exits(symbol, current_price, analysis, symbol_positions)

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

    def _has_sufficient_data(self, symbol: str) -> bool:
        tracker = self.price_trackers[symbol]
        return tracker.has_sufficient_data()

    async def _manage_entries(
        self,
        symbol: str,
        analysis: TrendAnalysis,
        current_price: float,
        n_active_positions: int,
    ) -> None:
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
