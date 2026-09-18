"""Basket cointegration strategy as a long-lived :class:`Service` (ADR-016/017).

The N-asset generalization of the pair strategy: Johansen cointegration
on triples (k=3), one cointegrating vector ``w`` per basket, live spread
= ``w · log(current_prices)`` z-scored against discovery-time mean/std.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple
from uuid import uuid4

import numpy as np
from pydantic import BaseModel, Field

from src.basket_discovery.models import DiscoveredBasket
from src.data_operations.discovered_baskets import (
    DiscoveredBasketCRUD,
    assets_match,
    basket_assets_key,
)
from src.data_operations.positions import PositionCRUD
from src.domain import (
    INVALIDATING_CLOSE_REASONS,
    Position,
    PositionCloseReason,
    Signal,
    TickData,
    TradeLeg,
)
from src.services.event_bus import EventType, get_bus
from src.services.event_bus.in_memory import Listener
from src.services.event_bus.market_symbols import publish_market_symbols_updated
from src.services.event_bus.payloads import (
    parse_json_data,
    parse_position,
    parse_tick_data,
)
from src.services.event_bus.service import RedisEventBusService
from src.strategies.continuous_strategy import (
    ContinuousStrategy,
    TickListener,
    running_mode_label,
)
from src.utils.logging import logger
from src.utils.market_hours import (
    TradingSessionConfig,
    is_session_open,
    next_session_open,
)

if TYPE_CHECKING:
    from src.services.scheduler_service import SchedulerService


class BasketStrategyConfig(BaseModel):
    """Live trading config for basket strategy (ADR-016)."""

    zscore_entry: float = 2.0
    zscore_exit: float = 0.5
    # Close (and refuse new entries) when |z| reaches this. ``None`` disables.
    zscore_stop: Optional[float] = None
    # Refuse entry unless ``zscore_stop - |z|`` is at least this many sigma.
    # Prevents knife-edge opens that stop out on the next tick (e.g. z=3.497
    # with stop=3.5). Ignored when ``zscore_stop`` is ``None``.
    zscore_stop_min_headroom: Optional[float] = 0.4
    # Exit when |z| moves this many sigma against the entry z (same sign).
    zscore_adverse_expansion: Optional[float] = None
    max_positions: int = 1
    max_positions_per_basket: int = 1
    commission_rate: float = 0.0005
    min_profit_margin_pct: float = 0.001
    log_interval: float = 5.0

    # Backoff to prevent rapid re-entries after closing a position
    backoff_entry_sec: float = 60.0

    # ADR-018 D4: per-position risk thresholds derived from spread variance
    stop_loss_spread_multiplier: float = 3.0
    half_life_multiplier: float = 5.0
    # Cap the stamped stop_loss_pct. ``None`` leaves the spread formula uncapped.
    max_stop_loss_pct: Optional[float] = None
    # Skip loaded baskets that contain any of these symbols (hub / toxic names).
    exclude_symbols: List[str] = Field(default_factory=list)


class BasketStrategyService(ContinuousStrategy, TickListener):
    """Statistical arbitrage strategy for cointegrated asset baskets.

    Basket state is loaded from PostgreSQL on start and whenever a
    ``baskets:updated`` / ``baskets:invalidate`` event arrives. The
    discovery job owns DB writes; this service only reads and reacts.
    """

    strategy_name = "basket_strategy"

    def __init__(
        self,
        strategy_name: str,
        config: BasketStrategyConfig,
        *,
        position_crud: PositionCRUD,
        event_bus_service: RedisEventBusService,
        db_pool: Any,
        trading_session: Optional[TradingSessionConfig] = None,
    ) -> None:
        ContinuousStrategy.__init__(self, strategy_name=strategy_name)
        self.depends_on(event_bus_service)

        self.config = config
        self.position_crud = position_crud
        self._event_bus_service = event_bus_service
        self._listeners: list[Listener] = []
        self._db_pool = db_pool
        self._crud: Optional[DiscoveredBasketCRUD] = None
        self._armed = False
        self._trading_session = trading_session
        self._scheduler: Optional["SchedulerService"] = None
        self._discovery_job_id: Optional[str] = None

        self._baskets: Dict[Tuple[str, ...], DiscoveredBasket] = {}
        self._last_entry_time: Dict[Tuple[str, ...], float] = {}
        self._last_log_time: Dict[str, float] = {}

        self.prices: Dict[str, Optional[float]] = {}
        self._last_tick_per_symbol: Dict[str, datetime] = {}

        logger.info(
            f"BasketStrategyService initialized: {strategy_name} "
            f"z_entry={self.config.zscore_entry}, z_exit={self.config.zscore_exit}, "
            f"z_stop={self.config.zscore_stop}, "
            f"z_stop_headroom={self.config.zscore_stop_min_headroom}, "
            f"z_adverse={self.config.zscore_adverse_expansion}, "
            f"max_positions={self.config.max_positions}"
        )

    @property
    def trading_session(self) -> Optional[TradingSessionConfig]:
        return self._trading_session

    def bind_discovery_job(
        self,
        scheduler: "SchedulerService",
        job_id: str,
    ) -> None:
        """Attach the paired discovery job so arm/disarm pause/resume it."""
        self._scheduler = scheduler
        self._discovery_job_id = job_id

    def validate_signal(self, signal: Signal) -> bool:
        return True

    @property
    def basket_manager(self) -> BasketStrategyService:
        """Backward-compatible alias used by tests and Telegram handlers."""
        return self

    @property
    def db_pool(self) -> Optional[Any]:
        return self._db_pool

    @db_pool.setter
    def db_pool(self, value: Optional[Any]) -> None:
        self._db_pool = value
        self._crud = None

    @property
    def symbols(self) -> Set[str]:
        symbols: Set[str] = set()
        for assets in self._baskets:
            symbols.update(assets)
        return symbols

    @property
    def baskets(self) -> List[DiscoveredBasket]:
        return list(self._baskets.values())

    @property
    def active_baskets(self) -> List[DiscoveredBasket]:
        now = datetime.now(timezone.utc)
        return [b for b in self._baskets.values() if b.expires_at > now]

    # ========================================================================
    # Service lifecycle
    # ========================================================================

    async def should_start(self) -> bool:
        return self._armed

    async def on_start(self) -> None:
        await self.reload_baskets()
        super().start_listening()
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.MARKET_TICK,
                self._on_market_tick_event,
            )
        )
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.POSITION_CLOSED,
                self._on_position_closed_event,
            )
        )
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
        self._mark_running()
        await self._publish_market_symbols()
        logger.info(
            f"BasketStrategyService started for {self.strategy_name}: "
            f"{len(self._baskets)} basket(s)"
        )

    async def on_stop(self) -> None:
        await self._publish_market_symbols(symbols=set())
        for listener in list(self._listeners):
            self._event_bus_service.remove_listener(listener)
        self._listeners.clear()

    async def arm_and_start(self) -> None:
        """Arm the strategy, start listeners, and resume paired discovery."""
        self._armed = True
        await self.start()
        if self._scheduler is not None and self._discovery_job_id is not None:
            self._scheduler.resume_job(self._discovery_job_id)
            logger.info(
                f"BasketStrategyService '{self.strategy_name}': "
                f"resumed discovery job '{self._discovery_job_id}'"
            )

    async def disarm_and_stop(self) -> None:
        """Pause paired discovery, stop listeners, and disarm."""
        if self._scheduler is not None and self._discovery_job_id is not None:
            self._scheduler.pause_job(self._discovery_job_id)
            logger.info(
                f"BasketStrategyService '{self.strategy_name}': "
                f"paused discovery job '{self._discovery_job_id}'"
            )
        await self.stop()
        self._armed = False

    def stop_listening(self) -> None:
        super().stop_listening()
        logger.info("BasketStrategyService stopped listening for tick data")

    # ========================================================================
    # Basket state (loaded from DB)
    # ========================================================================

    def _get_crud(self) -> Optional[DiscoveredBasketCRUD]:
        if self._crud is not None:
            return self._crud
        if self._db_pool is None:
            return None
        self._crud = DiscoveredBasketCRUD(self._db_pool)
        return self._crud

    async def reload_baskets(self) -> None:
        """Load non-expired baskets plus baskets tied to open positions."""
        crud = self._get_crud()
        if crud is None:
            logger.warning(
                f"No db_pool available; keeping in-memory baskets for "
                f"{self.strategy_name}"
            )
            return

        self._baskets.clear()
        for basket in await self._fetch_active_discovered(crud):
            self._install_basket(basket)
        await self._merge_open_position_baskets(crud)
        self._log_loaded_baskets()
        self._sync_symbol_callbacks()
        if self.is_running:
            await self._publish_market_symbols()

    async def _fetch_active_discovered(
        self, crud: DiscoveredBasketCRUD
    ) -> List[DiscoveredBasket]:
        try:
            baskets = await crud.get_active_baskets(strategy_type=self.strategy_name)
        except Exception as exc:
            logger.warning(
                f"Failed to load discovered baskets for " f"{self.strategy_name}: {exc}"
            )
            return []
        return [b for b in baskets if not self._basket_has_excluded_symbol(b)]

    def _basket_has_excluded_symbol(self, basket: DiscoveredBasket) -> bool:
        excluded = {s.upper() for s in self.config.exclude_symbols}
        if not excluded:
            return False
        return any(a.upper() in excluded for a in basket.assets)

    def _install_basket(self, basket: DiscoveredBasket) -> None:
        self._baskets[basket.assets] = basket
        self._init_entry_timing(basket.assets)

    async def _merge_open_position_baskets(self, crud: DiscoveredBasketCRUD) -> None:
        """Attach exit-only baskets for open positions not already tracked."""
        tracked_keys = {basket_assets_key(a) for a in self._baskets}
        for assets, position in (await self._get_active_position_baskets()).items():
            key = basket_assets_key(assets)
            if key in tracked_keys:
                continue
            basket = await self._resolve_position_basket(crud, position, assets)
            if basket is None:
                continue
            self._install_basket(basket)
            tracked_keys.add(key)

    async def _resolve_position_basket(
        self,
        crud: DiscoveredBasketCRUD,
        position: Position,
        assets: Tuple[str, ...],
    ) -> Optional[DiscoveredBasket]:
        """Load a basket for an open position from DB, else synthesize exit-only."""
        basket = await crud.get_basket(self.strategy_name, assets)
        if basket is not None:
            return basket

        basket = self._basket_from_open_position(position, assets)
        if basket is None:
            logger.warning(
                f"{self.strategy_name}: open position {position.id} "
                f"basket {assets} missing from DB and cannot be "
                f"synthesized from metadata; exit tracking skipped"
            )
            return None

        logger.warning(
            f"{self.strategy_name}: synthesized exit-only basket "
            f"{assets} from open position {position.id} "
            f"(discovered_baskets row missing)"
        )
        return basket

    def _log_loaded_baskets(self) -> None:
        baskets_str = (
            ", ".join("/".join(a) for a in self._baskets) if self._baskets else "none"
        )
        logger.info(
            f"{self.strategy_name} loaded {len(self._baskets)} basket(s): "
            f"{baskets_str}"
        )

    @staticmethod
    def _basket_assets_from_position(
        position: Position,
    ) -> Optional[Tuple[str, ...]]:
        """Return basket assets from metadata, else open-leg symbols."""
        basket_assets = position.metadata.get("basket_assets")
        if basket_assets is None:
            basket_assets = [
                leg.symbol
                for leg in position.legs
                if getattr(leg, "status", "OPEN") == "OPEN"
            ]
            if len(basket_assets) < 2:
                return None
        return tuple(basket_assets)

    @staticmethod
    def _basket_from_open_position(
        position: Position,
        assets: Tuple[str, ...],
    ) -> Optional[DiscoveredBasket]:
        """Build an exit-only basket from position metadata when the DB row is gone."""
        meta = position.metadata
        vec = meta.get("cointegrating_vector")
        spread_mean = meta.get("spread_mean")
        spread_std = meta.get("spread_std")
        if vec is None or spread_mean is None or spread_std is None:
            return None
        if len(vec) != len(assets):
            return None
        now = datetime.now(timezone.utc)
        return DiscoveredBasket(
            assets=tuple(assets),
            cointegrating_vector=tuple(float(x) for x in vec),
            spread_mean=float(spread_mean),
            spread_std=float(spread_std),
            half_life_hours=float(meta.get("half_life_hours") or 1.0),
            trace_pvalue=float(meta.get("trace_pvalue") or 1.0),
            correlation=float(meta.get("correlation") or 0.0),
            discovered_at=position.entry_time,
            expires_at=now,
            lookback_days=int(meta.get("lookback_days") or 0),
            auto_selected=False,
        )

    async def _publish_market_symbols(self, *, symbols: set[str] | None = None) -> None:
        """Announce tick symbols for this strategy's MARKET_TICK listener."""
        target = self.symbols if symbols is None else symbols
        await publish_market_symbols_updated(
            self._event_bus_service,
            source=self.strategy_name,
            symbols=target,
        )
        logger.info(
            f"{self.strategy_name} published market symbol demand: "
            f"{sorted(target) if target else 'none'}"
        )

    def add_basket(
        self,
        assets: Tuple[str, ...],
        discovered: Optional[DiscoveredBasket] = None,
        expires_at: Optional[datetime] = None,
    ) -> None:
        """Inject basket state (tests / manual setup)."""
        if discovered is None:
            return
        if expires_at is not None and expires_at != discovered.expires_at:
            discovered = DiscoveredBasket(
                assets=discovered.assets,
                cointegrating_vector=discovered.cointegrating_vector,
                spread_mean=discovered.spread_mean,
                spread_std=discovered.spread_std,
                half_life_hours=discovered.half_life_hours,
                trace_pvalue=discovered.trace_pvalue,
                correlation=discovered.correlation,
                discovered_at=discovered.discovered_at,
                expires_at=expires_at,
                lookback_days=discovered.lookback_days,
                auto_selected=discovered.auto_selected,
            )
        self._baskets[assets] = discovered
        self._init_entry_timing(assets)

    def is_tracked(self, assets: Tuple[str, ...]) -> bool:
        return assets in self._baskets

    def is_active(self, assets: Tuple[str, ...]) -> bool:
        basket = self._baskets.get(assets)
        if basket is None:
            return False
        return basket.expires_at > datetime.now(timezone.utc)

    async def expire_basket(self, assets: Tuple[str, ...]) -> None:
        """Soft-expire a basket in the DB and reload local state."""
        crud = self._get_crud()
        if crud is not None:
            try:
                await crud.invalidate_basket(self.strategy_name, assets)
            except Exception as exc:
                label = "/".join(assets)
                logger.warning(f"Failed to invalidate basket {label} in DB: {exc}")
            await self.reload_baskets()
            return

        basket = self._baskets.get(assets)
        if basket is not None:
            basket.expires_at = datetime.now(timezone.utc)
        self._sync_symbol_callbacks()

    async def cleanup(self) -> List[Tuple[str, ...]]:
        """Reload baskets from the DB (expired rows are pruned by the job)."""
        before = set(self._baskets)
        await self.reload_baskets()
        return sorted(before - set(self._baskets))

    def record_entry(self, assets: Tuple[str, ...]) -> None:
        self._last_entry_time[assets] = time.time()

    def seconds_since_entry(self, assets: Tuple[str, ...]) -> float:
        if assets not in self._last_entry_time:
            return float("inf")
        return time.time() - self._last_entry_time[assets]

    def should_log(self, key: str) -> bool:
        last = self._last_log_time.get(key, 0)
        return time.time() - last >= self.config.log_interval

    def record_log(self, key: str) -> None:
        self._last_log_time[key] = time.time()

    def _init_entry_timing(self, assets: Tuple[str, ...]) -> None:
        if assets not in self._last_entry_time:
            self._last_entry_time[assets] = 0.0

    async def _get_active_position_basket_assets(self) -> set[Tuple[str, ...]]:
        return set((await self._get_active_position_baskets()).keys())

    async def _get_active_position_baskets(self) -> Dict[Tuple[str, ...], Position]:
        """Map open-position basket asset tuples → one representative position."""
        baskets: Dict[Tuple[str, ...], Position] = {}
        seen_keys: set[Tuple[str, ...]] = set()
        try:
            active_positions = await self.position_crud.get_active_positions(
                strategy_type=self.strategy_name
            )
        except Exception as exc:
            logger.warning(
                f"Failed to load active position baskets for "
                f"{self.strategy_name}: {exc}"
            )
            return baskets

        for position in active_positions:
            assets = self._basket_assets_from_position(position)
            if assets is None:
                continue
            key = basket_assets_key(assets)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            # Keep metadata/leg order so it stays aligned with the vector.
            baskets[assets] = position
        return baskets

    def _sync_symbol_callbacks(self) -> None:
        target = self.symbols
        current = set(self.prices.keys())

        logger.info(
            f"BasketStrategyService '{self.strategy_name}' _sync_symbol_callbacks: "
            f"current={sorted(current) if current else 'none'} "
            f"target={sorted(target) if target else 'none'}"
        )

        for symbol in target - current:
            self._register_symbol(symbol)

        for symbol in current - target:
            self._unregister_symbol(symbol)

    def _register_symbol(self, symbol: str) -> None:
        if symbol in self.prices:
            return
        self.prices[symbol] = None
        logger.info(f"Added tick slot for {symbol}")

    def _unregister_symbol(self, symbol: str) -> None:
        if symbol in self.prices:
            self.prices.pop(symbol, None)
        logger.info(f"Removed tick slot for {symbol}")

    # ========================================================================
    # Event bus handlers
    # ========================================================================

    async def _on_market_tick_event(self, payload: dict) -> None:
        if not self.is_running:
            return
        tick = parse_tick_data(payload)
        if tick.symbol in self.prices:
            await self.on_tick(tick)

    async def _on_position_closed_event(self, payload: dict) -> None:
        strategy_type = payload.get("strategy_type")
        if strategy_type and strategy_type != self.strategy_name:
            return
        position = parse_position(payload)
        await self.on_position_closed(position)

    async def _on_baskets_updated_event(self, payload: dict) -> None:
        event = parse_json_data(payload) if "data" in payload else payload
        strategy_name = event.get("strategy_name")
        if strategy_name and strategy_name != self.strategy_name:
            return
        await self.reload_baskets()

    async def _on_baskets_invalidate_event(self, payload: dict) -> None:
        event = parse_json_data(payload) if "data" in payload else payload
        strategy_name = event.get("strategy_name")
        if strategy_name and strategy_name != self.strategy_name:
            return

        invalidated = event.get("invalidated_baskets", []) or []
        for assets in invalidated:
            await self.expire_basket(tuple(assets))

    async def _on_symbols_untradeable_event(self, payload: dict) -> None:
        symbols = set(payload.get("symbols", []))
        if not symbols:
            return
        for assets in list(self._baskets):
            if any(symbol in symbols for symbol in assets):
                await self.expire_basket(assets)

    async def on_position_closed(self, position: Position) -> None:
        reason = position.metadata.get("reason")
        triggered_by = position.metadata.get("triggered_by")
        risk_close = (
            triggered_by == "position_monitor" and reason in INVALIDATING_CLOSE_REASONS
        )
        if risk_close:
            assets = position.metadata.get("basket_assets")
            if assets:
                await self.expire_basket(tuple(assets))
        else:
            await self.reload_baskets()

        if risk_close:
            await self._publish_trading_unlock()

    async def _publish_trading_unlock(self) -> None:
        await get_bus().publish(
            EventType.TRADING_UNLOCK,
            {"strategy": self.strategy_name},
        )
        logger.info(f"Published trading:unlock for {self.strategy_name}")

    # ========================================================================
    # Tick processing
    # ========================================================================

    async def on_tick(self, tick: TickData) -> None:
        try:
            if tick.symbol not in self.prices:
                self._log_throttled(
                    "market", f"Skipping tick for {tick.symbol}: not in prices"
                )
                return

            self._last_tick_per_symbol[tick.symbol] = datetime.now(timezone.utc)
            self.prices[tick.symbol] = float(tick.price)

            for basket in self.baskets:
                if tick.symbol in basket.assets:
                    if self._has_sufficient_data(basket.assets):
                        await self.process_basket(basket)
                    else:
                        self._log_throttled(
                            "market",
                            f"Skipping basket {basket.assets} due to insufficient data",
                        )
        except Exception as e:
            logger.error(
                f"Error processing tick for {tick.symbol}: {e}",
                exc_info=True,
            )
            raise

    async def process(self) -> Optional[Signal]:
        for basket in self.baskets:
            if self._has_sufficient_data(basket.assets):
                await self.process_basket(basket)
        return None

    async def process_basket(self, basket: DiscoveredBasket) -> None:
        if not self.is_running:
            return

        try:
            prices = self._get_current_prices(basket.assets)
            log_prices = np.log(prices)

            w = np.array(basket.cointegrating_vector)
            spread = float(w @ log_prices)

            if basket.spread_std <= 0:
                self._log_throttled(
                    "entry_eval",
                    f"Skipping basket {basket.assets} due to non-positive "
                    f"spread_std={basket.spread_std}",
                )
                return
            z = (spread - basket.spread_mean) / basket.spread_std

            active_positions = await self.position_crud.get_active_positions(
                strategy_type=self.strategy_name
            )
            if self.can_close_positions:
                await self._manage_exits(z, basket, active_positions)

            session_open = is_session_open(cfg=self._trading_session)
            if (
                self.can_open_positions
                and session_open
                and self.is_active(basket.assets)
            ):
                if len(active_positions) >= self.config.max_positions:
                    self._log_throttled(
                        "entry_eval",
                        f"Entry skip: {len(active_positions)} active "
                        f">= max_positions={self.config.max_positions} (global)",
                    )
                    return
                n_active = len(
                    [
                        p
                        for p in active_positions
                        if assets_match(
                            p.metadata.get("basket_assets") or (),
                            basket.assets,
                        )
                    ]
                )
                await self._manage_entries(z, basket, prices, n_active)
            elif self.can_open_positions and not session_open:
                self._log_throttled(
                    "entry_eval",
                    f"Entry skip: market session closed for {basket.assets}",
                )

        except Exception as e:
            logger.error(
                f"Error in process_basket for {basket.assets}: {e}",
                exc_info=True,
            )
            raise

    def _has_sufficient_data(self, assets: Tuple[str, ...]) -> bool:
        for asset in assets:
            if self.prices.get(asset) is None:
                return False
        return True

    def _get_current_prices(self, assets: Tuple[str, ...]) -> np.ndarray:
        prices = []
        for asset in assets:
            price = self.prices[asset]
            if price is None or price <= 0:
                raise ValueError(f"Invalid price for {asset}: {price}")
            prices.append(price)
        return np.array(prices)

    async def _manage_entries(
        self,
        z: float,
        basket: DiscoveredBasket,
        prices: np.ndarray,
        n_active: int,
    ) -> None:
        if abs(z) <= self.config.zscore_entry:
            self._log_throttled(
                "entry_eval",
                f"Entry skip: z={z:.4f} within entry threshold "
                f"[-{self.config.zscore_entry}, {self.config.zscore_entry}]",
            )
            return

        if self.config.zscore_stop is not None and abs(z) >= self.config.zscore_stop:
            self._log_throttled(
                "entry_eval",
                f"Entry skip: z={z:.4f} already past zscore_stop="
                f"{self.config.zscore_stop} — relationship likely broken",
            )
            return

        min_headroom = self.config.zscore_stop_min_headroom
        if (
            self.config.zscore_stop is not None
            and min_headroom is not None
            and (self.config.zscore_stop - abs(z)) < min_headroom
        ):
            headroom = self.config.zscore_stop - abs(z)
            self._log_throttled(
                "entry_eval",
                f"Entry skip: z={z:.4f} headroom={headroom:.4f} < "
                f"zscore_stop_min_headroom={min_headroom} "
                f"(stop={self.config.zscore_stop})",
            )
            return

        if n_active >= self.config.max_positions_per_basket:
            self._log_throttled(
                "entry_eval",
                f"Entry skip: {n_active} active on {basket.assets} "
                f">= max_positions_per_basket={self.config.max_positions_per_basket}",
            )
            return

        since_entry = self.seconds_since_entry(basket.assets)
        if since_entry < self.config.backoff_entry_sec:
            self._log_throttled(
                "entry_eval",
                f"Entry skip: {since_entry:.0f}s since last entry on "
                f"{basket.assets} < backoff_entry_sec={self.config.backoff_entry_sec}",
            )
            return

        if not self._is_profitable(z, basket):
            self._log_throttled(
                "entry_eval",
                f"Entry eval: z={z:.4f}, "
                f"expected profit below commission + margin — skipping",
            )
            return

        await self._open_position(z, basket, prices)

    def _should_zscore_stop(self, position: Position, z: float) -> bool:
        """True when live z hits the absolute cap or adverse expansion from entry."""
        if self.config.zscore_stop is not None and abs(z) >= self.config.zscore_stop:
            return True

        expansion = self.config.zscore_adverse_expansion
        if expansion is None:
            return False

        z_entry_raw = position.metadata.get("z_score_at_entry")
        if z_entry_raw is None:
            return False

        z_entry = float(z_entry_raw)
        if z_entry > 0 and z > z_entry:
            return (z - z_entry) >= expansion
        if z_entry < 0 and z < z_entry:
            return (z_entry - z) >= expansion
        return False

    def _is_profitable(self, z: float, basket: DiscoveredBasket) -> bool:
        z_change = abs(z) - self.config.zscore_exit
        expected_spread_change = z_change * basket.spread_std

        w = np.array(basket.cointegrating_vector)
        total_abs_w = float(np.sum(np.abs(w)))
        expected_profit_pct = (
            expected_spread_change / total_abs_w if total_abs_w > 0 else 0.0
        )

        total_commission_pct = 2 * self.config.commission_rate
        min_required = total_commission_pct + self.config.min_profit_margin_pct

        profitable = expected_profit_pct > min_required

        self._log_throttled(
            "entry_eval",
            f"Entry eval: z={z:.4f}, exp_profit={expected_profit_pct * 100:.4f}%, "
            f"min_req={min_required * 100:.4f}%, profitable={profitable}",
        )

        return profitable

    async def _open_position(
        self,
        z: float,
        basket: DiscoveredBasket,
        prices: np.ndarray,
    ) -> None:
        w = np.array(basket.cointegrating_vector)
        direction = -1 if z > 0 else 1
        total_abs_w = float(np.sum(np.abs(w)))

        legs: List[TradeLeg] = []
        for i, asset in enumerate(basket.assets):
            weight = abs(w[i])
            if weight < 1e-6:
                continue

            legs.append(
                TradeLeg(
                    symbol=asset,
                    side="BUY" if (direction * w[i] > 0) else "SELL",
                    ratio=weight / total_abs_w,
                    price=float(prices[i]),
                )
            )

        if not legs:
            logger.warning(f"No valid legs for basket {basket.assets}; skipping")
            return

        stop_loss_pct = (
            self.config.stop_loss_spread_multiplier * basket.spread_std / total_abs_w
            if total_abs_w > 0
            else None
        )
        if stop_loss_pct is not None and self.config.max_stop_loss_pct is not None:
            stop_loss_pct = min(stop_loss_pct, self.config.max_stop_loss_pct)
        max_holding_period = int(
            basket.half_life_hours * self.config.half_life_multiplier * 3600
        )

        signal = Signal(
            id=str(uuid4()),
            strategy=self.strategy_name,
            signal_type="OPEN",
            legs=legs,
            confidence=min(1.0, abs(z) / (2.0 * self.config.zscore_entry)),
            metadata={
                "reason": "COINTEGRATION_MEAN_REVERSION",
                "basket_assets": list(basket.assets),
                "cointegrating_vector": list(w),
                "z_score_at_entry": z,
                "spread_mean": basket.spread_mean,
                "spread_std": basket.spread_std,
                "n_legs": len(legs),
                "stop_loss_pct": stop_loss_pct,
                "max_holding_period": max_holding_period,
            },
        )

        await get_bus().publish(
            EventType.TRADE_SIGNAL,
            {"data": signal.model_dump_json()},
        )

        self.record_entry(basket.assets)

        logger.info(
            f"Opened basket position {signal.id}: {len(legs)} legs, "
            f"assets={basket.assets}, z={z:.4f}, "
            f"confidence={signal.confidence:.2f}"
        )

    async def _manage_exits(
        self,
        z: float,
        basket: DiscoveredBasket,
        active_positions: List[Position],
    ) -> None:
        for position in active_positions:
            pos_assets = position.metadata.get("basket_assets")
            if pos_assets is None or not assets_match(pos_assets, basket.assets):
                continue

            if abs(z) < self.config.zscore_exit:
                await self._close_position(position, PositionCloseReason.MEAN_REVERSION)
            elif self._should_zscore_stop(position, z):
                await self._close_position(position, PositionCloseReason.ZSCORE_STOP)

    async def _close_position(
        self,
        position: Position,
        reason: str | PositionCloseReason = "UNKNOWN",
    ) -> None:
        reason_value = (
            reason.value if isinstance(reason, PositionCloseReason) else reason
        )
        legs = [
            TradeLeg(
                id=leg.id,
                symbol=leg.symbol,
                side="SELL" if leg.side == "LONG" else "BUY",
                quantity=leg.quantity,
                price=leg.current_price or leg.entry_price,
            )
            for leg in position.legs
        ]

        signal = Signal(
            id=position.id,
            strategy=self.strategy_name,
            signal_type="CLOSE",
            legs=legs,
            confidence=1.0,
            metadata={
                "reason": reason_value,
            },
        )

        await get_bus().publish(
            EventType.TRADE_SIGNAL,
            {"data": signal.model_dump_json()},
        )

        logger.info(
            f"Closed basket position {position.id}: "
            f"{len(position.legs)} legs, reason={reason_value}"
        )
        if reason_value == PositionCloseReason.ZSCORE_STOP:
            assets = self._basket_assets_from_position(position)
            if assets:
                await self.expire_basket(assets)

    def get_metrics(self) -> Dict:
        last_tick_per_symbol = {
            asset: (
                self._last_tick_per_symbol[asset].isoformat()
                if asset in self._last_tick_per_symbol
                else None
            )
            for asset in self.prices
        }

        now = datetime.now(timezone.utc)
        session_open = is_session_open(now=now, cfg=self._trading_session)
        next_open = next_session_open(now=now, cfg=self._trading_session)
        entries_blocked_reason: Optional[str] = None
        if self.can_open_positions and not session_open:
            entries_blocked_reason = "market_hours"
        return {
            "strategy": self.strategy_name,
            "service_state": self.state.name,
            "running_mode": self.running_mode,
            "running_mode_label": running_mode_label(self.running_mode),
            "is_running": self.is_running,
            "session_open": session_open,
            "entries_blocked_reason": entries_blocked_reason,
            "next_session_open": (
                next_open.isoformat() if next_open is not None else None
            ),
            "total_baskets": len(self._baskets),
            "basket_assets": [list(a) for a in self._baskets],
            "active_baskets": len(self._baskets),
            "active_basket_assets": [
                list(a) for a, b in self._baskets.items() if b.expires_at > now
            ],
            "expired_basket_assets": [
                list(a) for a, b in self._baskets.items() if b.expires_at <= now
            ],
            "basket_expiry": {
                "/".join(assets): basket.expires_at.isoformat()
                for assets, basket in self._baskets.items()
            },
            "last_tick_per_symbol": last_tick_per_symbol,
        }

    def _log_throttled(self, key: str, message: str) -> None:
        if self.should_log(key):
            logger.info(message)
            self.record_log(key)


__all__ = ["BasketStrategyConfig", "BasketStrategyService"]
