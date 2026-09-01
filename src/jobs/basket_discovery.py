"""Basket discovery job (ADR-016).

A ``BaseJob`` (ADR-008 D3) that gates first on its paired strategy
being running, then on the DB
(``discovered_basket_crud.get_active_baskets``), fetches historical
data, runs Johansen analysis via
:meth:`SchedulerService.run_in_process_pool`, persists results to
PostgreSQL, prunes expired rows with no open positions, and publishes
``baskets:updated`` so strategies reload from the DB.
One job per basket strategy instance (ADR-017 D3).
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, List, Optional, Tuple

from src.basket_discovery.engine import (
    BasketDiscoveryConfig,
    BasketDiscoveryEngine,
    analyze_baskets_sync,
    get_top_symbols_by_volume,
)
from src.basket_discovery.models import DiscoveredBasket
from src.data_operations.discovered_baskets import DiscoveredBasketCRUD, assets_match
from src.data_operations.positions import PositionCRUD
from src.domain import Position
from src.infra.db import DatabasePool
from src.infra.exchange.base import BaseExchangeClient
from src.jobs.base import BaseJob, JobState
from src.services.event_bus import EventType, get_bus
from src.utils.alerts import publish_alert
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.services.scheduler_service import SchedulerService
    from src.strategies.base_strategy import BaseStrategy


class BasketDiscoveryJob(BaseJob):
    """Encapsulates the basket auto-discovery loop (ADR-016).

    The job owns ``discovered_baskets`` persistence: it upserts new
    discoveries, deletes expired rows that have no open positions, and
    notifies strategies via ``baskets:updated``.

    Holds a reference to its paired basket strategy and refuses to run
    while that strategy is not running. CPU-bound Johansen analysis is
    delegated to :class:`~src.services.scheduler_service.SchedulerService`
    (pool owner per ADR-008).
    """

    @property
    def job_id(self) -> str:
        # ADR-017 D3: unique per strategy name so multiple basket
        # strategies (one per basket size) each get their own
        # APScheduler job. The ``Scheduler`` dedupes by ``job_id``
        # (ADR-008), so a single hardcoded id would collapse all
        # basket instances into one. Supersedes ADR-016 § D6's
        # singleton statement.
        return f"basket_discovery:{self.strategy_name}"

    def __init__(
        self,
        strategy: Optional["BaseStrategy"] = None,
        strategy_name: str = "basket_strategy",
        exchange_client: Optional[BaseExchangeClient] = None,
        db_pool: Optional[DatabasePool] = None,
        scheduler: Optional["SchedulerService"] = None,
        crud: Optional[DiscoveredBasketCRUD] = None,
        fallback_symbols: Optional[List[str]] = None,
        discovery_config: Optional[BasketDiscoveryConfig] = None,
        position_crud: Optional[PositionCRUD] = None,
    ):
        super().__init__()
        self.strategy = strategy
        self.strategy_name = (
            strategy.strategy_name if strategy is not None else strategy_name
        )
        self.exchange_client = exchange_client
        self.db_pool = db_pool
        self.scheduler = scheduler
        self.crud = crud
        self.fallback_symbols = fallback_symbols or []
        self.discovery_config = discovery_config or BasketDiscoveryConfig()
        self.position_crud = position_crud

        self._interval_sec = float(self.discovery_config.check_interval_sec)

        self._lock = asyncio.Lock()

    @property
    def interval_sec(self) -> float:
        return self._interval_sec

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Execute the full discovery loop (the BaseJob contract)."""
        if self._lock.locked():
            logger.info(
                f"BasketDiscoveryJob for '{self.strategy_name}' "
                f"already running; skipping"
            )
            return

        async with self._lock:
            assert self.exchange_client is not None
            assert self.db_pool is not None
            assert self.crud is not None
            assert self.scheduler is not None
            logger.info(f"BasketDiscoveryJob starting for '{self.strategy_name}'")
            await publish_alert(
                f"🔍 Basket Discovery Started\n\n"
                f"Strategy: {self.strategy_name}\n"
                f"Scanning universe for cointegrated baskets "
                f"(k={self.discovery_config.basket_size})...",
                level="info",
            )
            await self._run_discovery()

    # ------------------------------------------------------------------
    # Core discovery flow
    # ------------------------------------------------------------------

    async def _run_discovery(self) -> None:
        """Fetch data, analyze, and publish results."""
        assert self.exchange_client is not None
        assert self.scheduler is not None
        universe = await self._resolve_universe()
        if len(universe) < self.discovery_config.basket_size:
            logger.warning(f"Universe too small for '{self.strategy_name}'")
            return

        config = self.discovery_config
        engine = BasketDiscoveryEngine(self.exchange_client, config)

        lookback_days = config.lookback_days
        try:
            prices_df = await engine._fetch_historical_data(universe, lookback_days)
        except Exception as e:
            logger.error(f"Data fetch failed: {e}")
            return

        if prices_df.empty:
            logger.warning(f"No price data for '{self.strategy_name}'")
            return

        available = [s for s in universe if s in prices_df.columns]
        if len(available) < config.basket_size:
            logger.warning("Not enough symbols with data for basket analysis")
            return

        prices_dict = {sym: prices_df[sym].dropna().tolist() for sym in available}
        try:
            raw_results = await self.scheduler.run_in_process_pool(
                analyze_baskets_sync,
                prices_dict,
                available,
                lookback_days,
                config,
            )
        except Exception as e:
            logger.error(f"Basket discovery analysis failed: {e}", exc_info=True)
            return

        if not raw_results:
            logger.warning(f"No valid baskets found for '{self.strategy_name}'")
            return

        for dp_dict in raw_results[: config.max_baskets]:
            dp_dict["auto_selected"] = True

        discovered = [
            DiscoveredBasket.from_dict(dp_dict)
            for dp_dict in raw_results[: config.max_baskets]
        ]
        await self.crud.upsert_baskets(self.strategy_name, discovered)
        await self._delete_expired_without_positions()
        await self.publish_results(discovered)

    # ------------------------------------------------------------------
    # Policy
    # ------------------------------------------------------------------

    async def _ensure_crud(self) -> bool:
        """Lazy-init the CRUD; return False if unavailable."""
        if self.crud is not None:
            return True
        if self.db_pool is None:
            logger.warning(
                f"BasketDiscoveryJob for '{self.strategy_name}': "
                f"no CRUD/db_pool; cannot gate"
            )
            return False
        self.crud = DiscoveredBasketCRUD(self.db_pool)
        return True

    async def should_run(self) -> bool:
        """Run only when the strategy is running and has no active baskets.

        ``max_baskets`` still caps how many results a single discovery run
        persists; it is not a fill target. Once any active baskets exist,
        wait until they all expire / are invalidated before rediscovering.
        """
        return await self.skip_state() is None

    async def skip_state(self) -> JobState | None:
        """Skip with a reason-specific state, or ``None`` to discover."""
        if self.strategy is None or not self.strategy.is_running:
            return JobState.BLOCKED_STRATEGY

        if not await self._ensure_crud():
            return JobState.BLOCKED

        try:
            assert self.crud is not None
            await self._expire_excluded_baskets()
            active = await self.crud.get_active_baskets(
                strategy_type=self.strategy_name
            )
        except Exception as exc:
            logger.warning(
                f"BasketDiscoveryJob for '{self.strategy_name}': DB gate failed: {exc}"
            )
            return JobState.BLOCKED

        # Do not top up toward max_baskets. Rediscover only when the book
        # is empty (all expired / invalidated). Cap still applies on upsert.
        if active:
            return JobState.BLOCKED_ACTIVE

        return None

    async def _expire_excluded_baskets(self) -> int:
        """Soft-expire active baskets that contain configured exclude symbols.

        Lets discovery refill after a denylist change without waiting for
        natural expiry (otherwise BLOCKED_ACTIVE keeps the toxic set forever).
        """
        assert self.crud is not None
        excluded = {s.upper() for s in (self.discovery_config.exclude_symbols or [])}
        if not excluded:
            return 0

        active = await self.crud.get_active_baskets(strategy_type=self.strategy_name)
        expired = 0
        for basket in active:
            if any(a.upper() in excluded for a in basket.assets):
                expired += await self.crud.invalidate_basket(
                    self.strategy_name, basket.assets
                )
        if expired:
            logger.info(
                f"Expired {expired} excluded-symbol basket(s) for "
                f"'{self.strategy_name}' (exclude={sorted(excluded)})"
            )
        return expired

    # ------------------------------------------------------------------
    # Universe resolution
    # ------------------------------------------------------------------

    async def _resolve_universe(self) -> list[str]:
        universe_config = self.discovery_config.universe

        if isinstance(universe_config, list):
            symbols = list(universe_config)
        elif isinstance(universe_config, str) and universe_config.lower().startswith(
            "top"
        ):
            import re

            match = re.search(r"\d+", universe_config)
            k = int(match.group()) if match else self.discovery_config.universe_top_k
            assert self.exchange_client is not None
            try:
                symbols = await get_top_symbols_by_volume(self.exchange_client, k=k)
                if not symbols:
                    symbols = list(self.fallback_symbols)
            except Exception as e:
                logger.warning(f"Volume-based top-{k} failed: {e}; falling back")
                symbols = list(self.fallback_symbols)
        else:
            symbols = list(self.fallback_symbols)

        excluded = {
            s.upper() for s in (self.discovery_config.exclude_symbols or [])
        }
        if not excluded:
            return symbols

        filtered = [s for s in symbols if s.upper() not in excluded]
        dropped = len(symbols) - len(filtered)
        if dropped:
            logger.info(
                f"Universe exclude for '{self.strategy_name}': "
                f"dropped {dropped} symbol(s) {sorted(excluded)}"
            )
        return filtered

    async def _delete_expired_without_positions(self) -> int:
        """Hard-delete expired baskets that have no open positions."""
        assert self.crud is not None
        expired = await self.crud.get_expired_baskets(
            strategy_type=self.strategy_name
        )
        deleted = 0
        for basket in expired:
            if await self._basket_has_active_positions(basket.assets):
                continue
            deleted += await self.crud.delete_basket(
                self.strategy_name, basket.assets
            )
        if deleted:
            logger.info(
                f"Deleted {deleted} expired basket(s) with no open positions "
                f"for '{self.strategy_name}'"
            )
        return deleted

    async def _basket_has_active_positions(
        self, assets: Tuple[str, ...]
    ) -> bool:
        if self.position_crud is None:
            return False
        try:
            active = await self.position_crud.get_active_positions(
                strategy_type=self.strategy_name
            )
        except Exception as exc:
            logger.warning(
                f"BasketDiscoveryJob for '{self.strategy_name}': "
                f"position query failed: {exc}"
            )
            return False
        return any(self._position_matches_basket(p, assets) for p in active)

    @staticmethod
    def _position_matches_basket(
        position: Position, assets: Tuple[str, ...]
    ) -> bool:
        pos_assets = position.metadata.get("basket_assets")
        if pos_assets is None:
            return False
        return assets_match(pos_assets, assets)

    # ------------------------------------------------------------------
    # Result publishing
    # ------------------------------------------------------------------

    async def publish_results(self, selected: List[DiscoveredBasket]) -> None:
        """Notify strategies to reload baskets from the DB."""
        await get_bus().publish(
            EventType.BASKETS_UPDATED,
            {
                "data": json.dumps(
                    {"strategy_name": self.strategy_name},
                    default=str,
                )
            },
        )
        await get_bus().publish(
            EventType.DISCOVERY_COMPLETED,
            {
                "data": json.dumps(
                    {"strategy_names": [self.strategy_name]},
                    default=str,
                )
            },
        )

        baskets_str = ", ".join([" / ".join(b.assets) for b in selected])
        logger.info(
            f"Strategy '{self.strategy_name}' updated with baskets: {baskets_str}"
        )

        await publish_alert(
            f"🔍 Basket Discovery Completed\n\n"
            f"Strategy: {self.strategy_name}\n"
            f"Baskets found: {len(selected)}\n"
            f"{baskets_str}",
            level="info",
        )
