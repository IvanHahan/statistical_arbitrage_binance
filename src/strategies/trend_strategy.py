"""Trend-following strategy implementation using momentum indicators.

This module implements a trend-following strategy that:
1. Monitors price trends using EMA crossovers (fast/slow)
2. Uses RSI for overbought/oversold filtering
3. Uses ADX for trend strength confirmation
4. Opens positions in the direction of the trend
5. Closes positions on trend reversal or take-profit/stop-loss
"""

import asyncio
import time
import warnings
from typing import Any, Dict, List, Optional, Set, cast
from uuid import uuid4

import numpy as np
from pydantic import BaseModel

from src.domain import Candlestick, Position, Signal, TickData, TradeLeg
from src.data_operations.positions import PositionCRUD
from src.strategies.continuous_strategy import ContinuousStrategy, TickListener
from src.strategies.price_tracker import PriceTracker, PriceTrackerConfig, TrendAnalysis
from src.services.event_bus import EventType, get_bus
from src.services.event_bus.in_memory import Listener
from src.services.event_bus.market_symbols import publish_market_symbols_updated
from src.services.event_bus.payloads import parse_tick_data
from src.services.event_bus.service import RedisEventBusService
from src.utils.logging import logger

warnings.filterwarnings("ignore", category=np.exceptions.RankWarning)


class TrendStrategyConfig(BaseModel):
    """Configuration for TrendStrategy."""

    # Trading symbols
    symbols: List[str] = ["BTCUSDT"]

    rsi_overbought: float = 70.0  # RSI overbought threshold
    rsi_oversold: float = 30.0  # RSI oversold threshold

    min_adx: float = 25.0  # Minimum ADX for trend confirmation
    min_atr: float = 0.0005  # Minimum ATR for volatility filter
    min_ema_slope: float = 0.001  # Minimum EMA slope

    min_ema_distance_pct: float = 0.0015  # Minimum EMA difference (0.1%)
    min_momentum_pct: float = 0.002
    price_tracker: PriceTrackerConfig = PriceTrackerConfig()

    # Consecutive candle confirmation
    entry_candle_confirmations: int = 1  # Require N consecutive candles for entry
    exit_candle_confirmations: int = 3  # Require N consecutive candles for exit

    # Position management
    max_positions: int = 1  # Maximum concurrent positions

    # Data processing
    stream_prefix: str = "market_data"
    backoff_entry_sec: float = 1.5  # Seconds to wait before re-entering a position

    # Logging
    log_interval: float = 30.0  # Seconds between periodic logs
    take_profit_pct: float = 0.001  # Take profit percentage for positions


# ============================================================================
# Main Strategy Class
# ============================================================================


