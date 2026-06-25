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
from enum import Enum
from typing import Any, Dict, List, Literal, Optional, Set
from uuid import uuid4

import numpy as np
from pydantic import BaseModel

from src.domain import Position, Signal, TickData, TradeLeg
from src.monitoring.metrics import trading_signal_count
from src.position_manager import BasePositionManager
from src.strategies.base_strategy import BaseStrategy
from src.strategies.pair_manager import PairManager, PairState
from src.strategies.price_tracker import PriceTracker, PriceTrackerConfig
from src.streams.consumer import BaseConsumer
from src.streams.listeners import (
    PairDiscoveryListener,
    PairInvalidateListener,
    PositionCloseListener,
    StreamKey,
    SymbolUntradeableListener,
    parse_tick_data,
)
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

    def __post_init__(self) -> None:
        """Validate spread analysis values."""
        if self.std_spread <= 0:
            raise ValueError(f"std_spread must be > 0, got {self.std_spread}")
        if not -1.0 <= self.correlation <= 1.0:
            raise ValueError(f"correlation must be in [-1, 1], got {self.correlation}")


class PairSourceConfig(BaseModel):
    """Configuration for how pairs are sourced."""

    type: Literal["static", "discovered"] = "static"
    universe: list[str] | str = "top20"
    auto_select: bool = False
    lookback_days: int = 30
    universe_top_k: int = (
        20  # Number of top-volume symbols when universe is "top"-prefixed
    )


class PairsStrategyConfig(BaseModel):
    """Configuration for PairsStrategy."""

    # Pair source configuration
    pair_source: PairSourceConfig = PairSourceConfig()

    # Statistical parameters
    zscore_entry: float = 2.0  # Enter when |z-score| > this
    zscore_exit: float = 0.5  # Exit when |z-score| < this
    min_correlation: float = 0.7  # Minimum required correlation

    # Position management
    max_positions_per_pair: int = 1  # Maximum concurrent positions per pair
    min_spread_pct: float = (
        0.003  # Min spread profit % of position value (0.3%); must exceed 4× commission_rate (0.2%) + safety margin
    )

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


class PauseLevel(str, Enum):
    """How aggressively the strategy is allowed to act on ticks.

    Orthogonal to ``is_listening``: the consumer keeps running in all
    values. ``is_listening=False`` is the existing "completely shut"
    path handled by ``stop_listening()``.

    See ADR-014 for the binding decisions.
    """

    NONE = "none"  # default; full operation (entries + exits + accumulation)
    ENTRIES = "entries"  # block new positions; exits + accumulation
    ENTRIES_AND_EXITS = "entries_and_exits"  # passive; accumulation only


_PAUSE_LABELS: Dict[PauseLevel, str] = {
    PauseLevel.NONE: "Full",
    PauseLevel.ENTRIES: "Entries paused",
    PauseLevel.ENTRIES_AND_EXITS: "Entries+exits paused",
}


# ============================================================================
# Main Strategy Class
# ============================================================================


