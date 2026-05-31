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
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional
from uuid import uuid4

import numpy as np
from pydantic import BaseModel

from src.domain import Candlestick, Position, Signal, TickData, TradeLeg
from src.monitoring.metrics import trading_signal_count
from src.position_manager import BasePositionManager
from src.strategies.base_strategy import BaseStrategy
from src.strategies.price_tracker import PriceTracker, PriceTrackerConfig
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


class PairSourceConfig(BaseModel):
    """Configuration for how pairs are sourced."""

    type: Literal["static", "discovered"] = "static"
    universe: list[str] | str = "top20"
    expiry_factor: float = 0.5
    auto_select: bool = False
    max_auto_pairs: int = 5
    lookback_days: int = 30
    universe_top_k: int = 20  # Number of top-volume symbols when universe is "top"-prefixed


class PairsStrategyConfig(BaseModel):
    """Configuration for PairsStrategy."""

    # Trading pairs - can specify multiple pairs to trade
    pairs: list[tuple[str, str]] = [("BTCUSDT", "ETHUSDT")]

    # Pair source configuration
    pair_source: PairSourceConfig = PairSourceConfig()

    # Statistical parameters
    zscore_entry: float = 2.0  # Enter when |z-score| > this
    zscore_exit: float = 0.5  # Exit when |z-score| < this
    min_correlation: float = 0.7  # Minimum required correlation

    # Position management
    max_positions_per_pair: int = 1  # Maximum concurrent positions per pair
    min_spread_pct: float = 0.001  # Minimum expected spread profit as % of position value (0.1%)

    # Data processing
    stream_prefix: str = "market_data"
    backoff_entry_sec: float = 1.5
    price_tracker: PriceTrackerConfig = PriceTrackerConfig()

    # Logging
    log_interval: float = 30.0  # Seconds between periodic logs

    # Exit logic
    symmetric_exit: bool = (
        False  # If True, exit only when z-score crosses to opposite extreme
    )


# ============================================================================
# Main Strategy Class
# ============================================================================


