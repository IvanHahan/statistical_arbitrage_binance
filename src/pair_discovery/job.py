"""Pair discovery job.

Encapsulates the auto-discovery loop: DB gate → universe resolution →
data fetch → CPU analysis (process pool) → result publishing.

The job is **decoupled from the strategy** (T-026; ADR-009):

- The "should I run?" decision is a single async DB query against
  :class:`DiscoveredPairCRUD` (``get_active_pairs(strategy_name)``).
  If the DB has any active pairs for the strategy, the job skips;
  otherwise it runs discovery and publishes ``pairs:updated`` +
  ``discovery:completed`` events.
- The strategy's keep/obsolete/lazy-delete policy lives in
  :meth:`PairsStrategy.update_pairs` (it consumes the
  ``pairs:updated`` event and decides which old pairs to obsolete).
  The job does not reach into strategy internals.

Per ADR-008 § Decision 3, the job is a **singleton** — one instance
per runner, registered with the unified :class:`src.scheduler.Scheduler`.
The runner is the only point that injects dependencies at startup
(ADR-008 § Decision 5); the manual ``/discover_pairs`` Telegram command
triggers the *singleton* via :meth:`src.scheduler.scheduler.Scheduler.run_job_now`
rather than constructing a fresh job (T-028).
"""

import asyncio
import json
from concurrent.futures import ProcessPoolExecutor
from typing import Dict, List, Optional

from src.data_operations.discovered_pairs import DiscoveredPairCRUD
from src.infra.db import DatabasePool
from src.infra.exchange import BinanceClient
from src.pair_discovery.engine import (
    DiscoveryConfig,
    PairDiscoveryEngine,
    analyze_pairs_sync,
    get_top_symbols_by_volume,
)
from src.pair_discovery.models import DiscoveredPair
from src.scheduler.base import BaseJob
from src.streams.publisher import BasePublisher
from src.utils.alerts import publish_alert
from src.utils.logging import logger