class PairsStrategy(
    BaseStrategy,
    PositionCloseListener,
    PairDiscoveryListener,
    PairInvalidateListener,
    SymbolUntradeableListener,
):
    """Statistical arbitrage strategy for correlated asset pairs."""

    strategy_name = "pairs_strategy"

    def __init__(
        self,
        config: PairsStrategyConfig,
        position_manager: BasePositionManager,
        publisher: Optional[BasePublisher] = None,
        consumer: Optional[BaseConsumer] = None,
        db_pool: Optional[Any] = None,
    ):
        super().__init__()

        # Core configuration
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
        self._db_pool = db_pool
        self.is_listening = False

        # Pair lifecycle is delegated to PairManager.
        self.pair_manager = PairManager(
            strategy_name=self.strategy_name,
            position_manager=position_manager,
            db_pool=db_pool,
            log_interval=config.log_interval,
        )

        if config.pair_source.type == "discovered":
            logger.info(
                "PairsStrategy initialized in discovery mode. "
                "Pairs will be set via on_discovered_pairs() when discovered."
            )
        elif config.pair_source.type == "static":
            logger.warning(
                "PairsStrategy initialized with pair_source.type='static' but "
                "hardcoded pairs are no longer supported. Use 'discovered' mode."
            )

        # Price trackers start empty; populated by _sync_symbol_callbacks()
        self.price_trackers: Dict[str, PriceTracker] = {}

        # Pause level (ADR-014 D1): orthogonal to is_listening; gates the
        # decision paths in process_pair. The consumer keeps running in
        # all non-NONE values so the price trackers keep accumulating.
        self.pause_level: PauseLevel = PauseLevel.NONE
        # Derived booleans for the hot-path gating in process_pair.
        self._entries_paused: bool = False
        self._exits_paused: bool = False

        # Per-symbol last tick tracking for status queries
        self._last_tick_per_symbol: Dict[str, datetime] = {}

        # Periodic expired-pair cleanup (avoids DB query on every tick)
        self._cleanup_interval_sec: float = 60.0
        self._last_cleanup_time: float = 0.0

        logger.info(
            f"PairsStrategy initialized (discovery mode), "
            f"lookback={self.config.price_tracker.lookback_period}, z_entry={self.zscore_entry}, "
            f"z_exit={self.zscore_exit}, min_corr={self.min_correlation}, "
            f"tick_accum={config.price_tracker.tick_accumulation_sec}s"
        )

    # ------------------------------------------------------------------
    # Backward-compatible properties delegated to the pair manager
    # ------------------------------------------------------------------

    @property
    def pairs(self) -> list[tuple[str, str]]:
        """Return the current list of tracked pairs (order-preserving)."""
        return self.pair_manager.pairs

    @property
    def symbols(self) -> Set[str]:
        """Return all symbols present in tracked pairs."""
        return self.pair_manager.symbols

    @property
    def db_pool(self) -> Optional[Any]:
        """Return the DB pool and keep the pair manager in sync."""
        return self._db_pool

    @db_pool.setter
    def db_pool(self, value: Optional[Any]) -> None:
        """Update both the strategy and the pair manager DB pool references."""
        self._db_pool = value
        self.pair_manager.db_pool = value

    @property
    def _pairs(self) -> Dict[tuple[str, str], PairState]:
        """Backward-compatible access to the internal pair map.

        Prefer using :meth:`pair_manager` methods over reaching into this
        dict; exposed primarily for tests and legacy callers.
        """
        return self.pair_manager._pairs

    @_pairs.setter
    def _pairs(self, value: Dict[tuple[str, str], PairState]) -> None:
        """Allow tests to inject pair state directly."""
        self.pair_manager._pairs = value

    # ========================================================================
    # Public API
    # ========================================================================

    def start_listening(self) -> None:
        """Start listening for tick data from consumer.

        Loads pairs from persistent storage before starting.

        Per ADR-014 D1: ``start_listening`` resets the pause level to
        ``PauseLevel.NONE`` ("start" means "full operation"; the
        operator picks a level after start if they want a partial
        pause). The reset happens *before* the consumer-presence
        check so the invariant holds even in tests / contexts where
        the consumer is not yet wired up.
        """
        # ADR-014 D1: "start" means "full operation" (NONE). The
        # operator picks a partial-pause level via set_pause_level()
        # after start if they want one. Done before the consumer
        # check so the reset is unconditional.
        self.pause_level = PauseLevel.NONE
        self._entries_paused = False
        self._exits_paused = False

        if not self.consumer:
            logger.error("Consumer not configured; cannot start listening.")
            return

        # Bootstrap pairs from DB + active positions before starting.
        # Only run when the in-memory set is empty so that pairs added
        # via events before start_listening() are not cleared.
        async def _bootstrap_and_sync() -> None:
            await self.pair_manager.bootstrap()
            await self._sync_symbol_callbacks()

        try:
            loop = asyncio.get_running_loop()
            loop.create_task(_bootstrap_and_sync())
        except RuntimeError:
            # No running loop; skip async load
            logger.warning("No event loop running; skipping pair load")

        logger.info("PairsStrategy starting to listen for tick data")
        self.is_listening = True
        self.consumer.start()

    def stop_listening(self) -> None:
        """Stop listening for tick data.

        Per ADR-014 D1: ``stop_listening`` does NOT touch
        ``self.pause_level`` (it is not observable when the consumer is
        off; resetting it on every stop would hide the operator's
        last explicit choice from the next ``start``).
        """
        self.is_listening = False
        if self.consumer:
            self.consumer.stop()
            logger.info("PairsStrategy stopped listening for tick data")

    # ------------------------------------------------------------------
    # Pause-level API (ADR-014 D1)
    # ------------------------------------------------------------------

    def set_pause_level(self, level: PauseLevel) -> None:
        """Set the pause level (ADR-014 D1).

        Updates the derived ``_entries_paused`` / ``_exits_paused``
        booleans used by the hot-path gating in :meth:`process_pair`.
        The consumer is unaffected: it keeps running in all
        ``PauseLevel`` values, so the price trackers keep
        accumulating. See ADR-014 D2 for the "consumer stays running"
        rationale.
        """
        if not isinstance(level, PauseLevel):
            raise TypeError(
                f"pause_level must be a PauseLevel enum member, got {type(level).__name__}"
            )
        previous = self.pause_level
        self.pause_level = level
        self._entries_paused = level in (
            PauseLevel.ENTRIES,
            PauseLevel.ENTRIES_AND_EXITS,
        )
        self._exits_paused = level == PauseLevel.ENTRIES_AND_EXITS
        if previous != level:
            logger.info(
                f"PairsStrategy pause_level: {_PAUSE_LABELS[previous]} → "
                f"{_PAUSE_LABELS[level]}"
            )

    def pause_entries(self) -> None:
        """Convenience wrapper: ``set_pause_level(PauseLevel.ENTRIES)``."""
        self.set_pause_level(PauseLevel.ENTRIES)

    def pause_entries_and_exits(self) -> None:
        """Convenience wrapper: ``set_pause_level(PauseLevel.ENTRIES_AND_EXITS)``."""
        self.set_pause_level(PauseLevel.ENTRIES_AND_EXITS)

    def resume(self) -> None:
        """Convenience wrapper: ``set_pause_level(PauseLevel.NONE)`` (back to full)."""
        self.set_pause_level(PauseLevel.NONE)

    # ------------------------------------------------------------------
    # Pair lifecycle helpers (delegated to PairManager)
    # ------------------------------------------------------------------

    def _is_pair_active(self, pair: tuple[str, str]) -> bool:
        """Return True if the pair is tracked and its expiry is in the future."""
        return self.pair_manager.is_active(pair)

    def _add_pair(
        self,
        pair: tuple[str, str],
        discovered: Any = None,
        expires_at: datetime | None = None,
    ) -> None:
        """Add (or re-activate) a pair, initializing all per-pair state."""
        self.pair_manager.add_pair(pair, discovered=discovered, expires_at=expires_at)

    async def cleanup_pairs(self) -> list[tuple[str, str]]:
        """Remove expired pairs that have no active positions.

        Returns the list of pairs that were physically dropped.
        """
        dropped = await self.pair_manager.cleanup()
        await self._sync_symbol_callbacks()
        return dropped

    # ------------------------------------------------------------------
    # Symbol callbacks
    # ------------------------------------------------------------------

    def _register_symbol(self, symbol: str) -> None:
        """Create PriceTracker and register tick callback for a new symbol."""
        if symbol in self.price_trackers:
            return
        self.price_trackers[symbol] = PriceTracker(self.config.price_tracker)
        if self.consumer:
            self.consumer.register_callback(
                StreamKey.market_data(symbol),
                self.on_tick,
                parser=parse_tick_data,
            )
        logger.info(f"Added new price tracker and tick callback for {symbol}")

    def _unregister_symbol(self, symbol: str) -> None:
        """Remove PriceTracker and unregister tick callback for a symbol."""
        if symbol in self.price_trackers:
            self.price_trackers.pop(symbol, None)
        if self.consumer:
            self.consumer.unregister_callback(
                StreamKey.market_data(symbol), self.on_tick
            )
        logger.info(f"Removed price tracker and tick callback for {symbol}")

    async def _sync_symbol_callbacks(self) -> None:
        """Sync price trackers and tick callbacks with current symbols."""
        target_symbols = self.symbols
        current_symbols = set(self.price_trackers.keys())

        for symbol in target_symbols - current_symbols:
            self._register_symbol(symbol)

        for symbol in current_symbols - target_symbols:
            self._unregister_symbol(symbol)

    # ------------------------------------------------------------------
    # Untradeable handler
    # ------------------------------------------------------------------

    async def on_symbols_untradeable(self, symbols: Set[str]) -> None:
        """Handle symbols that failed to open a position.

        Expires affected pairs so new entries are blocked; existing
        positions continue to close.  Pairs with no active positions
        are physically dropped and ``pairs:deleted`` is published.
        """
        dropped = await self.pair_manager.invalidate_pairs_for_symbols(symbols)
        await self._sync_symbol_callbacks()

        if dropped and self.publisher is not None:
            deleted_symbols: set[str] = set()
            for pair in dropped:
                deleted_symbols.update(pair)
            await self.publisher.publish(
                StreamKey.PAIRS_DELETED,
                {
                    "data": json.dumps(
                        {
                            "strategy_name": self.strategy_name,
                            "deleted_pairs": [list(p) for p in dropped],
                            "symbols": sorted(deleted_symbols),
                        }
                    )
                },
            )

    async def on_discovered_pairs(self, event: dict) -> None:
        """Handle pair update events from PairDiscoveryJob.

        The strategy is the owner of the ``discovered_pairs`` table:
        it persists the incoming discovery results and then updates
        its in-memory state directly.

        Args:
            event: Dict with ``strategy_name`` and ``pairs`` keys.
        """
        from src.pair_discovery.models import DiscoveredPair

        strategy_name = event.get("strategy_name")
        if strategy_name and strategy_name != self.strategy_name:
            return

        raw_pairs = event.get("pairs", [])
        discovered_pairs = [DiscoveredPair.from_dict(dp) for dp in raw_pairs]
        if not discovered_pairs:
            return

        await self.pair_manager.register_discovered_pairs(discovered_pairs)
        await self.pair_manager.cleanup()
        await self._sync_symbol_callbacks()

    async def on_pairs_invalidated(self, event: dict) -> None:
        """Handle operator-driven pair invalidations (T-037; ADR-013 D3).

        The Telegram bot only publishes ``pairs:invalidate``; the strategy
        is the owner of the ``discovered_pairs`` table, so it performs the
        soft-delete (sets ``expires_at = now()``) and then cleans up any
        pairs that no longer have open positions.
        """
        strategy_name = event.get("strategy_name")
        if strategy_name and strategy_name != self.strategy_name:
            return

        invalidated_pairs = event.get("invalidated_pairs", []) or []
        if not invalidated_pairs:
            return

        await self.pair_manager.invalidate_pairs(invalidated_pairs)
        await self._sync_symbol_callbacks()

    async def on_position_closed(self, position: Position) -> None:
        """Callback for ``positions:closed:<strategy_name>`` events.

        Cleans up any pairs that became safe to drop after the position closed.
        Cleanup is safe to run regardless of which position closed because it
        always re-checks active positions before dropping.
        """
        await self.pair_manager.cleanup()
        await self._sync_symbol_callbacks()

    async def on_tick(self, tick: TickData) -> None:
        """Handle incoming tick data and react immediately."""
        try:
            # Track last tick time per symbol
            self._last_tick_per_symbol[tick.symbol] = datetime.now(timezone.utc)

            # Periodic background cleanup of expired pairs (throttled).
            now = time.time()
            if now - self._last_cleanup_time >= self._cleanup_interval_sec:
                self._last_cleanup_time = now

                async def _cleanup_and_sync() -> None:
                    await self.pair_manager.cleanup()
                    await self._sync_symbol_callbacks()

                try:
                    asyncio.create_task(_cleanup_and_sync())
                except RuntimeError:
                    # No running loop in some test contexts; run inline.
                    await _cleanup_and_sync()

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
                        t0 = self.price_trackers.get(pair[0])
                        t1 = self.price_trackers.get(pair[1])
                        c0 = len(t0.candles) if t0 else 0
                        c1 = len(t1.candles) if t1 else 0
                        self._log_throttled(
                            pair,
                            "insufficient_data",
                            f"Insufficient data for {pair[0]}/{pair[1]}: "
                            f"{c0}/{self.config.price_tracker.lookback_period} "
                            f"for {pair[0]}, {c1}/{self.config.price_tracker.lookback_period} "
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
        """Process a single trading pair: analyze spread and manage positions.

        Gated by :attr:`pause_level` (ADR-014 D2):

        - ``PauseLevel.ENTRIES_AND_EXITS`` → short-circuit at the top;
          the spread analysis, position-manager DB query, and both
          decision paths are skipped. ``on_tick`` keeps adding to the
          price trackers so the next resume is warm.
        - ``PauseLevel.ENTRIES`` → run exits (close existing
          positions), skip entries.
        - ``PauseLevel.NONE`` → run both (default).

        The risk manager is unaffected: it runs on its own consumer
        subscription and can still publish ``FORCE_CLOSE`` signals
        for SL / TP / timeout in all pause levels.
        """
        # ADR-014 D2: passive mode short-circuit. Skip the expensive
        # spread analysis + position-manager DB call + both decision
        # paths. on_tick still feeds the price trackers.
        if self.pause_level == PauseLevel.ENTRIES_AND_EXITS:
            return

        try:
            # Step 1: Get OHLC-average prices for spread analysis
            prices1, prices2 = self._get_avg_prices(pair)
            candle1 = self.price_trackers[pair[0]].current_candle
            candle2 = self.price_trackers[pair[1]].current_candle
            if candle1 is None or candle2 is None:
                return
            current_price1 = candle1.close
            current_price2 = candle2.close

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
                if self.pair_manager.position_matches_pair(pos, pair)
            ]

            # Step 4: Manage exits (close existing positions if needed)
            # ADR-014 D2: skip if exits_paused. The risk manager is
            # unaffected and can still FORCE_CLOSE on SL/TP/timeout.
            closed_count = 0
            if not self._exits_paused:
                closed_count = await self._manage_exits(
                    current_price1, current_price2, pair_positions, pair
                )

            # Step 5: Manage entries (open new positions if criteria met)
            # ADR-014 D2: skip if entries_paused.
            if not self._entries_paused:
                n_active = len(pair_positions) - closed_count
                if (
                    self.pair_manager.seconds_since_entry(pair)
                    >= self.config.backoff_entry_sec
                ):
                    await self._manage_entries(
                        analysis, current_price1, current_price2, n_active, pair
                    )

        except Exception as e:
            logger.error(
                f"Error in process_pair({pair[0]}/{pair[1]}): {e}", exc_info=True
            )
            raise

    def load_historical_data(  # type: ignore[override]
        self, ticks_histories: Dict[str, list[Any]]
    ) -> None:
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
        for symbol in pair:
            tracker = self.price_trackers.get(symbol)
            if tracker is None:
                return False
            if not tracker.has_sufficient_data or tracker.current_candle is None:
                return False
        return True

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
            self.pair_manager.record_entry(pair)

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

        # Criterion 2: Check if pair is active (not expired)
        if not self._is_pair_active(pair):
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
        z_change = abs(analysis.z_score) - self.zscore_exit
        expected_spread_profit = z_change * analysis.std_spread
        position_value = price1 + analysis.ratio * price2
        expected_profit_pct = (
            expected_spread_profit / position_value if position_value > 0 else 0.0
        )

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
        corr_confidence = max(
            0.0, min(1.0, abs(analysis.correlation) / abs(self.min_correlation))
        )
        z_confidence = max(
            0.0, min(1.0, abs(analysis.z_score) / abs(self.zscore_entry))
        )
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

        # Uniform sizing contract: ratio = budget fraction (sums to 1).
        # Convert the OLS hedge ratio β (a quantity ratio: q2 = β·q1)
        # into budget fractions so the resulting quantities preserve the
        # hedge.  With budget B:
        #   q1 = (r1·B) / p1,  q2 = (r2·B) / p2
        # We want q2/q1 = β  →  r2·p1 / (r1·p2) = β
        # Choose r1 = p1/(p1 + β·p2), r2 = β·p2/(p1 + β·p2)  (Σ = 1).
        denom = price1 + ratio * price2
        ratio_1 = price1 / denom
        ratio_2 = ratio * price2 / denom

        leg1 = TradeLeg(symbol=pair[0], side=leg1_side, ratio=ratio_1, price=price1)  # type: ignore[arg-type]
        leg2 = TradeLeg(symbol=pair[1], side=leg2_side, ratio=ratio_2, price=price2)  # type: ignore[arg-type]

        signal = Signal(
            id=str(uuid4()),
            strategy=self.strategy_name,
            signal_type="OPEN",
            legs=[leg1, leg2],
            confidence=confidence,
            metadata=metadata or {},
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
                side=closing_side,  # type: ignore[arg-type]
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
        if self.publisher is None:
            logger.warning("No publisher configured; cannot publish signal")
            return

        stream_name = f"signals:{self.strategy_name.lower()}"
        entry_id = await self.publisher.publish(
            stream_name, {"data": signal.model_dump_json()}
        )

        if entry_id:
            logger.debug(f"Published signal {signal.id} to {stream_name}")
        else:
            logger.error(f"Failed to publish signal {signal.id} to {stream_name}")

    # ========================================================================
    # Utilities
    # ========================================================================

    def get_metrics(self) -> dict:
        """Return strategy metrics."""
        # Build per-symbol last tick times (ISO format, or None if no tick yet)
        last_tick_per_symbol = {
            sym: (
                self._last_tick_per_symbol[sym].isoformat()
                if sym in self._last_tick_per_symbol
                else None
            )
            for sym in self.price_trackers
        }

        # Per-pair history accumulation progress (completed candles vs lookback).
        pair_history_progress = {}
        for pair in self.pairs:
            progress: Dict[str, Dict[str, int]] = {}
            for symbol in pair:
                tracker = self.price_trackers.get(symbol)
                if tracker is not None:
                    progress[symbol] = {
                        "accumulated": len(tracker.candles),
                        "needed": tracker.lookback_period,
                    }
            pair_history_progress[pair] = progress

        metrics = self.pair_manager.get_metrics()
        metrics.update(
            {
                "strategy": self.strategy_name,
                "is_listening": self.is_listening,
                "pause_level": self.pause_level.value,
                "pause_label": _PAUSE_LABELS[self.pause_level],
                "entries_paused": self._entries_paused,
                "exits_paused": self._exits_paused,
                "buffer_sizes": {
                    symbol: tracker.get_buffer_size()
                    for symbol, tracker in self.price_trackers.items()
                },
                "ema_initialized": {
                    symbol: len(tracker.candles) > 0
                    for symbol, tracker in self.price_trackers.items()
                },
                "pair_history_progress": pair_history_progress,
                "last_tick_per_symbol": last_tick_per_symbol,
            }
        )
        return metrics

    def _log_throttled(self, pair: tuple[str, str], key: str, message: str) -> None:
        """Log message only if log_interval has elapsed since last log for this pair."""
        if not self.pair_manager.is_tracked(pair):
            return
        if not self.pair_manager.should_log(pair, key):
            return
        logger.info(message)
        self.pair_manager.record_log(pair, key)
