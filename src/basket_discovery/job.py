"""Basket discovery job (ADR-016).

Mirrors :class:`src.pair_discovery.job.PairDiscoveryJob` — a
``BaseJob`` singleton (ADR-008 D3) that gates on the DB
(``discovered_basket_crud.get_active_baskets``), fetches historical
data, runs Johansen analysis on a ``ProcessPoolExecutor``, and
publishes ``baskets:updated``.  The strategy owns persistence
(``crud.save_baskets``); the job is read-only (ADR-009 D1/D2 mirrored).
"""

import asyncio
import json
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from src.basket_discovery.engine import (
    BasketDiscoveryConfig,
    BasketDiscoveryEngine,
    analyze_baskets_sync,
)
from src.data_operations.discovered_baskets import DiscoveredBasketCRUD
from src.infra.db import DatabasePool
from src.infra.exchange import BinanceClient
from src.pair_discovery.engine import get_top_symbols_by_volume
from src.position_manager.base import BasePositionManager
from src.scheduler.base import BaseJob
from src.streams.publisher import BasePublisher
from src.utils.alerts import publish_alert
from src.utils.logging import logger


class BasketDiscoveryJob(BaseJob):
    """Encapsulates the basket auto-discovery loop (ADR-016).

    Decoupled from the strategy (mirrors ADR-009 D1/D2 for baskets):
    the "should I run?" decision is a single async DB query against
    :class:`DiscoveredBasketCRUD`.  The strategy owns the
    ``discovered_baskets`` table writes.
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
        strategy_name: str = "basket_strategy",
        exchange_client: Optional[BinanceClient] = None,
        publisher: Optional[BasePublisher] = None,
        db_pool: Optional[DatabasePool] = None,
        process_pool: Optional[ProcessPoolExecutor] = None,
        crud: Optional[DiscoveredBasketCRUD] = None,
        fallback_symbols: Optional[List[str]] = None,
        discovery_config: Optional[BasketDiscoveryConfig] = None,
        position_manager: Optional[BasePositionManager] = None,
    ):
        super().__init__()
        self.strategy_name = strategy_name
        self.exchange_client = exchange_client
        self.publisher = publisher
        self.db_pool = db_pool
        self.process_pool = process_pool
        self.crud = crud
        self.fallback_symbols = fallback_symbols or []
        self.discovery_config = discovery_config or BasketDiscoveryConfig()
        self.position_manager = position_manager

        self._interval_sec = float(self.discovery_config.check_interval_sec)
        self._enabled = False

        self._lock = asyncio.Lock()

    @property
    def interval_sec(self) -> float:
        return self._interval_sec

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = bool(value)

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
        if not await self._should_run():
            return

        async with self._lock:
            assert self.publisher is not None
            assert self.exchange_client is not None
            assert self.db_pool is not None
            assert self.process_pool is not None
            assert self.crud is not None
            logger.info(f"BasketDiscoveryJob starting for '{self.strategy_name}'")
            await publish_alert(
                self.publisher,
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
        assert self.process_pool is not None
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
        loop = asyncio.get_running_loop()
        try:
            raw_results = await loop.run_in_executor(
                self.process_pool,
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

        await self.publish_results(raw_results[: config.max_baskets])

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

    async def _get_active_and_total_counts(
        self,
    ) -> tuple[list, int]:
        """Return (active baskets list, total basket count)."""
        assert self.crud is not None  # guarded by _ensure_crud
        active = await self.crud.get_active_baskets(
            strategy_type=self.strategy_name
        )
        total = await self.crud.get_basket_count(
            strategy_type=self.strategy_name,
        )
        return active, total

    async def _recent_positions_exist(self) -> bool:
        """Return True if a position was opened in the last 5 hours."""
        if self.position_manager is None:
            return False
        try:
            positions = await self.position_manager.get_positions(
                strategy_type=self.strategy_name,
                lookback_days=1,
            )
        except Exception as exc:
            logger.warning(
                f"BasketDiscoveryJob for '{self.strategy_name}': "
                f"position query failed: {exc}"
            )
            return False

        last_entry = max(
            (p.entry_time for p in positions), default=None
        )
        if last_entry is None:
            return False
        return (datetime.now(timezone.utc) - last_entry) < timedelta(hours=5)

    async def _should_run(self) -> bool:
        """Decide whether the discovery loop should run.

        Runs when fewer than a third of baskets are non-expired AND
        no new positions have been opened in the last 5 hours.
        """
        if not await self._ensure_crud():
            return False

        try:
            active, total = await self._get_active_and_total_counts()
        except Exception as exc:
            logger.warning(
                f"BasketDiscoveryJob for '{self.strategy_name}': "
                f"DB gate failed: {exc}"
            )
            return False

        if total == 0:
            return True
        if len(active) >= total / 3:
            return False
        if await self._recent_positions_exist():
            return False

        return True

    # ------------------------------------------------------------------
    # Universe resolution
    # ------------------------------------------------------------------

    async def _resolve_universe(self) -> list[str]:
        universe_config = self.discovery_config.universe

        if isinstance(universe_config, list):
            return universe_config

        if isinstance(universe_config, str) and universe_config.lower().startswith(
            "top"
        ):
            import re

            match = re.search(r"\d+", universe_config)
            k = int(match.group()) if match else self.discovery_config.universe_top_k
            assert self.exchange_client is not None
            try:
                symbols = await get_top_symbols_by_volume(self.exchange_client, k=k)
                if symbols:
                    return symbols
            except Exception as e:
                logger.warning(f"Volume-based top-{k} failed: {e}; falling back")

        return self.fallback_symbols

    # ------------------------------------------------------------------
    # Result publishing
    # ------------------------------------------------------------------

    async def publish_results(self, selected: List[Dict]) -> None:
        """Publish basket update and discovery completion events."""
        assert self.publisher is not None

        await self.publisher.publish(
            "baskets:updated",
            {
                "data": json.dumps(
                    {
                        "strategy_name": self.strategy_name,
                        "baskets": selected,
                    },
                    default=str,
                )
            },
        )
        await self.publisher.publish(
            "discovery:completed",
            {
                "data": json.dumps(
                    {"strategy_names": [self.strategy_name]},
                    default=str,
                )
            },
        )

        baskets_str = ", ".join([" / ".join(b["assets"]) for b in selected])
        logger.info(
            f"Strategy '{self.strategy_name}' updated with baskets: {baskets_str}"
        )

        await publish_alert(
            self.publisher,
            f"🔍 Basket Discovery Completed\n\n"
            f"Strategy: {self.strategy_name}\n"
            f"Baskets found: {len(selected)}\n"
            f"{baskets_str}",
            level="info",
        )
