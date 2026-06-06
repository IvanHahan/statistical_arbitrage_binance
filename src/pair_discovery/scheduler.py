"""Discovery scheduling for auto-select pair strategies.

Encapsulates the lifecycle of ``PairDiscoveryJob`` instances:
scheduling, immediate triggering, and cleanup.
"""

import asyncio
from concurrent.futures import ProcessPoolExecutor
from typing import Dict, List

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from src.data_operations.discovered_pairs import DiscoveredPairCRUD
from src.infra.db import DatabasePool
from src.infra.exchange import BinanceClient
from src.pair_discovery.job import PairDiscoveryJob
from src.pair_discovery.models import DiscoveryConfig
from src.streams.publisher import BasePublisher
from src.utils.logging import logger


def _is_auto_select(strategy) -> bool:
    """Return True if the strategy has auto-select pair discovery enabled."""
    return (
        hasattr(strategy, "config")
        and hasattr(strategy.config, "pair_source")
        and strategy.config.pair_source.auto_select
    )


class DiscoveryScheduler:
    """Manages PairDiscoveryJob scheduling for auto-select strategies."""

    def __init__(
        self,
        scheduler: AsyncIOScheduler,
        db_pool: DatabasePool,
        publisher: BasePublisher,
        exchange_client: BinanceClient,
        process_pool: ProcessPoolExecutor,
        fallback_symbols: List[str],
        discovery_config: "DiscoveryConfig" = None,
    ):
        self._scheduler = scheduler
        self._db_pool = db_pool
        self._publisher = publisher
        self._exchange_client = exchange_client
        self._process_pool = process_pool
        self._fallback_symbols = fallback_symbols
        self._discovery_config = discovery_config
        self._jobs: Dict[str, PairDiscoveryJob] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def start(self, name: str, strategy) -> None:
        """Schedule discovery job for *name*; trigger immediate run if no pairs."""
        if not _is_auto_select(strategy):
            return

        job = self._create_and_schedule_job(name, strategy)
        self._jobs[name] = job

        crud = DiscoveredPairCRUD(self._db_pool)
        try:
            active_pairs = await crud.get_active_pairs(strategy_type=name)
            if not active_pairs:
                logger.info(
                    f"No active pairs for '{name}'; triggering immediate discovery"
                )
                asyncio.create_task(job.run())
        except Exception as e:
            logger.warning(f"Failed to check active pairs for '{name}': {e}")

    def stop(self, name: str) -> None:
        """Remove scheduled discovery job for *name*."""
        if name not in self._jobs:
            return
        try:
            self._scheduler.remove_job(f"discovery:{name}")
            logger.info(f"Removed PairDiscoveryJob for '{name}'")
        except Exception:
            pass
        self._jobs.pop(name, None)

    def stop_all(self) -> None:
        """Remove all scheduled discovery jobs."""
        for name in list(self._jobs.keys()):
            self.stop(name)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _create_and_schedule_job(self, name: str, strategy) -> PairDiscoveryJob:
        """Create a PairDiscoveryJob and add it to the APScheduler."""
        interval = getattr(strategy.config.pair_source, "check_interval_sec", 900.0)
        job = PairDiscoveryJob(
            strategy_name=name,
            strategy=strategy,
            exchange_client=self._exchange_client,
            publisher=self._publisher,
            db_pool=self._db_pool,
            process_pool=self._process_pool,
            fallback_symbols=self._fallback_symbols,
            discovery_config=self._discovery_config,
        )
        self._scheduler.add_job(
            job.run,
            trigger="interval",
            seconds=interval,
            id=f"discovery:{name}",
            replace_existing=True,
        )
        logger.info(f"Scheduled PairDiscoveryJob for '{name}' every {interval}s")
        return job