class PairsStrategy(BaseStrategy):
    """Statistical arbitrage strategy for correlated asset pairs."""

    strategy_name = "pairs_strategy"

    def __init__(
        self,
        config: PairsStrategyConfig,
        position_manager: BasePositionManager,
        publisher: Optional[BasePublisher] = None,
        consumer: Optional[BaseConsumer] = None,
    ):
        super().__init__()

        # Core configuration
        self.pairs = [tuple(pair) for pair in config.pairs]
        self.zscore_entry = config.zscore_entry
        self.zscore_exit = config.zscore_exit
        self.min_correlation = config.min_correlation
        self.max_positions_per_pair = config.max_positions_per_pair
        self.min_spread_pct = config.min_spread_pct
        self.config = config

        # Symmetric exit config
        self.symmetric_exit = config.symmetric_exit

        # Components
        self.position_manager = position_manager
        self.publisher = publisher
        self.consumer = consumer
        self.is_listening = False

        # Pair expiry tracking (for dynamically discovered pairs)
        self.pair_expiry: Dict[tuple[str, str], datetime] = {}
        self.discovered_pair_metadata: Dict[tuple[str, str], Any] = {}

        # Entry management timing per pair
        self._last_entry_time: Dict[tuple[str, str], float] = {
            pair: 0.0 for pair in self.pairs
        }

        # Handle discovered pair source with no initial pairs
        if config.pair_source.type == "discovered" and not self.pairs:
            logger.info(
                "PairsStrategy initialized in discovery mode. "
                "Pairs will be set via update_pairs() when discovered."
            )
            all_symbols = set()
        else:
            # Get all unique symbols from all pairs
            all_symbols = set()
            for pair in self.pairs:
                all_symbols.add(pair[0])
                all_symbols.add(pair[1])

        # Price trackers for each unique symbol
        self.price_trackers: Dict[str, PriceTracker] = {
            symbol: PriceTracker(config.price_tracker) for symbol in all_symbols
        }

        # Per-symbol last tick tracking for status queries
        self._last_tick_per_symbol: Dict[str, datetime] = {}

        # Logging timers per pair
        self.log_interval = config.log_interval
        self.last_log_time: Dict[tuple[str, str], Dict[str, float]] = {
            pair: {
                "market": 0,
                "insufficient_data": 0,
                "exit_eval": 0,
                "entry_eval": 0,
            }
            for pair in self.pairs
        }

        pairs_str = ", ".join([f"{p[0]}/{p[1]}" for p in self.pairs]) if self.pairs else "none (discovery mode)"
        logger.info(
            f"PairsStrategy initialized with {len(self.pairs)} pair(s): {pairs_str}, "
            f"lookback={self.config.price_tracker.lookback_period}, z_entry={self.zscore_entry}, "
            f"z_exit={self.zscore_exit}, min_corr={self.min_correlation}, "
            f"tick_accum={config.price_tracker.tick_accumulation_sec}s"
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

    # ------------------------------------------------------------------
    # Pair lifecycle helpers
    # ------------------------------------------------------------------

    def _extract_new_pairs(
        self, discovered_pairs: list
    ) -> list[tuple[str, str]]:
        """Validate discovered pairs and extract new pair tuples with metadata."""
        from src.pair_discovery.models import DiscoveredPair

        new_pairs: list[tuple[str, str]] = []
        for dp in discovered_pairs:
            if not isinstance(dp, DiscoveredPair):
                logger.warning(f"Skipping non-DiscoveredPair item: {type(dp)}")
                continue
            pair = dp.pair
            new_pairs.append(pair)
            self.pair_expiry[pair] = dp.expires_at
            self.discovered_pair_metadata[pair] = dp
        return new_pairs

    def _compute_pair_diffs(
        self, old_pairs: list[tuple[str, str]], new_pairs: list[tuple[str, str]]
    ) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
        """Compute added and expired pair sets."""
        old_set = set(old_pairs)
        new_set = set(new_pairs)
        return new_set - old_set, old_set - new_set

    async def _retain_pairs_with_open_positions(
        self, expired_pairs: set[tuple[str, str]]
    ) -> set[tuple[str, str]]:
        """Find expired pairs that must be retained due to open positions."""
        retained: set[tuple[str, str]] = set()
        if not expired_pairs:
            return retained
        try:
            active_positions = await self.position_manager.get_active_positions(
                strategy_type=self.strategy_name
            )
            for pair in expired_pairs:
                for position in active_positions:
                    if self._position_matches_pair(position, pair):
                        retained.add(pair)
                        logger.info(
                            f"Retaining pair {pair[0]}/{pair[1]} in "
                            f"{self.strategy_name} due to open position {position.id}"
                        )
                        break
        except Exception as e:
            logger.warning(
                f"Failed to check active positions when updating pairs: {e}"
            )
        return retained

    def _register_symbol(self, symbol: str) -> None:
        """Create PriceTracker and consumer callback for a new symbol."""
        if symbol in self.price_trackers:
            return
        self.price_trackers[symbol] = PriceTracker(self.config.price_tracker)
        if self.consumer:
            stream_key = f"{self.config.stream_prefix}:{symbol}"
            self.consumer.register_callback(stream_key, self._on_tick_raw)
            if hasattr(self.consumer, "ensure_stream_registered"):
                self.consumer.ensure_stream_registered(stream_key)
        logger.info(f"Added new price tracker and consumer for {symbol}")

    def _init_pair_timing(self, pair: tuple[str, str]) -> None:
        """Initialize backoff/log timers for a newly added pair."""
        self._last_entry_time[pair] = 0.0
        self.last_log_time[pair] = {
            "market": 0,
            "insufficient_data": 0,
            "exit_eval": 0,
            "entry_eval": 0,
        }

    def _cleanup_expired_pair_state(self, pair: tuple[str, str]) -> None:
        """Remove timing and metadata for an expired pair."""
        self._last_entry_time.pop(pair, None)
        self.last_log_time.pop(pair, None)
        self.pair_expiry.pop(pair, None)
        self.discovered_pair_metadata.pop(pair, None)

    def _cleanup_orphaned_symbols(self) -> None:
        """Remove price trackers and callbacks for symbols no longer in any pair."""
        active_symbols = {s for pair in self.pairs for s in pair}
        orphaned = [s for s in self.price_trackers if s not in active_symbols]
        for symbol in orphaned:
            self.price_trackers.pop(symbol, None)
            if self.consumer:
                stream_key = f"{self.config.stream_prefix}:{symbol}"
                self.consumer.unregister_callback(stream_key, self._on_tick_raw)
            logger.info(f"Removed orphaned price tracker and consumer for {symbol}")

    # ------------------------------------------------------------------
    # SymbolRegistry listener interface
    # ------------------------------------------------------------------

    async def on_symbols_added(self, event) -> None:
        """Handle symbols entering the canonical set (SymbolRegistry event).

        Registers price trackers and consumer callbacks for new symbols.

        Args:
            event: SymbolsAdded dataclass with a ``symbols`` set.
        """
        for symbol in event.get("symbols", []):
            self._register_symbol(symbol)

    async def on_symbols_removed(self, event) -> None:
        """Handle symbols leaving the canonical set (SymbolRegistry event).

        Removes price trackers and unregisters consumer callbacks.

        Args:
            event: SymbolsRemoved dataclass with a ``symbols`` set.
        """
        for symbol in event.get("symbols", []):
            if symbol in self.price_trackers:
                self.price_trackers.pop(symbol, None)
            if self.consumer:
                stream_key = f"{self.config.stream_prefix}:{symbol}"
                self.consumer.unregister_callback(stream_key, self._on_tick_raw)
            logger.info(f"Removed price tracker and consumer for {symbol}")

    async def on_pairs_updated(self, event: dict) -> None:
        """Handle pair update events from PairDiscoveryJob.

        Args:
            event: Dict with ``strategy_name`` and ``pairs`` keys.
        """
        from src.pair_discovery.models import DiscoveredPair

        strategy_name = event.get("strategy_name")
        if strategy_name and strategy_name != self.strategy_name:
            return

        raw_pairs = event.get("pairs", [])
        discovered_pairs = [DiscoveredPair(**dp) for dp in raw_pairs]
        await self.update_pairs(discovered_pairs)

    # ------------------------------------------------------------------
    # Public pair update API
    # ------------------------------------------------------------------

    async def update_pairs(self, discovered_pairs: list) -> None:
        """Update active pairs from a list of DiscoveredPair objects.

        Adds new pairs, updates expiry for existing ones, and removes
        pairs that are no longer in the discovered set.

        Symbol registration (PriceTrackers, tick callbacks) is handled
        separately by ``on_symbols_added`` / ``on_symbols_removed``.
        This method only manages the pair list and pair-level state.

        Pairs with open positions are retained even if not re-discovered,
        so that exit logic continues to run. Their expiry remains expired,
        blocking new entries but allowing exits.

        Args:
            discovered_pairs: List of DiscoveredPair objects from PairDiscoveryEngine
        """
        new_pairs = self._extract_new_pairs(discovered_pairs)
        added_pairs, expired_pairs = self._compute_pair_diffs(self.pairs, new_pairs)
        pairs_to_retain = await self._retain_pairs_with_open_positions(expired_pairs)
        expired_pairs = expired_pairs - pairs_to_retain

        self.pairs = new_pairs + list(pairs_to_retain)

        for pair in added_pairs:
            self._init_pair_timing(pair)
        for pair in expired_pairs:
            self._cleanup_expired_pair_state(pair)

        added_str = ", ".join([f"{p[0]}/{p[1]}" for p in added_pairs]) if added_pairs else "none"
        expired_str = ", ".join([f"{p[0]}/{p[1]}" for p in expired_pairs]) if expired_pairs else "none"
        retained_str = ", ".join([f"{p[0]}/{p[1]}" for p in pairs_to_retain]) if pairs_to_retain else "none"
        logger.info(
            f"Updated pairs: {len(self.pairs)} active. "
            f"New: [{added_str}], Expired: [{expired_str}], Retained (open pos): [{retained_str}]"
        )

    async def _on_tick_raw(self, data: dict) -> None:
        """Parse raw stream data into TickData and delegate to on_tick."""
        tick = TickData(**json.loads(data["data"]))
        await self.on_tick(tick)

    async def on_tick(self, tick: TickData) -> None:
        """Handle incoming tick data and react immediately."""
        try:
            # Track last tick time per symbol
            self._last_tick_per_symbol[tick.symbol] = datetime.now(timezone.utc)

            # Add tick to tracker
            tracker = self.price_trackers[tick.symbol]
            tracker.add_tick(tick)

            # React to every tick if we have sufficient historical data
            # Process all pairs that contain this symbol
            for pair in self.pairs:
                if tick.symbol in pair:
                    if self._has_sufficient_data(pair):
                        await self.process_pair(pair)
                    else:
                        self._log_throttled(
                            pair,
                            "insufficient_data",
                            f"Insufficient data for {pair[0]}/{pair[1]}: "
                            f"{len(self.price_trackers[pair[0]].candles)}/{self.config.price_tracker.lookback_period} "
                            f"for {pair[0]}, {len(self.price_trackers[pair[1]].candles)}/{self.config.price_tracker.lookback_period} "
                            f"for {pair[1]}",
                        )
        except (ValueError, KeyError) as e:
            logger.error(f"Error processing tick for {tick.symbol}: {e}")

    async def process(self) -> None:
        """Main strategy processing: analyze spread and manage positions for all pairs."""
        for pair in self.pairs:
            if self._has_sufficient_data(pair):
                await self.process_pair(pair)

    async def process_pair(self, pair: tuple[str, str]) -> None:
        """Process a single trading pair: analyze spread and manage positions."""
        try:
            # Step 1: Get OHLC-average prices for spread analysis
            prices1, prices2 = self._get_avg_prices(pair)
            current_price1 = self.price_trackers[pair[0]].current_candle.close
            current_price2 = self.price_trackers[pair[1]].current_candle.close

            # Step 2: Analyze spread
            analysis = self._analyze_spread(prices1, prices2, pair)
            if analysis is None:
                return

            # Step 3: Get active positions for this specific pair
            all_active_positions = await self.position_manager.get_active_positions(
                strategy_type=self.strategy_name
            )
            # Filter positions for this specific pair
            pair_positions = [
                pos
                for pos in all_active_positions
                if self._position_matches_pair(pos, pair)
            ]

            # Step 4: Manage exits (close existing positions if needed)
            closed_count = await self._manage_exits(
                current_price1, current_price2, pair_positions, pair
            )

            # Step 5: Manage entries (open new positions if criteria met)
            n_active = len(pair_positions) - closed_count
            now = time.time()
            if now - self._last_entry_time[pair] >= self.config.backoff_entry_sec:
                await self._manage_entries(
                    analysis, current_price1, current_price2, n_active, pair
                )

        except Exception as e:
            logger.error(
                f"Error in process_pair({pair[0]}/{pair[1]}): {e}", exc_info=True
            )
            raise

    def _position_matches_pair(self, position: Position, pair: tuple[str, str]) -> bool:
        """Check if a position belongs to a specific pair."""
        position_symbols = {leg.symbol for leg in position.legs}
        return position_symbols == set(pair)

    def load_historical_data(self, ticks_histories: Dict[str, Candlestick]) -> None:
        """Load historical tick data into the price tracker.

        Args:
            ticks_histories: Mapping of symbol to list of Candlestick data
        """

        for symbol, tracker in self.price_trackers.items():
            if symbol not in ticks_histories:
                logger.warning(
                    f"No historical data for {symbol} to load into PairsStrategy"
                )
                continue

            historical_data = ticks_histories[symbol]
            for candle in historical_data:
                tracker.add_candlestick(candle)

            logger.info(
                f"Loaded {len(historical_data)} historical data points for {symbol}"
            )

    # ========================================================================
    # Price Data Access
    # ========================================================================

    def _has_sufficient_data(self, pair: tuple[str, str]) -> bool:
        """Check if both symbols in the pair have enough data for analysis.

        Requires historical data AND current period data.
        """
        return all(
            self.price_trackers[symbol].has_sufficient_data
            and self.price_trackers[symbol].current_candle is not None
            for symbol in pair
        )

    def _get_avg_prices(self, pair: tuple[str, str]) -> tuple[np.ndarray, np.ndarray]:
        """Get OHLC-average prices from completed candles for spread analysis.

        Uses (open + high + low + close) / 4 as the representative price
        for each candle to reduce noise vs. using close prices alone.
        """
        symbol1, symbol2 = pair

        prices1 = self.price_trackers[symbol1].avg_prices
        prices2 = self.price_trackers[symbol2].avg_prices

        # Validate: all prices must be positive
        if np.any(prices1 <= 0) or np.any(prices2 <= 0):
            raise ValueError("Invalid prices: all must be > 0")

        return prices1, prices2

    # Spread Analysis
    # ========================================================================

    def _analyze_spread(
        self, prices1: np.ndarray, prices2: np.ndarray, pair: tuple[str, str]
    ) -> Optional[SpreadAnalysis]:
        """Analyze spread between two price series.

        Process:
        1. Calculate optimal hedge ratio via linear regression
        2. Compute spread = prices1 - ratio × prices2
        3. Calculate spread statistics (mean, std, z-score)
        4. Calculate correlation between price series

        Args:
            prices1: Price history for first symbol
            prices2: Price history for second symbol
            pair: The trading pair being analyzed

        Returns:
            SpreadAnalysis with all metrics
        """
        # Step 1: Find optimal linear relationship
        ratio = self._calculate_hedge_ratio(prices1, prices2)

        # Step 2: Compute spread
        spread = prices1 - ratio * prices2

        # Step 3: Spread statistics
        mean_spread = float(np.mean(spread))
        std_spread = float(np.std(spread, ddof=1))
        if std_spread <= 0:
            return None
        current_spread = float(spread[-1])
        z_score = (current_spread - mean_spread) / std_spread

        # Step 4: Correlation
        correlation = float(np.corrcoef(prices1, prices2)[0, 1])
        if np.isnan(correlation):
            correlation = 0.0

        # Log periodically
        self._log_throttled(
            pair,
            "market",
            f"Market: {pair[0]}/{pair[1]}, z_score={z_score:.4f}, "
            f"corr={correlation:.4f}, std_spread={std_spread:.4f}",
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
        pair: tuple[str, str],
    ) -> None:
        """Evaluate and potentially open new positions."""
        entry_signal = self._should_open_position(
            analysis, n_active_positions, price1, price2, pair
        )

        if entry_signal is not None:
            confidence = self._calculate_confidence(analysis)
            await self.open_position(
                entry_signal,
                analysis.ratio,
                price1,
                price2,
                confidence,
                pair,
                metadata={
                    "reason": f"ENTRY_SIGNAL {entry_signal}",
                    "ratio": analysis.ratio,
                    "mean_spread": analysis.mean_spread,
                    "std_spread": analysis.std_spread,
                    "z_score": analysis.z_score,
                    "entry_z_score": analysis.z_score,
                },
            )
            self._last_entry_time[pair] = time.time()

    def _should_open_position(
        self,
        analysis: SpreadAnalysis,
        n_active_positions: int,
        price1: float,
        price2: float,
        pair: tuple[str, str],
    ) -> Optional[str]:
        """Determine if position should be opened.

        Entry criteria (all must be met):
        1. |z_score| > zscore_entry
        2. Pair has not expired
        3. correlation > min_correlation
        4. n_active_positions < max_positions_per_pair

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

        # Criterion 2: Check if pair has expired
        if pair in self.pair_expiry:
            if datetime.now(timezone.utc) > self.pair_expiry[pair]:
                self._log_throttled(
                    pair,
                    "entry_eval",
                    f"Pair {pair[0]}/{pair[1]} expired, skipping entry",
                )
                return None

        # Criterion 3: Check correlation
        if analysis.correlation < self.min_correlation:
            return None

        # Criterion 4: Check per-pair position capacity
        if n_active_positions >= self.max_positions_per_pair:
            return None

        # Criterion 5: Check expected spread profit is meaningful relative to position value
        if self.zscore_exit is not None:
            z_change = abs(analysis.z_score) - self.zscore_exit
        else:
            z_change = abs(analysis.z_score)
        expected_spread_profit = z_change * analysis.std_spread
        position_value = price1 + analysis.ratio * price2
        expected_profit_pct = expected_spread_profit / position_value if position_value > 0 else 0.0

        if expected_profit_pct < self.min_spread_pct:
            self._log_throttled(
                pair,
                "entry_eval",
                f"Entry eval for {pair[0]}/{pair[1]}: z={analysis.z_score:.4f}, "
                f"exp_profit={expected_profit_pct*100:.4f}% < min={self.min_spread_pct*100:.4f}%, "
                f"spread too small — skipping",
            )
            return None

        # Log entry evaluation
        self._log_throttled(
            pair,
            "entry_eval",
            f"Entry eval for {pair[0]}/{pair[1]}: z={analysis.z_score:.4f}, "
            f"corr={analysis.correlation:.4f}, exp_profit={expected_profit_pct*100:.4f}%, "
            f"signal={signal}",
        )

        return signal

    def _calculate_confidence(self, analysis: SpreadAnalysis) -> float:
        """Calculate trade confidence score (0 to 1).

        Components:
        - Correlation strength relative to minimum
        - Z-score magnitude relative to entry threshold
        """
        corr_confidence = max(0.0, min(1.0, abs(analysis.correlation) / abs(self.min_correlation)))
        z_confidence = max(0.0, min(1.0, abs(analysis.z_score) / abs(self.zscore_entry)))
        return (corr_confidence + z_confidence) / 2

    # ========================================================================
    # Exit Logic
    # ========================================================================

    async def _manage_exits(
        self,
        price1: float,
        price2: float,
        active_positions: List[Position],
        pair: tuple[str, str],
    ) -> int:
        """Evaluate and potentially close existing positions.

        Returns:
            Number of positions that were closed.
        """
        closed_count = 0
        for position in active_positions:
            exit_reason = self._should_exit_position(price1, price2, position, pair)
            if exit_reason is not None:
                await self.close_position(
                    position, price1, price2, pair, reason=exit_reason
                )
                closed_count += 1
                await asyncio.sleep(1)  # Rate limiting
        return closed_count

    def _should_exit_position(
        self,
        price1: float,
        price2: float,
        position: Position,
        pair: tuple[str, str],
    ) -> Optional[str]:
        """Determine if position should be exited.

        If symmetric_exit is True, exit only when z-score crosses to the opposite extreme.
        Otherwise, exit on mean reversion (|z_score| < zscore_exit).
        Note: timeouts are enforced by the RiskManager and not returned by the strategy.

        Returns:
            "FULL_REVERSION" if z-score crossed to opposite extreme
            "MEAN_REVERSION" if spread reverted
            None if should hold (timeouts moved to RiskManager)
        """
        # Validate required metadata keys exist
        required_keys = {"ratio", "mean_spread", "std_spread", "entry_z_score"}
        missing = required_keys - set(position.metadata.keys())
        if missing:
            logger.warning(
                f"Position {position.id} missing metadata keys {missing}; "
                f"cannot evaluate exit. Skipping."
            )
            return None

        pos_ratio = position.metadata["ratio"]
        pos_mean = position.metadata["mean_spread"]
        pos_std = position.metadata["std_spread"]
        entry_z_score = position.metadata["entry_z_score"]

        current_spread = price1 - pos_ratio * price2
        z_score = (current_spread - pos_mean) / (pos_std + 1e-10)
        holding_period = (
            datetime.now(timezone.utc) - position.entry_time
        ).total_seconds()

        self._log_throttled(
            pair,
            "exit_eval",
            f"Exit eval for {pair[0]}/{pair[1]} {position.id}: z={z_score:.4f}, holding={holding_period:.0f}s",
        )

        # Symmetric exit logic
        if self.symmetric_exit:
            # If entered on positive z, exit when z < -abs(entry_z_score)
            # If entered on negative z, exit when z > +abs(entry_z_score)
            if entry_z_score > 0 and z_score < -abs(entry_z_score):
                return "FULL_REVERSION"
            if entry_z_score < 0 and z_score > abs(entry_z_score):
                return "FULL_REVERSION"
            return None

        # Default: mean reversion exit
        if abs(z_score) < self.zscore_exit:
            return "MEAN_REVERSION"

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
        pair: tuple[str, str],
        metadata: Optional[Dict] = None,
    ) -> None:
        """Open new pairs trading position.

        LONG_PAIR: Buy symbol1, Sell symbol2 (expect spread to increase)
        SHORT_PAIR: Sell symbol1, Buy symbol2 (expect spread to decrease)
        """
        leg1_side = "BUY" if signal_type == "LONG_PAIR" else "SELL"
        leg2_side = "SELL" if signal_type == "LONG_PAIR" else "BUY"

        leg1 = TradeLeg(symbol=pair[0], side=leg1_side, price=price1)
        leg2 = TradeLeg(symbol=pair[1], side=leg2_side, ratio=ratio, price=price2)

        signal = Signal(
            id=str(uuid4()),
            strategy=self.strategy_name,
            signal_type="OPEN",
            legs=[leg1, leg2],
            confidence=confidence,
            metadata=metadata,
        )

        await self._publish_signal(signal)
        trading_signal_count.labels(
            symbol=f"{pair[0]}/{pair[1]}", signal_type=signal_type
        ).inc()
        # await asyncio.sleep(30)

    async def close_position(
        self,
        position: Position,
        price1: float,
        price2: float,
        pair: tuple[str, str],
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
                price=price1 if leg.symbol == pair[0] else price2,
            )
            legs.append(closing_leg)

        signal = Signal(
            id=position.id,
            strategy=self.strategy_name,
            signal_type="CLOSE",
            legs=legs,
            confidence=1.0,
            metadata={"reason": reason},
        )

        await self._publish_signal(signal)
        trading_signal_count.labels(
            symbol=f"{pair[0]}/{pair[1]}", signal_type="CLOSE"
        ).inc()

    async def _publish_signal(self, signal: Signal) -> None:
        """Publish signal to Redis stream."""
        stream_name = f"signals:{self.strategy_name.lower()}"
        entry_id = await self.publisher.publish(stream_name, {"data": signal.model_dump_json()})

        if entry_id:
            logger.debug(f"Published signal {signal.id} to {stream_name}")
        else:
            logger.error(f"Failed to publish signal {signal.id} to {stream_name}")

    # ========================================================================
    # Utilities
    # ========================================================================

    def get_metrics(self) -> dict:
        """Return strategy metrics."""
        now = datetime.now(timezone.utc)

        # Build per-symbol last tick times (ISO format, or None if no tick yet)
        last_tick_per_symbol = {
            sym: self._last_tick_per_symbol[sym].isoformat()
            if sym in self._last_tick_per_symbol
            else None
            for sym in self.price_trackers
        }

        return {
            "strategy": self.strategy_name,
            "is_listening": self.is_listening,
            "total_pairs": len(self.pairs),
            "pairs": self.pairs,
            "active_pairs": [
                p
                for p in self.pairs
                if p not in self.pair_expiry or now <= self.pair_expiry[p]
            ],
            "expired_pairs": [
                p
                for p in self.pairs
                if p in self.pair_expiry and now > self.pair_expiry[p]
            ],
            "pair_expiry": {
                f"{p[0]}/{p[1]}": self.pair_expiry[p].isoformat()
                for p in self.pair_expiry
            },
            "buffer_sizes": {
                symbol: tracker.get_buffer_size()
                for symbol, tracker in self.price_trackers.items()
            },
            "ema_initialized": {
                symbol: len(tracker.candles) > 0
                for symbol, tracker in self.price_trackers.items()
            },
            "last_tick_per_symbol": last_tick_per_symbol,
        }

    def _log_throttled(self, pair: tuple[str, str], key: str, message: str) -> None:
        """Log message only if log_interval has elapsed since last log for this pair."""
        current_time = time.time()
        if current_time - self.last_log_time[pair].get(key, 0) >= self.log_interval:
            logger.info(message)
            self.last_log_time[pair][key] = current_time