class PairDiscoveryJob(BaseJob):
    """Encapsulates the auto-discovery loop (T-026; ADR-009).

    The job is self-contained: DB gate → universe → data fetch
    → CPU analysis (process pool) → result publishing. It is
    **decoupled from the strategy** (the singleton holds no
    ``BaseStrategy`` reference; ``set_strategy`` /
    ``clear_strategy`` are gone). The strategy's keep/obsolete
    decision lives in :meth:`PairsStrategy.update_pairs` on the
    ``pairs:updated`` event.

    Scheduled by :class:`src.scheduler.Scheduler` and executed as an
    async background task.
    """

    @property
    def job_id(self) -> str:
        return "pair_discovery"

    def __init__(
        self,
        strategy_name: str = "pairs_strategy",
        exchange_client: Optional[BinanceClient] = None,
        publisher: Optional[BasePublisher] = None,
        db_pool: Optional[DatabasePool] = None,
        process_pool: Optional[ProcessPoolExecutor] = None,
        crud: Optional[DiscoveredPairCRUD] = None,
        fallback_symbols: Optional[List[str]] = None,
        discovery_config: Optional[DiscoveryConfig] = None,
    ):
        super().__init__()
        self.strategy_name = strategy_name
        self.exchange_client = exchange_client
        self.publisher = publisher
        self.db_pool = db_pool
        self.process_pool = process_pool
        self.crud = crud
        self.fallback_symbols = fallback_symbols or []
        self.discovery_config = discovery_config or DiscoveryConfig()

        # Scheduler-facing state (read by Scheduler.start at
        # registration time via the ``@property`` overrides below).
        # ADR-008 D5: Scheduler is the only writer to AsyncIOScheduler;
        # these are the interface values.
        self._interval_sec = float(self.discovery_config.check_interval_sec)
        # Disabled by default: the runner resumes/schedules the job when
        # pairs_strategy starts and pauses it when the strategy stops.
        # The job still gates on DB active pairs inside _should_run().
        self._enabled = False

        self._lock = asyncio.Lock()

    @property
    def interval_sec(self) -> float:
        """The APScheduler ``seconds=`` value (ADR-008 D1 contract).

        Read from ``DiscoveryConfig.check_interval_sec`` at construction.
        """
        return self._interval_sec

    @property
    def enabled(self) -> bool:
        """Runner-controlled scheduling gate.

        Starts ``False`` so the job is not registered with the
        Scheduler at runner startup. The runner sets it to ``True``
        when ``pairs_strategy`` starts and ``False`` when it stops.
        The DB gate in ``_should_run`` decides per-tick whether to do
        actual discovery work.
        """
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = bool(value)

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Execute the full discovery loop (the ``BaseJob`` contract).

        No-op when ``_should_run()`` returns ``False`` (active pairs
        exist in the DB, or another run is in progress, or a transient
        DB error occurred during the gate). On success, runs the
        engine, persists the results, and publishes the events.
        """
        if self._lock.locked():
            logger.info(
                f"PairDiscoveryJob for '{self.strategy_name}' already running; skipping"
            )
            return
        if not await self._should_run():
            return

        async with self._lock:
            # After ``_should_run()`` returns True the deps are
            # guaranteed set. The assertions are belt-and-braces for
            # the type checker; they never fire in practice.
            assert self.publisher is not None
            assert self.exchange_client is not None
            assert self.db_pool is not None
            assert self.process_pool is not None
            assert self.crud is not None
            logger.info(f"PairDiscoveryJob starting for '{self.strategy_name}'")
            await publish_alert(
                self.publisher,
                f"🔍 Pair Discovery Started\n\n"
                f"Strategy: {self.strategy_name}\n"
                f"Scanning universe for cointegrated pairs...",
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
        if len(universe) < 2:
            logger.warning(f"Universe too small for '{self.strategy_name}'")
            return

        config = self.discovery_config
        engine = PairDiscoveryEngine(self.exchange_client, config)

        # 1. Fetch data (I/O-bound, async)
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
        if len(available) < 2:
            logger.warning("Not enough symbols with data")
            return

        # 2. CPU-bound analysis on process pool
        prices_dict = {sym: prices_df[sym].dropna().tolist() for sym in available}
        loop = asyncio.get_running_loop()
        try:
            raw_results = await loop.run_in_executor(
                self.process_pool,
                analyze_pairs_sync,
                prices_dict,
                available,
                lookback_days,
                config,
            )
        except Exception as e:
            logger.error(f"Discovery analysis failed: {e}", exc_info=True)
            return

        if not raw_results:
            logger.warning(f"No valid pairs found for '{self.strategy_name}'")
            return

        # 3. Select and publish results (back in event loop)
        for dp_dict in raw_results[: config.max_pairs]:
            dp_dict["auto_selected"] = True

        await self.publish_results(raw_results[: config.max_pairs])

    # ------------------------------------------------------------------
    # Policy
    # ------------------------------------------------------------------

    async def _should_run(self) -> bool:
        """Decide whether the discovery loop should run.

        The decision is a single async DB query against the
        ``discovered_pairs`` table (ADR-009 D1). The job does NOT
        reach into the strategy's internal pair state — that is a
        strategy-side concern (the keep/obsolete policy lives in
        :meth:`PairsStrategy.update_pairs` on the ``pairs:updated``
        event).

        Returns ``True`` iff the DB has no active pairs for the
        configured strategy. CRUD errors are swallowed and logged
        (return ``False``) so a transient DB blip does not crash
        the scheduler tick; the next tick (within
        ``check_interval_sec``) will retry.
        """
        if self.crud is None:
            if self.db_pool is None:
                logger.warning(
                    f"PairDiscoveryJob for '{self.strategy_name}': "
                    f"no CRUD/db_pool; cannot gate"
                )
                return False
            self.crud = DiscoveredPairCRUD(self.db_pool)
        try:
            active = await self.crud.get_active_pairs(
                strategy_type=self.strategy_name
            )
        except Exception as exc:
            logger.warning(
                f"PairDiscoveryJob for '{self.strategy_name}': "
                f"DB gate failed: {exc}"
            )
            return False
        return not active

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
            k = (
                int(match.group())
                if match
                else self.discovery_config.universe_top_k
            )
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
        """Persist + publish pair update and discovery completion events.

        Used by the scheduled auto-discovery flow. The manual
        ``/discover_pairs`` Telegram command (T-028) triggers the
        singleton via ``Scheduler.run_job_now``; this method is
        intentionally not part of the public manual flow.

        Events are published ONLY after successful DB persistence.
        Publishing before persistence causes a split-brain where the
        strategy knows about the pair but the symbol set (derived from
        DB state) is out of sync.
        """
        assert self.db_pool is not None
        assert self.publisher is not None
        if self.crud is None:
            self.crud = DiscoveredPairCRUD(self.db_pool)
        try:
            discovered_pairs = [DiscoveredPair.from_dict(dp) for dp in selected]
            await self.crud.save_pairs(self.strategy_name, discovered_pairs)
        except Exception as e:
            logger.error(f"Failed to persist discovered pairs: {e}")
            raise

        await self.publisher.publish(
            "pairs:updated",
            {
                "data": json.dumps(
                    {
                        "strategy_name": self.strategy_name,
                        "pairs": selected,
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

        pairs_str = ", ".join([f"{dp['pair'][0]}/{dp['pair'][1]}" for dp in selected])
        logger.info(f"Strategy '{self.strategy_name}' updated with pairs: {pairs_str}")

        await publish_alert(
            self.publisher,
            f"🔍 Pair Discovery Completed\n\n"
            f"Strategy: {self.strategy_name}\n"
            f"Pairs found: {len(selected)}\n"
            f"{pairs_str}",
            level="info",
        )
