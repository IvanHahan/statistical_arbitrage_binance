"""Pair discovery job.

Encapsulates the entire pair discovery flow:
policy check → universe resolution → data fetch
→ CPU analysis (process pool) → result publishing.
"""

import asyncio
import json
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List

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
from src.streams.publisher import BasePublisher
from src.utils.logging import logger


class PairDiscoveryJob:
    """Encapsulates the entire pair discovery flow.

    The job is self-contained: policy check → universe → data fetch
    → CPU analysis (process pool) → result publishing.
    Scheduled by APScheduler and executed as an async background task.
    """

    def __init__(
        self,
        strategy_name: str,
        strategy,
        exchange_client: BinanceClient,
        publisher: BasePublisher,
        db_pool: DatabasePool,
        process_pool: ProcessPoolExecutor,
        fallback_symbols: List[str],
        discovery_config: DiscoveryConfig = None,
    ):
        self.strategy_name = strategy_name
        self.strategy = strategy
        self.exchange_client = exchange_client
        self.publisher = publisher
        self.db_pool = db_pool
        self.process_pool = process_pool
        self.fallback_symbols = fallback_symbols
        self.discovery_config = discovery_config or DiscoveryConfig()

        self.pair_source = strategy.config.pair_source
        self.lookback_days = self.pair_source.lookback_days
        self.max_pairs = self.discovery_config.max_pairs

        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Execute the full discovery job.

        Skips if another run is already in progress or the policy says no.
        """
        if self._lock.locked():
            logger.info(
                f"PairDiscoveryJob for '{self.strategy_name}' already running; skipping"
            )
            return

        if not self._should_run():
            return

        async with self._lock:
            logger.info(f"PairDiscoveryJob starting for '{self.strategy_name}'")
            await self._notify_telegram(
                f"🔍 Pair Discovery Started\n\n"
                f"Strategy: {self.strategy_name}\n"
                f"Scanning universe for cointegrated pairs..."
            )

            await self._run_discovery()

    # ------------------------------------------------------------------
    # Core discovery flow
    # ------------------------------------------------------------------

    async def _run_discovery(self) -> None:
        """Fetch data, analyze, and publish results."""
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
        """Check if discovery should run based on pair status."""
        if not hasattr(self.strategy, "_pairs") or not self.strategy._pairs:
            return True

        # Ensure expired pairs are transitioned before deciding.
        cleanup = getattr(self.strategy, "_cleanup_expired_pairs", None)
        if cleanup is not None:
            cleanup()

        # Run only when there are no ACTIVE pairs (all are obsolete or empty)
        return not any(
            state.status == "active" for state in self.strategy._pairs.values()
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

        await self._notify_telegram(
            f"🔍 Pair Discovery Completed\n\n"
            f"Strategy: {self.strategy_name}\n"
            f"Pairs found: {len(selected)}\n"
            f"{pairs_str}"
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _notify_telegram(self, msg: str) -> None:
        """Send a message via the Telegram bot, swallowing errors gracefully."""
        try:
            from src.telegram_bot.bot import trading_bot

            await trading_bot.bot.send_message(
                chat_id=trading_bot.config.chat_id,
                text=msg,
            )
        except Exception:
            logger.debug("Failed to send Telegram notification")
