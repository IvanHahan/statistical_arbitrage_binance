"""Basket lifecycle manager for BasketStrategy.

Encapsulates all basket-level state (active baskets, expiry, entry/log timing)
and all persistence decisions for the ``discovered_baskets`` table.  The
strategy owns the manager through composition and delegates basket lifecycle
operations to it.

Mirrors :mod:`src.strategies.pair_manager` for the N-asset basket case.
"""

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from src.basket_discovery.models import DiscoveredBasket
from src.domain import Position
from src.position_manager import BasePositionManager
from src.utils.logging import logger


def _default_expiry() -> datetime:
    """Return a default expiry 15 days from now."""
    from datetime import timedelta

    return datetime.now(timezone.utc) + timedelta(days=15)


@dataclass
class BasketState:
    """Mutable state for a tracked basket.

    A basket is considered active while ``expires_at`` is in the future; once
    expired it is kept only to allow existing positions to exit.
    """

    expires_at: Optional[datetime] = None
    metadata: Optional[Any] = None


class BasketManager:
    """Manages basket lifecycle state and persistence for a single strategy.

    This class is intentionally decoupled from price/consumer logic.
    Callers (i.e. ``BasketStrategy``) are responsible for syncing symbol
    callbacks after any operation that changes the set of tracked baskets.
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

        # Basket state: single source of truth for all basket-level metadata.
        self._baskets: Dict[Tuple[str, ...], BasketState] = {}

        # Entry management timing per basket
        self._last_entry_time: Dict[Tuple[str, ...], float] = {}

        # Logging timers (strategy-level, not per-basket — matches current
        # BasketStrategy behaviour).
        self._last_log_time: Dict[str, float] = {}

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def baskets(self) -> List[DiscoveredBasket]:
        """Return the current list of active DiscoveredBasket objects."""
        return [
            state.metadata
            for state in self._baskets.values()
            if state.metadata is not None
        ]

    @property
    def symbols(self) -> Set[str]:
        """Return all symbols present in tracked baskets.

        The assets tuple is always the dict key; use it as the primary
        source so symbols work even for baskets added without a
        ``DiscoveredBasket`` (e.g. reconstructed from active positions).
        """
        symbols: Set[str] = set()
        for assets in self._baskets:
            symbols.update(assets)
        return symbols

    @property
    def active_baskets(self) -> List[DiscoveredBasket]:
        """Return non-expired baskets."""
        return [
            state.metadata
            for assets, state in self._baskets.items()
            if state.metadata is not None and self.is_active(assets)
        ]

    @property
    def expired_baskets(self) -> List[DiscoveredBasket]:
        """Return expired baskets that are still tracked."""
        return [
            state.metadata
            for assets, state in self._baskets.items()
            if state.metadata is not None and not self.is_active(assets)
        ]

    # ------------------------------------------------------------------
    # Basic queries
    # ------------------------------------------------------------------

    def is_tracked(self, assets: Tuple[str, ...]) -> bool:
        """Return True if the basket is currently tracked."""
        return assets in self._baskets

    def is_active(self, assets: Tuple[str, ...]) -> bool:
        """Return True if the basket is tracked and its expiry is in the future."""
        state = self._baskets.get(assets)
        if state is None or state.expires_at is None:
            return False
        return state.expires_at > datetime.now(timezone.utc)

    def get_expires_at(self, assets: Tuple[str, ...]) -> Optional[datetime]:
        """Return the expiry timestamp for a tracked basket, or None."""
        state = self._baskets.get(assets)
        return state.expires_at if state is not None else None

    def position_matches_basket(
        self, position: Position, assets: Tuple[str, ...]
    ) -> bool:
        """Check if a position belongs to a specific basket.

        Basket positions carry the asset tuple in
        ``position.metadata["basket_assets"]``.
        """
        pos_assets = position.metadata.get("basket_assets")
        if pos_assets is None:
            return False
        return list(pos_assets) == list(assets)

    # ------------------------------------------------------------------
    # Timing helpers
    # ------------------------------------------------------------------

    def record_entry(self, assets: Tuple[str, ...]) -> None:
        """Record the current time as the last entry time for a basket."""
        self._last_entry_time[assets] = time.time()

    def seconds_since_entry(self, assets: Tuple[str, ...]) -> float:
        """Return seconds elapsed since the last entry for a basket."""
        if assets not in self._last_entry_time:
            return float("inf")
        return time.time() - self._last_entry_time[assets]

    def should_log(self, key: str) -> bool:
        """Return True if enough time has passed since the last log for key."""
        last = self._last_log_time.get(key, 0)
        return time.time() - last >= self.log_interval

    def record_log(self, key: str) -> None:
        """Record the current time as the last log time for a key."""
        self._last_log_time[key] = time.time()

    # ------------------------------------------------------------------
    # Basket mutation
    # ------------------------------------------------------------------

    def add_basket(
        self,
        assets: Tuple[str, ...],
        discovered: Optional[DiscoveredBasket] = None,
        expires_at: Optional[datetime] = None,
    ) -> None:
        """Add (or re-activate) a basket, initializing all per-basket state.

        If the basket is already tracked its state is overwritten, which is the
        desired behaviour when a discovered basket is refreshed with new metadata.
        """
        self._baskets[assets] = BasketState(expires_at=expires_at, metadata=discovered)
        if assets not in self._last_entry_time:
            self._init_basket_timing(assets)

    async def drop_basket(self, assets: Tuple[str, ...]) -> None:
        """Physically remove a basket and delete its DB row."""
        self._baskets.pop(assets, None)
        self._last_entry_time.pop(assets, None)

        if self.db_pool is None:
            return

        try:
            from src.data_operations.discovered_baskets import DiscoveredBasketCRUD

            crud = (
                self.crud
                if self.crud is not None
                else DiscoveredBasketCRUD(self.db_pool)
            )
            await crud.delete_basket(self.strategy_name, assets)
        except Exception as e:
            label = "/".join(assets)
            logger.warning(f"Failed to delete basket {label} from DB: {e}")  # noqa: E501

    async def expire_basket(self, assets: Tuple[str, ...]) -> None:
        """Mark a basket expired in memory and in the DB.

        Existing positions are allowed to close; new entries are blocked by
        :meth:`is_active`.
        """
        state = self._baskets.get(assets)
        if state is None:
            return

        now = datetime.now(timezone.utc)
        state.expires_at = now

        if self.db_pool is None:
            return

        try:
            from src.data_operations.discovered_baskets import DiscoveredBasketCRUD

            crud = (
                self.crud
                if self.crud is not None
                else DiscoveredBasketCRUD(self.db_pool)
            )
            await crud.invalidate_basket(self.strategy_name, assets)
        except Exception as e:
            label = "/".join(assets)
            logger.warning(f"Failed to invalidate basket {label} in DB: {e}")  # noqa: E501

    # ------------------------------------------------------------------
    # Bulk lifecycle operations
    # ------------------------------------------------------------------

    async def bootstrap(self) -> None:
        """One-time startup load of baskets from the DB + active positions."""
        if self._baskets:
            logger.info(
                f"{self.strategy_name} already has {len(self._baskets)} "
                f"basket(s); skipping bootstrap"
            )
            return

        from src.data_operations.discovered_baskets import DiscoveredBasketCRUD

        self._baskets.clear()
        self._last_entry_time.clear()
        self._last_log_time.clear()

        discovered_baskets: list = []
        position_baskets: set[Tuple[str, ...]] = set()

        if self.db_pool is not None:
            try:
                crud = (
                    self.crud
                    if self.crud is not None
                    else DiscoveredBasketCRUD(self.db_pool)
                )
                discovered_baskets = await crud.get_active_baskets(
                    strategy_type=self.strategy_name
                )
                logger.info(
                    f"Loaded {len(discovered_baskets)} active discovered basket(s) "
                    f"from DB for {self.strategy_name}"
                )
            except Exception as e:
                logger.warning(
                    f"Failed to load discovered baskets from DB for "
                    f"{self.strategy_name}: {e}"
                )
        else:
            logger.warning(
                "No db_pool available; skipping discovered basket load "
                f"for {self.strategy_name}"
            )

        try:
            position_baskets = await self._get_all_active_position_baskets()
            if position_baskets:
                logger.info(
                    f"Found {len(position_baskets)} basket(s) from active positions "
                    f"for {self.strategy_name}"
                )
        except Exception as e:
            logger.warning(
                "Failed to load baskets from active positions for "
                f"{self.strategy_name}: {e}"
            )

        for db in discovered_baskets:
            self.add_basket(db.assets, discovered=db, expires_at=db.expires_at)

        now = datetime.now(timezone.utc)
        for assets in position_baskets:
            if assets not in self._baskets:
                self.add_basket(assets, expires_at=now)

        baskets_str = (
            ", ".join("/".join(a) for a in self._baskets) if self._baskets else "none"
        )
        logger.info(
            f"{self.strategy_name} bootstrapped "
            f"{len(self._baskets)} basket(s): {baskets_str}"
        )

    async def cleanup(self) -> List[Tuple[str, ...]]:
        """Remove expired baskets that have no active positions.

        Expired baskets with open positions are kept in memory so exits can
        continue.  Returns the list of baskets that were physically dropped.
        """
        now = datetime.now(timezone.utc)
        dropped: List[Tuple[str, ...]] = []

        for assets in list(self._baskets.keys()):
            state = self._baskets[assets]
            if state.expires_at is None or state.expires_at > now:
                continue

            active = await self._basket_has_active_positions(assets)
            if active:
                logger.info(
                    f"Basket {'/'.join(assets)} expired; keeping for exit-only "
                    f"({len(active)} active position(s))"
                )
                continue

            await self.drop_basket(assets)
            dropped.append(assets)
            logger.info(
                f"Dropped expired basket {'/'.join(assets)} (no active positions)"
            )

        return dropped

    async def register_discovered_baskets(
        self, discovered: List[DiscoveredBasket]
    ) -> None:
        """Persist discovered baskets and add them to tracked state.

        Args:
            discovered: list of ``DiscoveredBasket`` instances.
        """
        if not discovered:
            return

        if self.db_pool is not None:
            try:
                from src.data_operations.discovered_baskets import DiscoveredBasketCRUD

                crud = (
                    self.crud
                    if self.crud is not None
                    else DiscoveredBasketCRUD(self.db_pool)
                )
                await crud.save_baskets(self.strategy_name, discovered)
            except Exception as e:
                logger.warning(f"Failed to save discovered baskets to DB: {e}")

        self._baskets.clear()
        for db in discovered:
            self.add_basket(db.assets, discovered=db, expires_at=db.expires_at)

        logger.info(
            f"Discovered {len(discovered)} basket(s) for {self.strategy_name}"
        )

    async def invalidate_baskets(
        self, invalidated: List[Tuple[str, ...]]
    ) -> List[Tuple[str, ...]]:
        """Expire the given baskets and clean up any that are safe to drop.

        Returns the list of baskets that were physically dropped.
        """
        if not invalidated:
            return []

        logger.info(
            f"invalidate_baskets: expiring "
            f"{['/'.join(a) for a in invalidated]}"
        )

        for assets in invalidated:
            await self.expire_basket(assets)

        return await self.cleanup()

    async def invalidate_baskets_for_symbols(
        self, symbols: Set[str]
    ) -> List[Tuple[str, ...]]:
        """Expire any tracked baskets that contain one of the given symbols.

        Returns the list of baskets that were physically dropped.
        """
        for assets in list(self._baskets.keys()):
            if any(s in symbols for s in assets):
                await self.expire_basket(assets)

        return await self.cleanup()

    # ------------------------------------------------------------------
    # Position helpers
    # ------------------------------------------------------------------

    async def _basket_has_active_positions(
        self, assets: Tuple[str, ...]
    ) -> List[Position]:
        """Return active positions for a specific basket."""
        try:
            active = await self.position_manager.get_active_positions(
                strategy_type=self.strategy_name
            )
            return [p for p in active if self.position_matches_basket(p, assets)]
        except Exception as e:
            logger.warning(
                f"Failed to get active positions for {'/'.join(assets)}: {e}"
            )
            return []

    async def _get_all_active_position_baskets(self) -> set[Tuple[str, ...]]:
        """Return all unique baskets from active positions for this strategy."""
        baskets: set[Tuple[str, ...]] = set()
        try:
            active_positions = await self.position_manager.get_active_positions(
                strategy_type=self.strategy_name
            )
            for position in active_positions:
                basket_assets = position.metadata.get("basket_assets")
                if basket_assets is not None:
                    baskets.add(tuple(basket_assets))
        except Exception as e:
            logger.warning(
                f"Failed to get active positions for basket reconstruction: {e}"
            )
        return baskets

    # ------------------------------------------------------------------
    # Metrics
    # ------------------------------------------------------------------

    def get_metrics(self) -> dict:
        """Return basket-related metrics."""
        return {
            "total_baskets": len(self._baskets),
            "basket_assets": [list(a) for a in self._baskets],
            "active_baskets": [list(a) for a, s in self._baskets.items()
                               if self.is_active(a)],
            "expired_baskets": [list(a) for a, s in self._baskets.items()
                                if not self.is_active(a)],
            "basket_expiry": {
                "/".join(assets): (
                    state.expires_at.isoformat()
                    if hasattr(state.expires_at, "isoformat")
                    else str(state.expires_at)
                )
                for assets, state in self._baskets.items()
                if state.expires_at is not None
            },
        }

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _init_basket_timing(self, assets: Tuple[str, ...]) -> None:
        """Initialize backoff/timing for a newly added basket."""
        self._last_entry_time[assets] = 0.0