class TrendStrategy(ContinuousStrategy, TickListener):
    """Trend-following strategy using EMA crossovers and momentum indicators."""

    strategy_name = "trend_strategy"

    # Signal type constants
    SIGNAL_LONG = "LONG"
    SIGNAL_SHORT = "SHORT"
    EXIT_TREND_REVERSAL_BEARISH = "TREND_REVERSAL_BEARISH"
    EXIT_TREND_REVERSAL_BULLISH = "TREND_REVERSAL_BULLISH"
    EXIT_MOMENTUM_REVERSAL_DOWN = "MOMENTUM_REVERSAL_DOWN"
    EXIT_MOMENTUM_REVERSAL_UP = "MOMENTUM_REVERSAL_UP"
    EXIT_WEAK_TREND = "WEAK_TREND"
    EXIT_RSI_OVERBOUGHT = "RSI_OVERBOUGHT"
    EXIT_RSI_OVERSOLD = "RSI_OVERSOLD"
    EXIT_EMA_CONVERGENCE = "EMA_CONVERGENCE"

    def __init__(
        self,
        config: TrendStrategyConfig,
        position_crud: PositionCRUD,
        *,
        event_bus_service: Optional[RedisEventBusService] = None,
        db_pool: Optional[Any] = None,
        strategy_name: Optional[str] = None,
    ):
        super().__init__(strategy_name=strategy_name)

        # Core configuration
        self._configured_symbols = config.symbols
        self.rsi_overbought = config.rsi_overbought
        self.rsi_oversold = config.rsi_oversold
        self.min_adx = config.min_adx
        self.min_ema_distance_pct = config.min_ema_distance_pct
        self.min_ema_slope = config.min_ema_slope
        self.min_atr = config.min_atr
        self.min_momentum_pct = config.min_momentum_pct
        self.max_positions = config.max_positions
        self.entry_candle_confirmations = config.entry_candle_confirmations
        self.exit_candle_confirmations = config.exit_candle_confirmations
        self.config = config
        # Components
        self.position_crud = position_crud
        self._event_bus_service = event_bus_service
        self._listeners: list[Listener] = []

        # Per-symbol state tracking
        self._last_entry_time: Dict[str, float] = {
            symbol: 0.0 for symbol in self._configured_symbols
        }

        # Signal tracking for consecutive confirmations
        self._entry_signals: Dict[str, Dict[str, int]] = {
            symbol: {self.SIGNAL_LONG: 0, self.SIGNAL_SHORT: 0}
            for symbol in self._configured_symbols
        }
        self._exit_signals: Dict[str, Dict[str, int]] = {
            symbol: {
                self.EXIT_TREND_REVERSAL_BEARISH: 0,
                self.EXIT_TREND_REVERSAL_BULLISH: 0,
                self.EXIT_MOMENTUM_REVERSAL_DOWN: 0,
                self.EXIT_MOMENTUM_REVERSAL_UP: 0,
                self.EXIT_WEAK_TREND: 0,
                self.EXIT_RSI_OVERBOUGHT: 0,
                self.EXIT_RSI_OVERSOLD: 0,
                self.EXIT_EMA_CONVERGENCE: 0,
            }
            for symbol in self._configured_symbols
        }

        # Price trackers - one per symbol
        self.price_trackers: Dict[str, PriceTracker] = {
            symbol: PriceTracker(config.price_tracker)
            for symbol in self._configured_symbols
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
            for symbol in self._configured_symbols
        }

        logger.info(
            f"TrendStrategy initialized: symbols={self._configured_symbols}, "
            f"min_adx={self.min_adx}, "
        )

    def validate_signal(self, signal: Signal) -> bool:
        return True

    # ========================================================================
    # TickListener interface
    # ========================================================================

    @property
    def symbols(self) -> Set[str]:
        """Return symbols with active price trackers."""
        return set(self.price_trackers.keys())

    # ========================================================================
    # Public API
    # ========================================================================

    def start_listening(self) -> None:
        """Subscribe to market ticks on the event bus."""
        if not self._event_bus_service:
            logger.error("Event bus not configured; cannot start listening.")
            return

        for symbol in self._configured_symbols:
            if symbol not in self.price_trackers:
                self.price_trackers[symbol] = PriceTracker(self.config.price_tracker)

        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.MARKET_TICK,
                self._on_market_tick_event,
            )
        )

        logger.info("TrendStrategy starting to listen for tick data")
        super().start_listening()
        self._schedule_market_symbols(self._configured_symbols)

    def stop_listening(self) -> None:
        """Stop listening for tick data."""
        super().stop_listening()
        if self._event_bus_service:
            for listener in list(self._listeners):
                self._event_bus_service.remove_listener(listener)
            self._listeners.clear()
            self._schedule_market_symbols([])
        logger.info("TrendStrategy stopped listening for tick data")

    def _schedule_market_symbols(self, symbols: list[str]) -> None:
        if self._event_bus_service is None:
            return
        coro = publish_market_symbols_updated(
            self._event_bus_service,
            source=self.strategy_name,
            symbols=symbols,
        )
        try:
            asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            pass

    async def _on_market_tick_event(self, payload: dict) -> None:
        if not self.is_running:
            return
        tick = parse_tick_data(payload)
        if tick.symbol in self._configured_symbols:
            await self.on_tick(tick)

    def load_historical_data(
        self, ticks_histories: Dict[str, List[Candlestick]]
    ) -> None:
        for symbol in self._configured_symbols:
            if symbol not in ticks_histories:
                logger.warning(
                    f"No historical data for {symbol} to load into TrendStrategy"
                )
                continue

            candles = ticks_histories[symbol]
            for candle in candles:
                self.price_trackers[symbol].add_candlestick(candle)

            logger.info(f"Loaded {len(candles)} historical data points for {symbol}")

    async def on_tick(self, tick: TickData) -> None:
        """Handle incoming tick data and react immediately."""
        try:
            symbol = tick.symbol
            if symbol not in self.price_trackers:
                logger.warning(f"Received tick for untracked symbol: {symbol}")
                return

            # Add tick to the appropriate tracker
            self.price_trackers[symbol].add_tick(tick)

            # Only process when a new candlestick is formed
            if self._has_sufficient_data(symbol):
                await self.process_symbol(symbol)
                self.price_trackers[symbol].candles.popleft()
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
        """Analyze trend and manage positions for all symbols."""
        for symbol in self._configured_symbols:
            if self._has_sufficient_data(symbol):
                await self.process_symbol(symbol)
        return None

    async def process_symbol(self, symbol: str) -> Optional[Signal]:
        try:
            current_candle = self.price_trackers[symbol].current_candle
            if current_candle is None:
                return None
            current_price = current_candle.close
            analysis = self.price_trackers[symbol].analyze_trend()
            if analysis is None:
                return None

            all_positions = await self.position_crud.get_active_positions(
                strategy_type=self.strategy_name
            )
            symbol_positions = [p for p in all_positions if p.legs[0].symbol == symbol]

            await self._manage_exits(symbol, current_price, analysis, symbol_positions)

            now = time.time()
            if now - self._last_entry_time[symbol] >= self.config.backoff_entry_sec:
                await self._manage_entries(
                    symbol,
                    analysis,
                    current_price,
                    len(symbol_positions),
                )
            else:
                logger.debug(
                    "Skipping entry management for "
                    f"{symbol}: only {now - self._last_entry_time[symbol]:.1f}s "
                    "since last entry."
                )

        except Exception as e:
            logger.error(f"Error in process_symbol({symbol}): {e}", exc_info=True)
            raise

        return None

    def _has_sufficient_data(self, symbol: str) -> bool:
        tracker = self.price_trackers[symbol]
        return tracker.has_sufficient_data

    async def _manage_entries(
        self,
        symbol: str,
        analysis: TrendAnalysis,
        current_price: float,
        n_active_positions: int,
    ) -> None:
        entry_signal = await self._should_open_position(
            symbol, analysis, n_active_positions
        )

        if entry_signal is not None:
            confidence = self._calculate_confidence(analysis)
            await self.open_position(
                symbol,
                entry_signal,
                current_price,
                confidence,
                metadata={
                    "reason": f"TREND_FOLLOWING_ENTRY {entry_signal}",
                },
            )
            self._last_entry_time[symbol] = time.time()
            # await asyncio.sleep(30)  # Rate limiting

    async def _should_open_position(
        self,
        symbol: str,
        analysis: TrendAnalysis,
        n_active_positions: int,
    ) -> Optional[str]:
        """
        Decide whether to open a position based on TrendAnalysis metrics
        and bot configuration (fee-aware, momentum, volatility, etc.)
        Tracks consecutive signals and only opens when threshold is reached.
        """

        # 1️⃣ Check position capacity
        if n_active_positions >= self.max_positions:
            self._reset_entry_signals(symbol)
            return None

        # 2️⃣ Trend strength filter (ADX / trend_strength)
        if analysis.trend_strength < self.min_adx:
            self._log_throttled(
                symbol,
                "entry_eval",
                f"[{symbol}] Entry rejected: "
                f"trend_strength={analysis.trend_strength:.2f} < "
                f"min_adx={self.min_adx}",
            )
            self._reset_entry_signals(symbol)
            return None

        # 3️⃣ EMA distance filter (fee-aware)
        if abs(analysis.ema_diff_pct) < self.min_ema_distance_pct:
            self._log_throttled(
                symbol,
                "entry_eval",
                f"[{symbol}] Entry rejected: "
                f"EMA diff={analysis.ema_diff_pct:.4f} < "
                f"min_distance={self.min_ema_distance_pct}",
            )
            self._reset_entry_signals(symbol)
            return None

        # 4️⃣ EMA slope filter (trend angle)
        if abs(analysis.ema_slope) < self.min_ema_slope:
            self._log_throttled(
                symbol,
                "entry_eval",
                f"[{symbol}] Entry rejected: "
                f"EMA slope={analysis.ema_slope:.6f} < "
                f"min_slope={self.min_ema_slope}",
            )
            self._reset_entry_signals(symbol)
            return None

        # 5️⃣ Volatility filter (ATR)
        if analysis.atr < self.min_atr:
            self._log_throttled(
                symbol,
                "entry_eval",
                f"[{symbol}] Entry rejected: "
                f"ATR={analysis.atr:.6f} < min_atr={self.min_atr}",
            )
            self._reset_entry_signals(symbol)
            return None

        # 6️⃣ Momentum filter
        if abs(analysis.momentum) < self.min_momentum_pct:
            self._log_throttled(
                symbol,
                "entry_eval",
                f"[{symbol}] Entry rejected: "
                f"momentum={analysis.momentum:.4f}% < "
                f"min_momentum={self.min_momentum_pct}%",
            )
            self._reset_entry_signals(symbol)
            return None

        # 7️⃣ RSI overbought/oversold filter
        if analysis.trend_direction == 1 and analysis.rsi > self.rsi_overbought:
            self._log_throttled(
                symbol,
                "entry_eval",
                f"[{symbol}] LONG rejected: "
                f"RSI={analysis.rsi:.2f} > "
                f"overbought={self.rsi_overbought}",
            )
            self._reset_entry_signals(symbol)
            return None
        if analysis.trend_direction == -1 and analysis.rsi < self.rsi_oversold:
            self._log_throttled(
                symbol,
                "entry_eval",
                f"[{symbol}] SHORT rejected: "
                f"RSI={analysis.rsi:.2f} < "
                f"oversold={self.rsi_oversold}",
            )
            self._reset_entry_signals(symbol)
            return None

        # 8️⃣ Track consecutive signals and confirm entry
        if analysis.trend_direction == 1:
            self._entry_signals[symbol][self.SIGNAL_LONG] += 1
            self._entry_signals[symbol][self.SIGNAL_SHORT] = 0  # Reset opposite signal

            if (
                self._entry_signals[symbol][self.SIGNAL_LONG]
                >= self.entry_candle_confirmations
            ):
                self._log_throttled(
                    symbol,
                    "entry_eval",
                    f"[{symbol}] LONG signal confirmed "
                    f"({self._entry_signals[symbol][self.SIGNAL_LONG]} consecutive): "
                    f"ema_diff={analysis.ema_diff_pct * 100:.4f}%, "
                    f"ema_slope={analysis.ema_slope:.6f}, "
                    f"momentum={analysis.momentum:.4f}%, "
                    f"rsi={analysis.rsi:.2f}, adx={analysis.trend_strength:.2f}, "
                    f"atr={analysis.atr:.6f}",
                )
                self._reset_entry_signals(symbol)
                return self.SIGNAL_LONG
            else:
                logger.debug(
                    f"[{symbol}] LONG signal "
                    f"{self._entry_signals[symbol][self.SIGNAL_LONG]}/"
                    f"{self.entry_candle_confirmations}"
                )
                return None

        if analysis.trend_direction == -1:
            self._entry_signals[symbol][self.SIGNAL_SHORT] += 1
            self._entry_signals[symbol][self.SIGNAL_LONG] = 0  # Reset opposite signal

            if (
                self._entry_signals[symbol][self.SIGNAL_SHORT]
                >= self.entry_candle_confirmations
            ):
                self._log_throttled(
                    symbol,
                    "entry_eval",
                    f"[{symbol}] SHORT signal confirmed "
                    f"({self._entry_signals[symbol][self.SIGNAL_SHORT]} consecutive): "
                    f"ema_diff={analysis.ema_diff_pct * 100:.4f}%, "
                    f"ema_slope={analysis.ema_slope:.6f}, "
                    f"momentum={analysis.momentum:.4f}%, "
                    f"rsi={analysis.rsi:.2f}, adx={analysis.trend_strength:.2f}, "
                    f"atr={analysis.atr:.6f}",
                )
                self._reset_entry_signals(symbol)
                return self.SIGNAL_SHORT
            else:
                logger.debug(
                    f"[{symbol}] SHORT signal "
                    f"{self._entry_signals[symbol][self.SIGNAL_SHORT]}/"
                    f"{self.entry_candle_confirmations}"
                )
                return None

        # No clear trend direction
        self._reset_entry_signals(symbol)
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
        for position in active_positions:
            exit_reason = await self._should_exit_position(
                symbol, current_price, analysis, position
            )
            if exit_reason is not None:
                await self.close_position(position, current_price, reason=exit_reason)
                await asyncio.sleep(5)  # Rate limiting

    async def _should_exit_position(
        self,
        symbol: str,
        current_price: float,
        analysis: TrendAnalysis,
        position: Position,
    ) -> Optional[str]:
        is_long = position.legs[0].side == "LONG"

        if position.unrealized_pnl_pct >= self.config.take_profit_pct:
            return "TAKE_PROFIT_HIT"

        if position.total_unrealized_pnl < 2:
            return None

        # Check each exit condition and track signals
        exit_signals_triggered = []

        # 1️⃣ Trend reversal: EMA crossover in opposite direction
        if is_long and analysis.trend_direction == -1:
            exit_signals_triggered.append("TREND_REVERSAL_BEARISH")

        if not is_long and analysis.trend_direction == 1:
            exit_signals_triggered.append("TREND_REVERSAL_BULLISH")

        # 2️⃣ Weakening trend: ADX drops below minimum threshold
        if (
            analysis.trend_strength < self.min_adx * 0.7
        ):  # Exit at 70% of entry threshold
            exit_signals_triggered.append("WEAK_TREND")

        # 3️⃣ Momentum reversal
        if is_long and analysis.momentum < -self.min_momentum_pct:
            exit_signals_triggered.append("MOMENTUM_REVERSAL_DOWN")

        if not is_long and analysis.momentum > self.min_momentum_pct:
            exit_signals_triggered.append("MOMENTUM_REVERSAL_UP")

        # 4️⃣ RSI extreme levels
        if is_long and analysis.rsi > self.rsi_overbought:
            exit_signals_triggered.append("RSI_OVERBOUGHT")

        if not is_long and analysis.rsi < self.rsi_oversold:
            exit_signals_triggered.append("RSI_OVERSOLD")

        # 5️⃣ EMA distance shrinking (trend weakening)
        if abs(analysis.ema_diff_pct) < self.min_ema_distance_pct * 0.5:
            exit_signals_triggered.append("EMA_CONVERGENCE")

        # If any exit signal triggered, track and check if confirmed
        if exit_signals_triggered:
            # If multiple signals triggered, pick the first one for consistency
            primary_signal = exit_signals_triggered[0]

            # Reset all other exit signals since we have a new trigger
            for signal_type in self._exit_signals[symbol]:
                if signal_type != primary_signal:
                    self._exit_signals[symbol][signal_type] = 0

            # Track this signal and check if threshold reached
            self._exit_signals[symbol][primary_signal] += 1

            if (
                self._exit_signals[symbol][primary_signal]
                >= self.exit_candle_confirmations
            ):
                # Build log message based on signal type
                if primary_signal == "TREND_REVERSAL_BEARISH":
                    log_msg = (
                        f"[{symbol}] EXIT LONG: "
                        "Trend reversal detected (bearish EMA crossover)"
                    )
                elif primary_signal == "TREND_REVERSAL_BULLISH":
                    log_msg = (
                        f"[{symbol}] EXIT SHORT: "
                        "Trend reversal detected (bullish EMA crossover)"
                    )
                elif primary_signal == "WEAK_TREND":
                    log_msg = (
                        f"[{symbol}] EXIT: Weakening trend "
                        f"(ADX={analysis.trend_strength:.2f} < "
                        f"{self.min_adx * 0.7:.2f})"
                    )
                elif primary_signal == "MOMENTUM_REVERSAL_DOWN":
                    log_msg = (
                        f"[{symbol}] EXIT LONG: "
                        f"Negative momentum detected ({analysis.momentum:.4f}%)"
                    )
                elif primary_signal == "MOMENTUM_REVERSAL_UP":
                    log_msg = (
                        f"[{symbol}] EXIT SHORT: "
                        f"Positive momentum detected ({analysis.momentum:.4f}%)"
                    )
                elif primary_signal == "RSI_OVERBOUGHT":
                    log_msg = (
                        f"[{symbol}] EXIT LONG: Overbought RSI "
                        f"({analysis.rsi:.2f} > {self.rsi_overbought})"
                    )
                elif primary_signal == "RSI_OVERSOLD":
                    log_msg = (
                        f"[{symbol}] EXIT SHORT: Oversold RSI "
                        f"({analysis.rsi:.2f} < {self.rsi_oversold})"
                    )
                elif primary_signal == "EMA_CONVERGENCE":
                    log_msg = (
                        f"[{symbol}] EXIT: EMAs converging "
                        f"(diff={analysis.ema_diff_pct:.4f}% < "
                        f"{self.min_ema_distance_pct * 0.5:.4f}%)"
                    )
                else:
                    log_msg = f"[{symbol}] EXIT: {primary_signal}"

                self._log_throttled(
                    symbol,
                    "exit_eval",
                    f"{log_msg} (confirmed after "
                    f"{self._exit_signals[symbol][primary_signal]} "
                    "consecutive signals)",
                )
                self._reset_exit_signals(symbol)
                return primary_signal
            else:
                logger.debug(
                    f"[{symbol}] Exit signal {primary_signal}: "
                    f"{self._exit_signals[symbol][primary_signal]}/"
                    f"{self.exit_candle_confirmations}"
                )
                return None
        else:
            # No exit signal triggered - reset all counters
            self._reset_exit_signals(symbol)
            return None

    # ========================================================================
    # Signal Tracking Helpers
    # ========================================================================

    def _reset_entry_signals(self, symbol: str) -> None:
        """Reset all entry signal counters for a symbol."""
        self._entry_signals[symbol][self.SIGNAL_LONG] = 0
        self._entry_signals[symbol][self.SIGNAL_SHORT] = 0

    def _reset_exit_signals(self, symbol: str) -> None:
        """Reset all exit signal counters for a symbol."""
        for signal_type in self._exit_signals[symbol]:
            self._exit_signals[symbol][signal_type] = 0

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
        leg = TradeLeg(
            symbol=symbol,
            side="BUY" if signal_type == "LONG" else "SELL",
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

    async def close_position(
        self,
        position: Position,
        current_price: float,
        reason: str = "",
    ) -> None:
        """Close existing trend position."""
        leg = position.legs[0]

        closing_leg = TradeLeg(
            id=leg.id,
            symbol=leg.symbol,
            side="SELL" if leg.side == "LONG" else "BUY",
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

    async def _publish_signal(self, signal: Signal) -> None:
        """Publish signal on the event bus."""
        await get_bus().publish(
            EventType.TRADE_SIGNAL,
            {"data": signal.model_dump_json()},
        )
        logger.debug(
            f"Published signal {signal.id} for strategy {self.strategy_name}"
        )

    # ========================================================================
    # Utilities
    # ========================================================================

    def get_metrics(self) -> dict:
        """Return strategy metrics."""
        return {
            "strategy": self.strategy_name,
            "symbols": {
                symbol: {
                    "buffer_size": tracker.get_buffer_size(),
                    "ema_initialized": len(tracker.candles) > 0,
                }
                for symbol, tracker in self.price_trackers.items()
            },
        }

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
