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
from typing import Any, Dict, List, Literal, Optional, Set
from uuid import uuid4

import numpy as np
from pydantic import BaseModel

from src.domain import Candlestick, Position, Signal, TickData, TradeLeg
from src.monitoring.metrics import trading_signal_count
from src.position_manager import BasePositionManager
from src.strategies.base_strategy import BaseStrategy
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


def _default_expiry() -> datetime:
    """Return a default expiry 15 days from now."""
    from datetime import timedelta

    return datetime.now(timezone.utc) + timedelta(days=15)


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


class PairStatus:
    """Lifecycle status for a tracked pair."""

    ACTIVE = "active"
    OBSOLETE = "obsolete"


@dataclass
class PairState:
    """Mutable state for a tracked pair.

    Replaces the scattered ``pair_expiry`` and ``discovered_pair_metadata``
    dicts with a single per-pair object.
    """

    status: str = PairStatus.ACTIVE
    expires_at: Optional[datetime] = None
    metadata: Optional[Any] = None


class PairSourceConfig(BaseModel):
    """Configuration for how pairs are sourced."""

    type: Literal["static", "discovered"] = "static"
    universe: list[str] | str = "top20"
    expiry_factor: float = 0.5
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
        self.db_pool = db_pool
        self.is_listening = False

        # Pair state: single source of truth for all pair-level metadata.
        # Replaces the old ``self.pairs`` list + ``pair_expiry`` +
        # ``discovered_pair_metadata`` dicts.
        self._pairs: Dict[tuple[str, str], PairState] = {}

        # Entry management timing per pair
        self._last_entry_time: Dict[tuple[str, str], float] = {}

        if config.pair_source.type == "discovered":
            logger.info(
                "PairsStrategy initialized in discovery mode. "
                "Pairs will be set via update_pairs() when discovered."
            )
        elif config.pair_source.type == "static":
            logger.warning(
                "PairsStrategy initialized with pair_source.type='static' but "
                "hardcoded pairs are no longer supported. Use 'discovered' mode."
            )

        # Price trackers start empty; populated by _sync_symbol_callbacks()
        self.price_trackers: Dict[str, PriceTracker] = {}

        # Per-symbol last tick tracking for status queries
        self._last_tick_per_symbol: Dict[str, datetime] = {}

        # Logging timers per pair
        self.log_interval = config.log_interval
        self.last_log_time: Dict[tuple[str, str], Dict[str, float]] = {}

        logger.info(
            f"PairsStrategy initialized (discovery mode), "
            f"lookback={self.config.price_tracker.lookback_period}, z_entry={self.zscore_entry}, "
            f"z_exit={self.zscore_exit}, min_corr={self.min_correlation}, "
            f"tick_accum={config.price_tracker.tick_accumulation_sec}s"
        )

    # ------------------------------------------------------------------
    # Backward-compatible properties derived from ``_pairs``
    # ------------------------------------------------------------------

    @property
    def pairs(self) -> list[tuple[str, str]]:
        """Return the current list of tracked pairs (order-preserving)."""
        return list(self._pairs.keys())

    @property
    def symbols(self) -> Set[str]:
        """Return all symbols present in tracked pairs."""
        symbols = set()
        for pair in self._pairs.keys():
            symbols.add(pair[0])
            symbols.add(pair[1])
        return symbols

    # ========================================================================
    # Public API
    # ========================================================================

    def start_listening(self) -> None:
        """Start listening for tick data from consumer.

        Loads pairs from persistent storage before starting.
        """
        if not self.consumer:
            logger.error("Consumer not configured; cannot start listening.")
            return

        # Load pairs from DB and active positions before starting.
        # Use create_task so it runs in the background without blocking
        # the synchronous start_listening interface.
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._reload_pairs())
        except RuntimeError:
            # No running loop; skip async load
            logger.warning("No event loop running; skipping pair load")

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

    def _add_pair(
        self,
        pair: tuple[str, str],
        discovered: Any = None,
        status: str = PairStatus.ACTIVE,
        expires_at: datetime | None = None,
    ) -> None:
        """Add (or re-activate) a pair, initializing all per-pair state.

        If the pair is already tracked its state is overwritten, which is
        the desired behaviour when a discovered pair is refreshed with new
        metadata.
        """
        self._pairs[pair] = PairState(
            status=status, expires_at=expires_at, metadata=discovered
        )
        if pair not in self._last_entry_time:
            self._init_pair_timing(pair)

    def _remove_pair(self, pair: tuple[str, str]) -> None:
        """Physically remove a pair and all of its associated state."""
        self._pairs.pop(pair, None)
        self._last_entry_time.pop(pair, None)
        self.last_log_time.pop(pair, None)

    def _cleanup_expired_pairs(self) -> None:
        """Mark pairs whose ``expires_at`` has passed as OBSOLETE.

        Called from ``update_pairs()`` and entry evaluation so that expiry
        is enforced even when no new discovery results arrive.
        """
        now = datetime.now(timezone.utc)
        for pair, state in self._pairs.items():
            if (
                state.status == PairStatus.ACTIVE
                and state.expires_at is not None
                and now >= state.expires_at
            ):
                state.status = PairStatus.OBSOLETE
                logger.info(
                    f"Pair {pair[0]}/{pair[1]} expired at {state.expires_at}, "
                    f"marked OBSOLETE"
                )

    async def _get_all_active_position_pairs(self) -> set[tuple[str, str]]:
        """Return all unique pairs from active positions for this strategy.

        Reconstructs pair tuples from position leg symbols, preserving
        the original order (leg0 = pair[0], leg1 = pair[1]).
        """
        pairs: set[tuple[str, str]] = set()
        try:
            active_positions = await self.position_manager.get_active_positions(
                strategy_type=self.strategy_name
            )
            for position in active_positions:
                if len(position.legs) >= 2:
                    pair = (position.legs[0].symbol, position.legs[1].symbol)
                    pairs.add(pair)
        except Exception as e:
            logger.warning(
                f"Failed to get active positions for pair reconstruction: {e}"
            )
        return pairs

    async def _reload_pairs(self) -> None:
        """Rebuild the in-memory pair set from the DB + active positions.

        Called on startup and on the ``pairs:invalidate`` event
        (T-037; ADR-013 D3). The method **resets** the in-memory
        state first (``_pairs`` + ``_last_entry_time`` +
        ``last_log_time``), then re-adds:

        1. Non-expired DB-backed pairs as **ACTIVE** (via
           :meth:`DiscoveredPairCRUD.get_active_pairs`).
        2. Pairs that only exist because of an open position
           (not in the DB) as **OBSOLETE** so new entries are
           blocked while exits continue normally.

        ``_sync_symbol_callbacks()`` is called at the end to
        unregister tick callbacks for symbols that no longer appear
        in any pair (e.g. the invalidated pair's symbols after a
        reload with no open positions) and to register new ones.

        The reset semantics matter: the in-memory state is wiped
        before the rebuild, so a pair that was removed from the DB
        (e.g. via ``crud.delete_pair`` or via the auto-discovery
        ``save_pairs`` cycle reclaiming an invalidated row) does not
        linger as a stale OBSOLETE entry. The previous
        additive-only method was renamed from ``_load_pairs`` to
        ``_reload_pairs`` in T-037 so the call site (the operator's
        ``on_pairs_invalidated`` event handler) makes the reset
        contract explicit.
        """
        from src.data_operations.discovered_pairs import DiscoveredPairCRUD

        # 0. Reset the in-memory state. The previous (stale) pair
        # set, entry-time tracking, and per-pair log timers are
        # dropped; the rebuild below re-populates them.
        self._pairs.clear()
        self._last_entry_time.clear()
        self.last_log_time.clear()

        discovered_pairs: list = []
        position_pairs: set[tuple[str, str]] = set()

        # 1. Load non-expired discovered pairs from DB
        if self.db_pool is not None:
            try:
                crud = DiscoveredPairCRUD(self.db_pool)
                discovered_pairs = await crud.get_active_pairs(
                    strategy_type=self.strategy_name
                )
                logger.info(
                    f"Loaded {len(discovered_pairs)} active discovered pair(s) "
                    f"from DB for {self.strategy_name}"
                )
            except Exception as e:
                logger.warning(
                    f"Failed to load discovered pairs from DB for {self.strategy_name}: {e}"
                )
        else:
            logger.warning(
                f"No db_pool available; skipping discovered pair load for {self.strategy_name}"
            )

        # 2. Load pairs from active positions
        try:
            position_pairs = await self._get_all_active_position_pairs()
            if position_pairs:
                logger.info(
                    f"Found {len(position_pairs)} pair(s) from active positions "
                    f"for {self.strategy_name}"
                )
        except Exception as e:
            logger.warning(
                f"Failed to load pairs from active positions for {self.strategy_name}: {e}"
            )

        # 3. Populate _pairs from the freshly-loaded data
        for dp in discovered_pairs:
            self._add_pair(
                dp.pair,
                discovered=dp,
                status=PairStatus.ACTIVE,
                expires_at=dp.expires_at,
            )

        now = datetime.now(timezone.utc)
        for pair in position_pairs:
            if pair not in self._pairs:
                self._add_pair(
                    pair,
                    status=PairStatus.OBSOLETE,
                    expires_at=now,
                )

        pairs_str = (
            ", ".join(f"{p[0]}/{p[1]}" for p in self.pairs) if self.pairs else "none"
        )
        logger.info(
            f"{self.strategy_name} reloaded {len(self.pairs)} pair(s): {pairs_str}"
        )

        await self._sync_symbol_callbacks()

    async def on_position_closed(self, position: Position) -> None:
        """Callback for ``positions:closed:<strategy_name>`` events.

        When the last open position for an obsolete pair closes, physically
        removes the pair so that exit logic no longer runs for it.
        """
        if len(position.legs) < 2:
            return

        pair = (position.legs[0].symbol, position.legs[1].symbol)
        state = self._pairs.get(pair)
        if not state or state.status != PairStatus.OBSOLETE:
            return

        try:
            active = await self.position_manager.get_active_positions(
                strategy_type=self.strategy_name
            )
            pair_active = [p for p in active if self._position_matches_pair(p, pair)]
            if not pair_active:
                self._remove_pair(pair)
                logger.info(
                    f"Removed obsolete pair {pair[0]}/{pair[1]} after last position closed"
                )
                await self._sync_symbol_callbacks()
        except Exception as e:
            logger.warning(f"Failed to clean up obsolete pair {pair}: {e}")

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

    def _init_pair_timing(self, pair: tuple[str, str]) -> None:
        """Initialize backoff/log timers for a newly added pair."""
        self._last_entry_time[pair] = 0.0
        self.last_log_time[pair] = {
            "market": 0,
            "insufficient_data": 0,
            "exit_eval": 0,
            "entry_eval": 0,
        }

    # ------------------------------------------------------------------
    # Untradeable handler
    # ------------------------------------------------------------------

    async def on_symbols_untradeable(self, symbols: Set[str]) -> None:
        """Handle symbols that failed to open a position.

        Marks pairs as OBSOLETE when active positions exist,
        otherwise deletes them from DB and local tracking.
        Publishes ``pairs:deleted`` when deletions occur.
        """
        deleted_pairs: list[tuple[str, str]] = []
        deleted_symbols: set[str] = set()

        for pair in list(self._pairs.keys()):
            if pair[0] not in symbols and pair[1] not in symbols:
                continue

            try:
                active = await self.position_manager.get_active_positions(
                    strategy_type=self.strategy_name
                )
                pair_active = [
                    p for p in active if self._position_matches_pair(p, pair)
                ]
            except Exception:
                pair_active = []

            if pair_active:
                self._pairs[pair].status = PairStatus.OBSOLETE
                self._pairs[pair].expires_at = datetime.now(timezone.utc)
                logger.warning(
                    f"Marked pair {pair[0]}/{pair[1]} OBSOLETE "
                    f"({len(pair_active)} active position(s))"
                )
            else:
                self._remove_pair(pair)
                logger.warning(
                    f"Removed pair {pair[0]}/{pair[1]} (no active positions)"
                )
                if self.db_pool is not None:
                    try:
                        from src.data_operations.discovered_pairs import (
                            DiscoveredPairCRUD,
                        )

                        crud = DiscoveredPairCRUD(self.db_pool)
                        await crud.delete_pair(self.strategy_name, pair)
                    except Exception as e:
                        logger.warning(f"Failed to delete pair from DB: {e}")
                deleted_pairs.append(pair)
                deleted_symbols.update(pair)

        if deleted_pairs and self.publisher is not None:
            await self.publisher.publish(
                StreamKey.PAIRS_DELETED,
                {
                    "data": json.dumps(
                        {
                            "strategy_name": self.strategy_name,
                            "deleted_pairs": [list(p) for p in deleted_pairs],
                            "symbols": sorted(deleted_symbols),
                        }
                    )
                },
            )

        await self._sync_symbol_callbacks()

    async def on_discovered_pairs(self, event: dict) -> None:
        """Handle pair update events from PairDiscoveryJob.

        Args:
            event: Dict with ``strategy_name`` and ``pairs`` keys.
        """
        from src.pair_discovery.models import DiscoveredPair

        strategy_name = event.get("strategy_name")
        if strategy_name and strategy_name != self.strategy_name:
            return

        raw_pairs = event.get("pairs", [])
        discovered_pairs = [DiscoveredPair.from_dict(dp) for dp in raw_pairs]
        await self.update_pairs(discovered_pairs)

    async def on_pairs_invalidated(self, event: dict) -> None:
        """Handle operator-driven pair invalidations (T-037; ADR-013 D3).

        The Telegram bot publishes ``pairs:invalidate`` after
        :meth:`src.data_operations.discovered_pairs.DiscoveredPairCRUD.invalidate_pair`
        soft-deletes the row (sets ``expires_at = now()``). The
        strategy reacts by reloading its in-memory pair set from
        the DB + active positions via :meth:`_reload_pairs`, which:

        1. Resets the in-memory state (``_pairs`` +
           ``_last_entry_time`` + ``last_log_time``).
        2. Reads non-expired rows from the DB via
           :meth:`DiscoveredPairCRUD.get_active_pairs` (the invalidated
           row is excluded because ``expires_at = now() < now()``).
        3. Adds DB-backed pairs as ACTIVE.
        4. For pairs that only exist because of an open position
           (not in the DB), adds them as OBSOLETE so new entries
           are blocked while exits continue normally.
        5. Calls :meth:`_sync_symbol_callbacks` to drop the
           tick callback for any symbol that no longer appears in
           a pair (the invalidated pair's symbols are unregistered
           if no position is open for them).

        Hard-delete of the soft-deleted DB row is the auto-discovery
        job's responsibility (its ``save_pairs`` ``DELETE`` reclaims
        the row on the next scheduled tick).

        Args:
            event: Dict with ``strategy_name`` and ``invalidated_pairs``
                keys (post-parse shape from
                :func:`src.streams.listeners.parse_pairs_invalidate`).
                The strategy name must match this strategy; the
                ``invalidated_pairs`` list is informational (the
                reload is the source of truth, not the event payload).
        """
        strategy_name = event.get("strategy_name")
        if strategy_name and strategy_name != self.strategy_name:
            return

        invalidated_pairs = event.get("invalidated_pairs", []) or []
        if not invalidated_pairs:
            return

        logger.info(
            f"on_pairs_invalidated: reloading pairs after invalidate of "
            f"{[f'{p[0]}/{p[1]}' for p in invalidated_pairs]}"
        )
        await self._reload_pairs()

    # ------------------------------------------------------------------
    # Public pair update API
    # ------------------------------------------------------------------

    async def update_pairs(self, discovered_pairs: list) -> None:
        """Update pair statuses from a list of DiscoveredPair objects.

        Newly discovered pairs (or rediscovered pairs) become ACTIVE.
        Pairs that are no longer in the discovered set become OBSOLETE
        (exit-only).  Physical removal happens lazily via
        ``on_closed_position`` once the last open position closes.

        Symbol registration (PriceTrackers, tick callbacks) is handled
        by ``_sync_symbol_callbacks()`` after the pair set is updated.
        """
        from src.pair_discovery.models import DiscoveredPair

        current_pairs = set(self._pairs.keys())
        discovered_set: set[tuple[str, str]] = set()

        # Activate / re-activate discovered pairs
        for dp in discovered_pairs:
            if not isinstance(dp, DiscoveredPair):
                logger.warning(f"Skipping non-DiscoveredPair item: {type(dp)}")
                continue
            pair = dp.pair
            discovered_set.add(pair)
            self._add_pair(
                pair,
                discovered=dp,
                status=PairStatus.ACTIVE,
                expires_at=dp.expires_at,
            )

        # Mark undiscovered or expired pairs as obsolete
        for pair in current_pairs - discovered_set:
            if self._pairs[pair].status == PairStatus.ACTIVE:
                self._pairs[pair].status = PairStatus.OBSOLETE
                self._pairs[pair].expires_at = datetime.now(timezone.utc)
        self._cleanup_expired_pairs()

        active_count = sum(
            1 for s in self._pairs.values() if s.status == PairStatus.ACTIVE
        )
        obsolete_count = len(self._pairs) - active_count
        logger.info(
            f"Updated pairs: {active_count} active, {obsolete_count} obsolete, "
            f"{len(self._pairs)} total"
        )

        await self._sync_symbol_callbacks()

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
        """Process a single trading pair: analyze spread and manage positions."""
        try:
            # Ensure pair state reflects expiry before managing exits/entries.
            self._cleanup_expired_pairs()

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

        # Criterion 2: Check if pair is obsolete or expired (exit-only)
        self._cleanup_expired_pairs()
        state = self._pairs.get(pair)
        if state is not None and state.status == PairStatus.OBSOLETE:
            self._log_throttled(
                pair,
                "entry_eval",
                f"Pair {pair[0]}/{pair[1]} obsolete/expired, skipping entry",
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
        now = datetime.now(timezone.utc)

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

        return {
            "strategy": self.strategy_name,
            "is_listening": self.is_listening,
            "total_pairs": len(self.pairs),
            "pairs": self.pairs,
            "active_pairs": [
                pair
                for pair, state in self._pairs.items()
                if state.status == PairStatus.ACTIVE
            ],
            "obsolete_pairs": [
                pair
                for pair, state in self._pairs.items()
                if state.status == PairStatus.OBSOLETE
            ],
            "pair_expiry": {
                f"{pair[0]}/{pair[1]}": (
                    state.expires_at.isoformat()
                    if hasattr(state.expires_at, "isoformat")
                    else str(state.expires_at)
                )
                for pair, state in self._pairs.items()
                if state.expires_at is not None
            },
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

    def _log_throttled(self, pair: tuple[str, str], key: str, message: str) -> None:
        """Log message only if log_interval has elapsed since last log for this pair."""
        current_time = time.time()
        if current_time - self.last_log_time[pair].get(key, 0) >= self.log_interval:
            logger.info(message)
            self.last_log_time[pair][key] = current_time
