"""Basket lifecycle as a :class:`Service` (ADR-016/017).

Listens for discovery, invalidation, and untradeable-symbol events, owns
basket state, and updates the linked :class:`BasketStrategyService` symbol set.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

from src.basket_discovery.models import DiscoveredBasket
from src.domain import Position
from src.position_manager.base import BasePositionManager
from src.services.event_bus import EventType
from src.services.event_bus.in_memory import Listener
from src.services.event_bus.service import RedisEventBusService
from src.services.service import Service
from src.streams.listeners import parse_json_data
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.services.basket_strategy_service import BasketStrategyService


def _default_expiry() -> datetime:
    """Return a default expiry 15 days from now."""
    from datetime import timedelta

    return datetime.now(timezone.utc) + timedelta(days=15)


@dataclass
class BasketState:
    """Mutable state for a tracked basket."""

    expires_at: Optional[datetime] = None
    metadata: Optional[Any] = None


class BasketService(Service):
    """Manages basket state and reacts to discovery / invalidation events."""

    def __init__(
        self,
        strategy_name: str,
        *,
        position_manager: BasePositionManager,
        event_bus_service: RedisEventBusService,
        strategy: BasketStrategyService,
        db_pool: Optional[Any] = None,
        crud: Optional[Any] = None,
        log_interval: float = 30.0,
    ) -> None:
        service_id = f"basket:{strategy_name}"
        super().__init__(service_id=service_id, name=f"Basket ({strategy_name})")
        self.depends_on(event_bus_service)

        self.strategy_name = strategy_name
        self.position_manager = position_manager
        self._event_bus_service = event_bus_service
        self._strategy = strategy
        self.db_pool = db_pool
        self.crud = crud
        self.log_interval = log_interval

        self._baskets: Dict[Tuple[str, ...], BasketState] = {}
        self._last_entry_time: Dict[Tuple[str, ...], float] = {}
        self._last_log_time: Dict[str, float] = {}
        self._listeners: list[Listener] = []

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def baskets(self) -> List[DiscoveredBasket]:
        return [
            state.metadata
            for state in self._baskets.values()
            if state.metadata is not None
        ]

    @property
    def symbols(self) -> Set[str]:
        symbols: Set[str] = set()
        for assets in self._baskets:
            symbols.update(assets)
        return symbols

    @property
    def active_baskets(self) -> List[DiscoveredBasket]:
        return [
            state.metadata
            for assets, state in self._baskets.items()
            if state.metadata is not None and self.is_active(assets)
        ]

    @property
    def expired_baskets(self) -> List[DiscoveredBasket]:
        return [
            state.metadata
            for assets, state in self._baskets.items()
            if state.metadata is not None and not self.is_active(assets)
        ]

    # ------------------------------------------------------------------
    # Service lifecycle
    # ------------------------------------------------------------------

    async def should_start(self) -> bool:
        return self._strategy._armed

    async def on_start(self) -> None:
        await self.bootstrap()
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.BASKETS_UPDATED,
                self._on_baskets_updated_event,
            )
        )
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.BASKETS_INVALIDATE,
                self._on_baskets_invalidate_event,
            )
        )
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.SYMBOLS_UNTRADEABLE,
                self._on_symbols_untradeable_event,
            )
        )
        self._strategy._sync_symbol_callbacks()
        self._mark_running()
        logger.info(
            f"BasketService started for {self.strategy_name}: "
            f"{len(self._baskets)} basket(s)"
        )

    async def on_stop(self) -> None:
        for listener in list(self._listeners):
            self._event_bus_service.remove_listener(listener)
        self._listeners.clear()
        logger.info(f"BasketService stopped for {self.strategy_name}")

    async def _on_baskets_updated_event(self, payload: dict) -> None:
        event = parse_json_data(payload) if "data" in payload else payload
        await self._handle_discovery_update(event)

    async def _on_baskets_invalidate_event(self, payload: dict) -> None:
        event = parse_json_data(payload) if "data" in payload else payload
        await self._handle_invalidation(event)

    async def _on_symbols_untradeable_event(self, payload: dict) -> None:
        symbols = set(payload.get("symbols", []))
        if symbols:
            await self.on_symbols_untradeable(symbols)

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    async def _handle_discovery_update(self, event: dict) -> None:
        strategy_name = event.get("strategy_name")
        if strategy_name and strategy_name != self.strategy_name:
            logger.debug(
                f"BasketService '{self.strategy_name}' ignoring basket update "
                f"for '{strategy_name}'"
            )
            return

        raw_baskets = event.get("baskets", [])
        logger.info(
            f"BasketService '{self.strategy_name}' received basket update: "
            f"{len(raw_baskets)} raw basket(s)"
        )
        discovered = [DiscoveredBasket.from_dict(b) for b in raw_baskets]
        if not discovered:
            logger.info(
                f"BasketService '{self.strategy_name}' no baskets in update"
            )
            return

        await self.register_discovered_baskets(discovered)
        self._strategy._sync_symbol_callbacks()

    async def _handle_invalidation(self, event: dict) -> None:
        strategy_name = event.get("strategy_name")
        if strategy_name and strategy_name != self.strategy_name:
            return

        invalidated = event.get("invalidated_baskets", []) or []
        if not invalidated:
            return

        await self.invalidate_baskets([tuple(a) for a in invalidated])
        self._strategy._sync_symbol_callbacks()

    async def on_symbols_untradeable(self, symbols: Set[str]) -> None:
        """Expire baskets that contain symbols that failed to open a position."""
        await self.invalidate_baskets_for_symbols(symbols)
        self._strategy._sync_symbol_callbacks()

    # ------------------------------------------------------------------
    # Basic queries
    # ------------------------------------------------------------------

    def is_tracked(self, assets: Tuple[str, ...]) -> bool:
        return assets in self._baskets

    def is_active(self, assets: Tuple[str, ...]) -> bool:
        state = self._baskets.get(assets)
        if state is None or state.expires_at is None:
            return False
        return state.expires_at > datetime.now(timezone.utc)

    def get_expires_at(self, assets: Tuple[str, ...]) -> Optional[datetime]:
        state = self._baskets.get(assets)
        return state.expires_at if state is not None else None

    def position_matches_basket(
        self, position: Position, assets: Tuple[str, ...]
    ) -> bool:
        pos_assets = position.metadata.get("basket_assets")
        if pos_assets is None:
            return False
        return list(pos_assets) == list(assets)

    # ------------------------------------------------------------------
    # Timing helpers
    # ------------------------------------------------------------------

    def record_entry(self, assets: Tuple[str, ...]) -> None:
        self._last_entry_time[assets] = time.time()

    def seconds_since_entry(self, assets: Tuple[str, ...]) -> float:
        if assets not in self._last_entry_time:
            return float("inf")
        return time.time() - self._last_entry_time[assets]

    def should_log(self, key: str) -> bool:
        last = self._last_log_time.get(key, 0)
        return time.time() - last >= self.log_interval

    def record_log(self, key: str) -> None:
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
        self._baskets[assets] = BasketState(expires_at=expires_at, metadata=discovered)
        if assets not in self._last_entry_time:
            self._init_basket_timing(assets)

    async def drop_basket(self, assets: Tuple[str, ...]) -> None:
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

        await self.cleanup()
        for db in discovered:
            self.add_basket(db.assets, discovered=db, expires_at=db.expires_at)

        logger.info(
            f"Discovered {len(discovered)} basket(s) for {self.strategy_name}"
        )

    async def invalidate_baskets(
        self, invalidated: List[Tuple[str, ...]]
    ) -> List[Tuple[str, ...]]:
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
        return {
            "total_baskets": len(self._baskets),
            "basket_assets": [list(a) for a in self._baskets],
            "active_baskets": [
                list(a) for a in self._baskets if self.is_active(a)
            ],
            "expired_baskets": [
                list(a) for a in self._baskets if not self.is_active(a)
            ],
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

    def _init_basket_timing(self, assets: Tuple[str, ...]) -> None:
        self._last_entry_time[assets] = 0.0


__all__ = ["BasketService", "BasketState", "_default_expiry"]
