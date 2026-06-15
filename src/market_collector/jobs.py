"""Scheduled jobs owned by the market collector (T-025; see ADR-008).

The :class:`MarketCollectorRestartJob` is the canonical "add a new
job" example referenced by ADR-008 § Decision 4. The pre-T-025 code
scheduled ``MarketDataCollector.restart`` via an inline
``apscheduler.add_job(...)`` call in ``Runner._schedule()``; that
call is replaced by registering this job with the unified
:class:`src.scheduler.Scheduler`.
"""

from __future__ import annotations

import logging

from src.market_collector.collector import MarketDataCollector
from src.monitoring.metrics import market_data_ticks_received
from src.scheduler.base import BaseJob
from src.streams.publisher import BasePublisher

logger = logging.getLogger(__name__)


class MarketCollectorRestartJob(BaseJob):
    """Periodically calls :meth:`MarketDataCollector.restart`.

    The restart rediscovers the active symbol set (positions +
    strategies) and resubscribes the WebSocket only when the set
    changes. See ``MarketDataCollector.restart`` for the full
    contract. ADR-008 § Decision 4 makes this the canonical
    "add a new scheduled job" example — the only thing the runner
    learns about the job is its ``job_id`` and ``interval_sec``.

    Attributes:
        job_id: ``"market_collector_restart"`` (used as the
            :class:`apscheduler.schedulers.asyncio.AsyncIOScheduler`
            job id; see ADR-008 § Decision 1).
        interval_sec: read from
            ``config.market_collector.rediscover_interval_sec``.
    """

    @property
    def job_id(self) -> str:
        return "market_collector_restart"

    def __init__(
        self,
        collector: MarketDataCollector,
        interval_sec: float,
    ) -> None:
        super().__init__()
        self._collector = collector
        self._interval_sec = float(interval_sec)

    @property
    def interval_sec(self) -> float:
        return self._interval_sec

    async def run(self) -> None:
        """Run one restart tick. Delegates to ``MarketDataCollector.restart``."""
        try:
            await self._collector.restart()
        except Exception as exc:  # noqa: BLE001
            # Restart failures are transient (Redis blip, WS reconnect
            # storm). Log and let the next tick retry. The collector
            # itself handles its own reconnect loop on the WS side;
            # we just want the scheduled discovery to keep going.
            logger.warning(
                "MarketCollectorRestartJob.run: restart failed: %s", exc
            )


class TickerHeartbeatJob(BaseJob):
    """Periodically re-publishes the collector's cached ticks (T-029).

    The collector's reactive WS path updates an in-memory
    ``_last_known_tick`` cache on every inbound ``bookTicker`` message.
    Binance's ``bookTicker`` stream is delta-only — it fires only when
    the best bid or ask changes — so quiet low-liquidity pairs (e.g.
    ACTUSDT, KMNOUSDT) can go 20+ minutes between messages. Downstream
    consumers that need a steady heartbeat (dashboards, last-N-second
    aggregators) would otherwise see a 20-minute gap with no signal.

    This job reads the cache every ``interval_sec`` and re-publishes
    each entry to the same ``market_data:{sym}`` and ``market_data:all``
    streams that the reactive path uses. Last-price semantics: never
    computes an average; never fabricates a price. Symbols never
    reactively updated since the last collector restart are skipped
    (their cache entry is absent).

    The job is independently pausable via
    :meth:`src.scheduler.Scheduler.pause_job` — useful for backtests
    or for silencing the heartbeat during a WS outage.
    """

    @property
    def job_id(self) -> str:
        return "ticker_heartbeat"

    def __init__(
        self,
        collector: MarketDataCollector,
        publisher: BasePublisher,
        stream_prefix: str,
        interval_sec: float,
    ) -> None:
        super().__init__()
        self._collector = collector
        self._publisher = publisher
        self._stream_prefix = stream_prefix
        self._interval_sec = float(interval_sec)

    @property
    def interval_sec(self) -> float:
        return self._interval_sec

    async def run(self) -> None:
        """Re-publish one heartbeat message per cached symbol."""
        try:
            cache = self._collector.get_all_last_known_ticks()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "TickerHeartbeatJob.run: cache read failed: %s", exc
            )
            return

        if not cache:
            return

        for symbol, tick in cache.items():
            payload = {"data": tick.model_dump_json()}
            try:
                await self._publisher.publish(
                    f"{self._stream_prefix}:{tick.symbol}", payload
                )
                await self._publisher.publish(
                    f"{self._stream_prefix}:all", payload
                )
            except Exception as exc:  # noqa: BLE001
                # One bad symbol must not stop the rest of the
                # heartbeat. Log and continue.
                logger.warning(
                    "TickerHeartbeatJob.run: publish failed for %s: %s",
                    symbol,
                    exc,
                )
                continue

            try:
                market_data_ticks_received.labels(symbol=symbol).inc()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "TickerHeartbeatJob.run: metric increment failed "
                    "for %s: %s",
                    symbol,
                    exc,
                )
