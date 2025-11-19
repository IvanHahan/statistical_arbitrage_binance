"""Pairs trading strategy implementation using correlation and z-score analysis."""

import asyncio
import json
import time
import warnings
from collections import deque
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


class PairsStrategyConfig(BaseModel):
    """Configuration for PairsStrategy."""

    pair: tuple[str, str] = ("BTCUSDT", "ETHUSDT")
    lookback_period: int = 500
    zscore_entry: float = 2.0
    zscore_exit: float = 0.5
    min_correlation: float = 0.7
    max_holding_period: int = 86400  # in seconds, default 24 hours
    max_positions: int = 1  # Maximum concurrent active pairs
    drift_threshold: float = 20  # Maximum allowed drift in ratio before exit
    stream_prefix: str = "market_data"
    ema_period: int = 10  # Period for exponential moving average
    tick_accumulation_period: float = (
        0.5  # Accumulate ticks over this many seconds (e.g., 0.5)
    )
    log_interval: float = 5.0  # How often to log metrics (in seconds)


class PairsStrategy(BaseStrategy):

    strategy_name = "pairs_strategy"

    def __init__(
        self,
        config: PairsStrategyConfig,
        position_manager: PositionManager,
        publisher: Optional[BasePublisher] = None,
        consumer: Optional[BaseConsumer] = None,
    ):
        super().__init__()

        self.pair = tuple(config.pair)  # e.g., ("BTCUSDT", "ETHUSDT")
        self.lookback_period = config.lookback_period
        self.zscore_entry = config.zscore_entry
        self.zscore_exit = config.zscore_exit
        self.min_correlation = config.min_correlation
        self.max_holding_period = config.max_holding_period  # Default 24h
        self.max_positions = config.max_positions  # Maximum concurrent active pairs
        self.drift_threshold = config.drift_threshold  # Max allowed drift in ratio
        self.position_manager = position_manager
        self.publisher = publisher
        self.consumer = consumer
        self.is_listening = False
        if self.consumer:
            consumer.parser = lambda data: TickData(**json.loads(data["data"]))
            self.consumer.register_callback(
                f"{config.stream_prefix}:{self.pair[0]}", self.on_tick
            )
            self.consumer.register_callback(
                f"{config.stream_prefix}:{self.pair[1]}", self.on_tick
            )

        # Price history buffers (FIFO)
        self.prices: Dict[str, deque] = {
            symbol: deque(maxlen=self.lookback_period) for symbol in self.pair
        }

        # EMA buffers and smoothed prices
        self.ema_period = config.ema_period
        self.ema_values: Dict[str, deque] = {
            symbol: deque(maxlen=self.lookback_period) for symbol in self.pair
        }
        self.ema_initialized: Dict[str, bool] = {symbol: False for symbol in self.pair}

        # Tick accumulation over configurable time periods
        self.tick_accumulation_period = config.tick_accumulation_period
        self.tick_buffers: Dict[str, List[float]] = {symbol: [] for symbol in self.pair}
        self.last_tick_time: Dict[str, float] = {
            symbol: time.time() for symbol in self.pair
        }

        # Periodic logging tracking
        self.log_interval = config.log_interval
        self.last_log_time: Dict[str, float] = {
            "market": 0,
            "insufficient_data": 0,
            "exit_eval": 0,
        }

        logger.info(
            f"PairsStrategy initialized for {self.pair[0]}/{self.pair[1]} "
            f"with lookback={self.lookback_period}, "
            f"zscore_entry={self.zscore_entry}, "
            f"zscore_exit={self.zscore_exit}, "
            f"min_correlation={self.min_correlation}"
        )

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
        try:
            # Process accumulated tick and check if we should analyze
            if self._process_accumulated_tick(tick.symbol, tick.price):
                if self._has_sufficient_data():
                    await self.process()
                else:
                    current_time = time.time()
                    if (
                        current_time - self.last_log_time["insufficient_data"]
                        >= self.log_interval
                    ):
                        logger.info(
                            f"Insufficient data for analysis: "
                            f"{len(self.prices[self.pair[0]])}/{self.lookback_period} for {self.pair[0]}, "
                            f"{len(self.prices[self.pair[1]])}/{self.lookback_period} for {self.pair[1]}"
                        )
                        self.last_log_time["insufficient_data"] = current_time

        except (ValueError, KeyError) as e:
            logger.error(f"Error processing tick for {tick.symbol}: {e}")

    def _process_accumulated_tick(self, symbol: str, price: float) -> bool:
        """Accumulate tick and return True if accumulation period has elapsed.

        Args:
            symbol: Trading symbol
            price: Tick price

        Returns:
            True if a new accumulated average has been stored
        """
        current_time = time.time()

        # Accumulate tick into buffer
        self.tick_buffers[symbol].append(price)

        # Check if accumulation period has elapsed
        if current_time - self.last_tick_time[symbol] >= self.tick_accumulation_period:
            # Calculate average price over the period
            avg_price = float(np.mean(self.tick_buffers[symbol]))

            # Add average to price history
            self.prices[symbol].append(avg_price)

            # Update EMA for smoothed price
            ema_value = self._update_ema(symbol, avg_price)
            self.ema_values[symbol].append(ema_value)

            # Reset buffer and timestamp
            self.tick_buffers[symbol] = []
            self.last_tick_time[symbol] = current_time
            # logger.info(
            #     f"Updated {symbol}: avg_price={avg_price:.2f}, ema={ema_value:.2f}"
            # )

            return True

        return False

    async def process(self) -> Optional[Signal]:
        try:
            # Prepare market data
            ema_prices1, ema_prices2, cur_price1, cur_price2 = (
                self._prepare_market_data()
            )
            analysis = self._analyze_market(ema_prices1, ema_prices2)

            # Get active positions and manage them
            active_positions = await self.position_manager.get_active_positions(
                self.strategy_name
            )

            # Attempt to close existing positions
            await self._manage_exits(ema_prices1[-1], ema_prices2[-1], active_positions)

            # Attempt to open new positions
            await self._manage_entries(
                analysis, cur_price1, cur_price2, len(active_positions)
            )

        except Exception as e:
            logger.error(f"Error in process method: {e}")
            raise

    def _prepare_market_data(self) -> tuple[np.ndarray, np.ndarray, float, float]:
        """Prepare current market data from EMA prices.

        Returns:
            Tuple of (ema_prices1, ema_prices2, cur_price1, cur_price2)
        """
        ema_prices1, ema_prices2 = self._get_ema_prices()
        return ema_prices1, ema_prices2, float(ema_prices1[-1]), float(ema_prices2[-1])

    def _analyze_market(self, prices1: np.ndarray, prices2: np.ndarray) -> Dict:
        """Analyze market data and compute trading metrics.

        Args:
            prices1: Price history for first symbol
            prices2: Price history for second symbol

        Returns:
            Dictionary with analysis metrics
        """
        ratio = calculate_ratio(prices2, prices1)
        spread = compute_spread(prices1, prices2, ratio)
        mean_spread = np.mean(spread)
        std_spread = np.std(spread)
        correlation = compute_correlation(prices1, prices2)
        z_score = compute_z_score(spread[-1], mean_spread, std_spread)

        # Periodic logging
        current_time = time.time()
        if current_time - self.last_log_time["market"] >= self.log_interval:
            logger.info(f"Pair {self.pair[0]}/{self.pair[1]} - z_score={z_score:.4f}")
            self.last_log_time["market"] = current_time

        return {
            "ratio": ratio,
            "spread": spread,
            "mean_spread": mean_spread,
            "std_spread": std_spread,
            "correlation": correlation,
            "z_score": z_score,
        }

    async def _manage_exits(
        self, price1: float, price2: float, active_positions: List[Position]
    ) -> None:
        """Evaluate and close positions if exit conditions are met.

        Args:
            price1: Current price of first symbol
            price2: Current price of second symbol
            active_positions: List of active positions
        """
        for position in active_positions:
            exit_signal = await self._determine_exit_signal(price1, price2, position)
            if exit_signal is not None:
                await self.close_position(position, price1, price2, reason=exit_signal)
                await asyncio.sleep(1)

    async def _manage_entries(
        self, analysis: Dict, cur_price1: float, cur_price2: float, n_positions: int
    ) -> None:
        """Evaluate and open positions if entry conditions are met.

        Args:
            analysis: Market analysis dictionary
            cur_price1: Current price of first symbol
            cur_price2: Current price of second symbol
            n_positions: Current number of active positions
        """
        open_signal = await self._determine_open_signal(
            analysis["z_score"], analysis["correlation"], n_positions
        )

        if open_signal is not None:
            confidence = self._calculate_confidence(
                analysis["correlation"], analysis["z_score"]
            )
            await self.open_position(
                open_signal,
                analysis["ratio"],
                cur_price1,
                cur_price2,
                confidence,
                metadata={
                    "ratio": analysis["ratio"],
                    "mean_spread": analysis["mean_spread"],
                    "std_spread": analysis["std_spread"],
                    "z_score": analysis["z_score"],
                },
            )
            await asyncio.sleep(1)

    def _calculate_confidence(self, correlation: float, z_score: float) -> float:
        """Calculate entry confidence based on metrics.

        Args:
            correlation: Price correlation
            z_score: Current z-score

        Returns:
            Confidence value between 0 and 1
        """
        correlation_confidence = min(1.0, abs(correlation) / self.min_correlation)
        zscore_confidence = min(1.0, abs(z_score) / self.zscore_entry)
        return (correlation_confidence + zscore_confidence) / 2

    def _get_ema_prices(self) -> tuple[np.ndarray, np.ndarray]:
        """Get smoothed EMA prices for both symbols.

        Returns:
            Tuple of (ema_prices1, ema_prices2) as numpy arrays
        """
        symbol1, symbol2 = self.pair
        ema_prices1 = np.array(self.ema_values[symbol1])
        ema_prices2 = np.array(self.ema_values[symbol2])
        return ema_prices1, ema_prices2

    async def _determine_open_signal(
        self,
        z_score: float,
        correlation: float,
        n_active_positions: int,
    ):
        entry_signal = None
        if z_score < -self.zscore_entry:
            entry_signal = "LONG_PAIR"
        elif z_score > self.zscore_entry:
            entry_signal = "SHORT_PAIR"

        correlation_is_high = correlation > self.min_correlation
        positions_available = n_active_positions < self.max_positions
        entry_signal_detected = entry_signal is not None
        if positions_available and entry_signal_detected:
            return entry_signal

    async def _determine_exit_signal(
        self,
        price_1: float,
        price_2: float,
        active_position: Position,
    ) -> Optional[str]:
        """Determine if a position should be exited.

        Args:
            price_1: Current price of first symbol
            price_2: Current price of second symbol
            active_position: Position to evaluate

        Returns:
            Exit signal reason or None
        """
        pos_ratio = active_position.metadata["ratio"]
        pos_mean_spread = active_position.metadata["mean_spread"]
        pos_std_spread = active_position.metadata["std_spread"]
        pos_spread = price_1 - pos_ratio * price_2
        z_position = compute_z_score(pos_spread, pos_mean_spread, pos_std_spread)
        holding_period = (
            datetime.now(timezone.utc) - active_position.entry_time
        ).total_seconds()

        current_time = time.time()
        if current_time - self.last_log_time["exit_eval"] >= self.log_interval:
            logger.info(
                f"Evaluating exit for position {active_position.id}: "
                f"z_position={z_position:.4f}, holding_period={holding_period:.2f}s"
            )
            self.last_log_time["exit_eval"] = current_time

        if abs(z_position) < self.zscore_exit:
            return "MEAN_REVERSION"
        elif holding_period > self.max_holding_period:
            return "TIMEOUT"

        return None

    async def open_position(
        self,
        signal_type: str,
        ratio: float,
        price1: float,
        price2: float,
        confidence: float,
        metadata: Optional[Dict] = None,
    ) -> None:
        """Open a new pairs trading position.

        Args:
            signal_type: "LONG_PAIR" or "SHORT_PAIR"
            ratio: Current price ratio between the two symbols
        """

        leg1_side = "BUY" if signal_type == "LONG_PAIR" else "SELL"
        leg2_side = "SELL" if signal_type == "LONG_PAIR" else "BUY"

        leg1 = TradeLeg(
            symbol=self.pair[0],
            side=leg1_side,
            price=price1,
        )
        leg2 = TradeLeg(
            symbol=self.pair[1],
            side=leg2_side,
            ratio=ratio,  # To be determined by position sizing logic
            price=price2,
        )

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
        self, position: Position, price1: float, price2: float, reason: str = ""
    ) -> None:
        """Close an existing pairs trading position.

        Args:
            position: Position to close
        """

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

    def _update_ema(self, symbol: str, price: float) -> float:
        """Calculate and update EMA for a given symbol.

        Args:
            symbol: Trading symbol
            price: Current price

        Returns:
            The calculated EMA value
        """
        if not self.ema_initialized[symbol]:
            # Initialize EMA with the first price (or use SMA of available prices)
            if len(self.prices[symbol]) < self.ema_period:
                # Use simple average of available prices
                ema = price
            else:
                # Use SMA of first ema_period prices
                recent_prices = list(self.prices[symbol])[-self.ema_period :]
                ema = np.mean(recent_prices)
            self.ema_initialized[symbol] = True
            return ema

        # Calculate EMA using the standard formula
        # EMA = (Price - Previous EMA) * multiplier + Previous EMA
        # multiplier = 2 / (ema_period + 1)
        multiplier = 2 / (self.ema_period + 1)
        previous_ema = (
            self.ema_values[symbol][-1] if len(self.ema_values[symbol]) > 0 else price
        )
        ema = (price - previous_ema) * multiplier + previous_ema
        return ema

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

    async def _publish_signal(self, signal: Signal) -> None:
        """Publish signal to Redis stream.

        Args:
            signal: Signal to publish
        """
        stream_name = f"signals:{self.strategy_name.lower()}"

        # Convert signal to dict for Redis
        signal_data = signal.model_dump_json()

        entry_id = await self.publisher.publish(stream_name, signal_data)

        if entry_id:
            logger.debug(
                f"Published signal {signal.id} to {stream_name} with entry_id {entry_id}"
            )
        else:
            logger.error(f"Failed to publish signal {signal.id} to {stream_name}")

    def get_metrics(self) -> Dict:
        """Get strategy metrics and state.

        Returns:
            Dict with metrics including signal counts, buffers, state
        """
        return {
            "strategy": self.strategy_name,
            "pair": self.pair,
            "buffer_sizes": {symbol: len(self.prices[symbol]) for symbol in self.pair},
        }


def compute_spread(
    prices1: np.ndarray, prices2: np.ndarray, ratio: float
) -> np.ndarray:
    spread = prices1 - ratio * prices2
    return spread


def compute_z_score(current_spread, mean_spread, std_spread) -> float:
    return (current_spread - mean_spread) / (std_spread + 1e-10)


def calculate_ratio(prices2: np.ndarray, prices1: np.ndarray) -> float:
    ratio = np.linalg.lstsq(prices2[:, None], prices1[:, None], rcond=None)[0][0][0]
    return float(ratio)


def compute_correlation(prices1: np.ndarray, prices2: np.ndarray) -> float:
    correlation = np.corrcoef(prices1, prices2)[0, 1]
    return correlation
