"""Pair lifecycle manager for PairsStrategy.

Encapsulates all pair-level state (active pairs, expiry, entry/log timing)
and all persistence decisions for the ``discovered_pairs`` table.  The
strategy owns the manager through composition and delegates pair lifecycle
operations to it.
"""

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Set

from src.domain import Position
from src.position_manager import BasePositionManager
from src.utils.logging import logger


def _default_expiry() -> datetime:
    """Return a default expiry 15 days from now."""
    from datetime import timedelta

    return datetime.now(timezone.utc) + timedelta(days=15)


@dataclass
class PairState:
    """Mutable state for a tracked pair.

    A pair is considered active while ``expires_at`` is in the future; once
    expired it is kept only to allow existing positions to exit.
    """

    expires_at: Optional[datetime] = None
    metadata: Optional[Any] = None


class PairManager:
    """Manages pair lifecycle state and persistence for a single strategy.

    This class is intentionally decoupled from price-tracker/consumer logic.
    Callers (i.e. ``PairsStrategy``) are responsible for syncing symbol
    callbacks after any operation that changes the set of tracked pairs.
    """

    def __init__(
        self,
        strategy_name: str,
        position_manager: BasePositionManager,
        db_pool: Optional[Any] = None,
        crud: Optional[Any] = None,
        log_interval: float = 30.0,
    ):
        self.strategy_name = strategy_name
        self.position_manager = position_manager
        self.db_pool = db_pool
        self.crud = crud
        self.log_interval = log_interval

        # Pair state: single source of truth for all pair-level metadata.
        self._pairs: Dict[tuple[str, str], PairState] = {}

        # Entry management timing per pair
        self._last_entry_time: Dict[tuple[str, str], float] = {}

        # Logging timers per pair
        self._last_log_time: Dict[tuple[str, str], Dict[str, float]] = {}

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def pairs(self) -> list[tuple[str, str]]:
        """Return the current list of tracked pairs (order-preserving)."""
        return list(self._pairs.keys())

    @property
    def symbols(self) -> Set[str]:
        """Return all symbols present in tracked pairs."""
        symbols: Set[str] = set()
        for pair in self._pairs.keys():
            symbols.add(pair[0])
            symbols.add(pair[1])
        return symbols

    @property
    def active_pairs(self) -> list[tuple[str, str]]:
        """Return tracked pairs whose expiry is in the future."""
        return [pair for pair in self._pairs if self.is_active(pair)]

    @property
    def expired_pairs(self) -> list[tuple[str, str]]:
        """Return tracked pairs that have expired."""
        return [pair for pair in self._pairs if not self.is_active(pair)]

    # ------------------------------------------------------------------
    # Basic queries
    # ------------------------------------------------------------------

    def is_tracked(self, pair: tuple[str, str]) -> bool:
        """Return True if the pair is currently tracked."""
        return pair in self._pairs

    def is_active(self, pair: tuple[str, str]) -> bool:
        """Return True if the pair is tracked and its expiry is in the future."""
        state = self._pairs.get(pair)
        if state is None or state.expires_at is None:
            return False
        return state.expires_at > datetime.now(timezone.utc)

    def get_expires_at(self, pair: tuple[str, str]) -> Optional[datetime]:
        """Return the expiry timestamp for a tracked pair, or None."""
        state = self._pairs.get(pair)
        return state.expires_at if state is not None else None

    def position_matches_pair(self, position: Position, pair: tuple[str, str]) -> bool:
        """Check if a position belongs to a specific pair."""
        position_symbols = {leg.symbol for leg in position.legs}
        return position_symbols == set(pair)

    def find_pair_for_position(self, position: Position) -> Optional[tuple[str, str]]:
        """Return the tracked pair whose symbols match the position's legs."""
        position_symbols = {leg.symbol for leg in position.legs}
        for pair in self._pairs:
            if set(pair) == position_symbols:
                return pair
        return None

    # ------------------------------------------------------------------
    # Timing helpers
    # ------------------------------------------------------------------

    def record_entry(self, pair: tuple[str, str]) -> None:
        """Record the current time as the last entry time for a pair."""
        self._last_entry_time[pair] = time.time()

    def seconds_since_entry(self, pair: tuple[str, str]) -> float:
        """Return seconds elapsed since the last entry for a pair."""
        if pair not in self._last_entry_time:
            return float("inf")
        return time.time() - self._last_entry_time[pair]

    def should_log(self, pair: tuple[str, str], key: str) -> bool:
        """Return True if enough time has passed since the last log for key."""
        if pair not in self._pairs:
            return False
        if pair not in self._last_log_time:
            self._init_pair_timing(pair)
        last = self._last_log_time[pair].get(key, 0)
        return time.time() - last >= self.log_interval

    def record_log(self, pair: tuple[str, str], key: str) -> None:
        """Record the current time as the last log time for a pair/key."""
        if pair not in self._last_log_time:
            self._init_pair_timing(pair)
        self._last_log_time[pair][key] = time.time()

    # ------------------------------------------------------------------
    # Pair mutation
    # ------------------------------------------------------------------

    def add_pair(
        self,
        pair: tuple[str, str],
        discovered: Any = None,
        expires_at: Optional[datetime] = None,
    ) -> None:
        """Add (or re-activate) a pair, initializing all per-pair state.

        If the pair is already tracked its state is overwritten, which is the
        desired behaviour when a discovered pair is refreshed with new metadata.
        """
        self._pairs[pair] = PairState(expires_at=expires_at, metadata=discovered)
        if pair not in self._last_entry_time:
            self._init_pair_timing(pair)

    async def drop_pair(self, pair: tuple[str, str]) -> None:
        """Physically remove a pair and delete its DB row."""
        self._pairs.pop(pair, None)
        self._last_entry_time.pop(pair, None)
        self._last_log_time.pop(pair, None)

        if self.db_pool is None:
            return

        try:
            from src.data_operations.discovered_pairs import DiscoveredPairCRUD

            crud = (
                self.crud if self.crud is not None else DiscoveredPairCRUD(self.db_pool)
            )
            await crud.delete_pair(self.strategy_name, pair)
        except Exception as e:
            logger.warning(f"Failed to delete pair {pair[0]}/{pair[1]} from DB: {e}")

    async def expire_pair(self, pair: tuple[str, str]) -> None:
        """Mark a pair expired in memory and in the DB.

        Existing positions are allowed to close; new entries are blocked by
        :meth:`is_active`.
        """
        state = self._pairs.get(pair)
        if state is None:
            return

        now = datetime.now(timezone.utc)
        state.expires_at = now

        if self.db_pool is None:
            return

        try:
            from src.data_operations.discovered_pairs import DiscoveredPairCRUD

            crud = (
                self.crud if self.crud is not None else DiscoveredPairCRUD(self.db_pool)
            )
            await crud.invalidate_pair(self.strategy_name, pair)
        except Exception as e:
            logger.warning(f"Failed to invalidate pair {pair[0]}/{pair[1]} in DB: {e}")

    # ------------------------------------------------------------------
    # Bulk lifecycle operations
    # ------------------------------------------------------------------

    async def bootstrap(self) -> None:
        """One-time startup load of pairs from the DB + active positions."""
        if self._pairs:
            logger.info(
                f"{self.strategy_name} already has {len(self._pairs)} pair(s); "
                f"skipping bootstrap"
            )
            return

        from src.data_operations.discovered_pairs import DiscoveredPairCRUD

        self._pairs.clear()
        self._last_entry_time.clear()
        self._last_log_time.clear()

        discovered_pairs: list = []
        position_pairs: set[tuple[str, str]] = set()

        if self.db_pool is not None:
            try:
                crud = (
                    self.crud
                    if self.crud is not None
                    else DiscoveredPairCRUD(self.db_pool)
                )
                discovered_pairs = await crud.get_active_pairs(
                    strategy_type=self.strategy_name
                )
                logger.info(
                    f"Loaded {len(discovered_pairs)} active discovered pair(s) "
                    f"from DB for {self.strategy_name}"
                )
            except Exception as e:
                logger.warning(
                    f"Failed to load discovered pairs from DB for "
                    f"{self.strategy_name}: {e}"
                )
        else:
            logger.warning(
                "No db_pool available; skipping discovered pair load "
                f"for {self.strategy_name}"
            )

        try:
            position_pairs = await self._get_all_active_position_pairs()
            if position_pairs:
                logger.info(
                    f"Found {len(position_pairs)} pair(s) from active positions "
                    f"for {self.strategy_name}"
                )
        except Exception as e:
            logger.warning(
                "Failed to load pairs from active positions for "
                f"{self.strategy_name}: {e}"
            )

        for dp in discovered_pairs:
            self.add_pair(dp.pair, discovered=dp, expires_at=dp.expires_at)

        now = datetime.now(timezone.utc)
        for pair in position_pairs:
            if pair not in self._pairs:
                self.add_pair(pair, expires_at=now)

        pairs_str = (
            ", ".join(f"{p[0]}/{p[1]}" for p in self.pairs) if self.pairs else "none"
        )
        logger.info(
            f"{self.strategy_name} bootstrapped {len(self.pairs)} pair(s): {pairs_str}"
        )

    async def cleanup(self) -> list[tuple[str, str]]:
        """Remove expired pairs that have no active positions.

        Expired pairs with open positions are kept in memory so exits can
        continue.  Returns the list of pairs that were physically dropped.
        """
        now = datetime.now(timezone.utc)
        dropped: list[tuple[str, str]] = []

        for pair in list(self._pairs.keys()):
            state = self._pairs[pair]
            if state.expires_at is None or state.expires_at > now:
                continue

            active = await self._pair_has_active_positions(pair)
            if active:
                logger.info(
                    f"Pair {pair[0]}/{pair[1]} expired; keeping for exit-only "
                    f"({len(active)} active position(s))"
                )
                continue

            await self.drop_pair(pair)
            dropped.append(pair)
            logger.info(
                f"Dropped expired pair {pair[0]}/{pair[1]} (no active positions)"
            )

        return dropped

    async def register_discovered_pairs(self, discovered_pairs: list[Any]) -> None:
        """Persist discovered pairs and add them to tracked state.

        Args:
            discovered_pairs: list of ``DiscoveredPair`` instances.
        """
        if not discovered_pairs:
            return

        if self.db_pool is not None:
            try:
                from src.data_operations.discovered_pairs import DiscoveredPairCRUD

                crud = (
                    self.crud
                    if self.crud is not None
                    else DiscoveredPairCRUD(self.db_pool)
                )
                await crud.save_pairs(self.strategy_name, discovered_pairs)
            except Exception as e:
                logger.warning(f"Failed to save discovered pairs to DB: {e}")

        for dp in discovered_pairs:
            self.add_pair(dp.pair, discovered=dp, expires_at=dp.expires_at)

        logger.info(
            f"Discovered {len(discovered_pairs)} pair(s) for {self.strategy_name}"
        )

    async def invalidate_pairs(
        self, invalidated_pairs: list[tuple[str, str]]
    ) -> list[tuple[str, str]]:
        """Expire the given pairs and clean up any that are safe to drop.

        Returns the list of pairs that were physically dropped.
        """
        if not invalidated_pairs:
            return []

        logger.info(
            f"invalidate_pairs: expiring "
            f"{[f'{p[0]}/{p[1]}' for p in invalidated_pairs]}"
        )

        for pair in invalidated_pairs:
            await self.expire_pair(pair)

        return await self.cleanup()

    async def invalidate_pairs_for_symbols(
        self, symbols: Set[str]
    ) -> list[tuple[str, str]]:
        """Expire any tracked pairs that contain one of the given symbols.

        Returns the list of pairs that were physically dropped.
        """
        for pair in list(self._pairs.keys()):
            if pair[0] in symbols or pair[1] in symbols:
                await self.expire_pair(pair)

        return await self.cleanup()

    # ------------------------------------------------------------------
    # Position helpers
    # ------------------------------------------------------------------

    async def _pair_has_active_positions(self, pair: tuple[str, str]) -> list[Position]:
        """Return active positions for a specific pair."""
        try:
            active = await self.position_manager.get_active_positions(
                strategy_type=self.strategy_name
            )
            return [p for p in active if self.position_matches_pair(p, pair)]
        except Exception as e:
            logger.warning(
                f"Failed to get active positions for {pair[0]}/{pair[1]}: {e}"
            )
            return []

    async def _get_all_active_position_pairs(self) -> set[tuple[str, str]]:
        """Return all unique pairs from active positions for this strategy."""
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

    # ------------------------------------------------------------------
    # Metrics
    # ------------------------------------------------------------------

    def get_metrics(self) -> dict:
        """Return pair-related metrics."""
        return {
            "total_pairs": len(self.pairs),
            "pairs": self.pairs,
            "active_pairs": self.active_pairs,
            "expired_pairs": self.expired_pairs,
            "pair_expiry": {
                f"{pair[0]}/{pair[1]}": (
                    state.expires_at.isoformat()
                    if hasattr(state.expires_at, "isoformat")
                    else str(state.expires_at)
                )
                for pair, state in self._pairs.items()
                if state.expires_at is not None
            },
        }

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _init_pair_timing(self, pair: tuple[str, str]) -> None:
        """Initialize backoff/log timers for a newly added pair."""
        self._last_entry_time[pair] = 0.0
        self._last_log_time[pair] = {
            "market": 0,
            "insufficient_data": 0,
            "exit_eval": 0,
            "entry_eval": 0,
        }
