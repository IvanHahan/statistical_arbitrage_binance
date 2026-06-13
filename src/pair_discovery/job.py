"""Pair discovery job.

Encapsulates the entire pair discovery flow:
policy check → universe resolution → data fetch
→ CPU analysis (process pool) → result publishing.
"""

import asyncio
import json
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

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
from src.strategies.base_strategy import BaseStrategy
from src.utils.alerts import publish_alert
from src.utils.logging import logger


class PairDiscoveryJob(BaseJob):
    """Encapsulates the entire pair discovery flow.

    The job is self-contained: policy check → universe → data fetch
    → CPU analysis (process pool) → result publishing.
    Scheduled by :class:`src.scheduler.Scheduler` and executed as an
    async background task.

    Per ADR-008 § Decision 3, this is a **singleton** — one instance
    per runner, with the active strategy bound at runtime via
    :meth:`set_strategy` (and unbound via :meth:`clear_strategy`).
    The runner calls these from ``start_strategy("pairs_strategy")``
    and ``pause_strategy("pairs_strategy")`` respectively. ``run()``
    is a no-op when no strategy is bound.
    """

    @property
    def job_id(self) -> str:
        return "pair_discovery"

    def __init__(
        self,
        strategy_name: str = "pairs_strategy",
        strategy: Optional[BaseStrategy] = None,
        exchange_client: Optional[BinanceClient] = None,
        publisher: Optional[BasePublisher] = None,
        db_pool: Optional[DatabasePool] = None,
        process_pool: Optional[ProcessPoolExecutor] = None,
        fallback_symbols: Optional[List[str]] = None,
        discovery_config: Optional[DiscoveryConfig] = None,
    ):
        super().__init__()
        self.strategy_name = strategy_name
        self.exchange_client = exchange_client
        self.publisher = publisher
        self.db_pool = db_pool
        self.process_pool = process_pool
        self.fallback_symbols = fallback_symbols or []
        self.discovery_config = discovery_config or DiscoveryConfig()

        # Late-bound strategy (ADR-008 D3). May be None between
        # ``pause_strategy`` and the next ``start_strategy`` call.
        self._strategy: Optional[BaseStrategy] = None
        if strategy is not None:
            self.set_strategy(strategy)

        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Late-bound strategy (ADR-008 D3)
    # ------------------------------------------------------------------

    def set_strategy(self, strategy: BaseStrategy) -> None:
        """Bind *strategy* as the active discovery target.

        Refreshes the per-strategy config (``pair_source``,
        ``lookback_days``) on the spot. Called by the runner's
        ``start_strategy("pairs_strategy")``.
        """
        self._strategy = strategy
        self.pair_source = strategy.config.pair_source  # type: ignore[attr-defined]
        self.lookback_days = self.pair_source.lookback_days
        self.max_pairs = self.discovery_config.max_pairs

    def clear_strategy(self) -> None:
        """Unbind the active strategy. ``run()`` is a no-op after this.

        Called by the runner's ``pause_strategy("pairs_strategy")``.
        """
        self._strategy = None
        self.pair_source = None

    @property
    def strategy(self) -> Optional[BaseStrategy]:
        """Read-only access to the bound strategy (tests + diagnostics)."""
        return self._strategy

    @property
    def interval_sec(self) -> float:
        """Read the discovery interval from the bound strategy's config.

        Falls back to 900 s (15 min, the original ADR-003 default)
        when no strategy is bound.
        """
        if self._strategy is None or self.pair_source is None:
            return 900.0
        return float(getattr(self.pair_source, "check_interval_sec", 900.0))

    @property
    def enabled(self) -> bool:
        """Always ``True``.

        The job is registered with the unified ``Scheduler`` at
        runner-startup time, when no strategy is bound yet. Registration
        cannot be deferred to ``set_strategy`` time (the scheduler's
        ``start()`` is one-shot — see ADR-008 § Decision 2). The actual
        gating lives in :meth:`run` (``self._strategy is None`` → no-op)
        and :meth:`_should_run` (skip if the bound strategy is not
        auto-select). Both paths are correct under the late-binding
        contract of ADR-008 § Decision 3.
        """
        return True

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Execute the full discovery job (the ``BaseJob`` contract).

        No-op when no strategy is bound. Skips if another run is
        already in progress or the policy says no.
        """
        if self._strategy is None:
            logger.debug(
                f"PairDiscoveryJob for '{self.strategy_name}': no strategy bound; skipping"
            )
            return
        if self._lock.locked():
            logger.info(
                f"PairDiscoveryJob for '{self.strategy_name}' already running; skipping"
            )
            return
        if not self._should_run():
            return

        async with self._lock:
            # After ``_should_run()`` returns True the deps are
            # guaranteed set (``set_strategy`` refreshed them).
            # The assertions are belt-and-braces for the type
            # checker; they never fire in practice.
            assert self.publisher is not None
            assert self.exchange_client is not None
            assert self.db_pool is not None
            assert self.process_pool is not None
            assert self.pair_source is not None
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
        try:
            prices_df = await engine._fetch_historical_data(
                universe, self.lookback_days
            )
        except Exception as e:
            logger.error(f"Data fetch failed: {e}")
            return

        if prices_df.empty:
            logger.warning(f"No price data for '{self.strategy_name}'")
            return

        available = [s for s in universe if s in prices_df.columns]
        if len(available) < 2:
            logger.warning(f"Not enough symbols with data")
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
                self.lookback_days,
                config,
            )
        except Exception as e:
            logger.error(f"Discovery analysis failed: {e}", exc_info=True)
            return

        if not raw_results:
            logger.warning(f"No valid pairs found for '{self.strategy_name}'")
            return

        # 3. Select and publish results (back in event loop)
        for dp_dict in raw_results[: self.max_pairs]:
            dp_dict["auto_selected"] = True

        await self.publish_results(raw_results[: self.max_pairs])

    # ------------------------------------------------------------------
    # Policy
    # ------------------------------------------------------------------

    def _should_run(self) -> bool:
        """Check if discovery should run based on pair status.

        Reads from ``self._strategy`` (the late-bound reference; see
        ADR-008 D3). The runner binds the strategy on
        ``start_strategy("pairs_strategy")``.

        Returns ``False`` when:
          - no strategy is bound (the singleton has been cleared by
            ``pause_strategy``),
          - the bound strategy's ``pair_source.auto_select`` is False
            (this is the per-strategy opt-in, the only place the
            "per-strategy" notion survives under the singleton
            design — ADR-008 § Decision 3),
          - the strategy has at least one ACTIVE pair (no point
            re-discovering when live pairs exist).
        """
        if self._strategy is None or self.pair_source is None:
            return False
        if not bool(getattr(self.pair_source, "auto_select", False)):
            return False
        if not hasattr(self._strategy, "_pairs") or not self._strategy._pairs:
            return True

        # Ensure expired pairs are transitioned before deciding.
        cleanup = getattr(self._strategy, "_cleanup_expired_pairs", None)
        if cleanup is not None:
            cleanup()

        # Run only when there are no ACTIVE pairs (all are obsolete or empty)
        return not any(
            state.status == "active"
            for state in self._strategy._pairs.values()  # type: ignore[attr-defined]
        )

    # ------------------------------------------------------------------
    # Universe resolution
    # ------------------------------------------------------------------

    async def _resolve_universe(self) -> list[str]:
        universe_config = self.pair_source.universe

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
                else getattr(self.pair_source, "universe_top_k", 20)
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
        """Publish pair update and discovery completion events.

        Used by both the scheduled auto-discovery flow and manual
        selection flows (e.g. Telegram ``/discover_pairs``).

        Events are published ONLY after successful DB persistence.
        Publishing before persistence causes a split-brain where the
        strategy knows about the pair but the symbol set (derived from
        DB state) is out of sync.
        """
        assert self.db_pool is not None
        assert self.publisher is not None
        crud = DiscoveredPairCRUD(self.db_pool)
        try:
            discovered_pairs = [DiscoveredPair.from_dict(dp) for dp in selected]
            await crud.save_pairs(self.strategy_name, discovered_pairs)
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
