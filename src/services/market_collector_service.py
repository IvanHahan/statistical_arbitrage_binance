"""Market collector as a long-lived :class:`Service`."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel

from src.domain import TickData
from src.infra.exchange.base import BaseExchangeClient
from src.services.market_data_feed import MarketDataFeed
from src.services.event_bus import EventType
from src.services.event_bus.in_memory import Listener
from src.services.event_bus.market_symbols import MarketSymbolsUpdatedEvent
from src.services.event_bus.service import RedisEventBusService
from src.services.service import Service, make_service_state
from src.utils.logging import logger

SERVICE_ID = "market_collector"

CollectorState = make_service_state(
    "CollectorState",
    "RUNNING_STANDBY",
    "RUNNING_COLLECTING",
    running=None,
)

_COLLECTOR_STATE_LABELS: dict[str, str] = {
    CollectorState.RUNNING_STANDBY.name: "Standby",
    CollectorState.RUNNING_COLLECTING.name: "Collecting",
}


def collector_state_label(state: str) -> str:
    """Human-readable label for a collector lifecycle state."""
    return _COLLECTOR_STATE_LABELS.get(state, state.replace("_", " ").title())


@dataclass
class CollectorMetrics:
    """Metrics for collector health and performance."""

    last_update_timestamp: Optional[datetime] = None
    last_update_ms: int = 0
    connection_state: str = "disconnected"
    uptime_seconds: float = 0.0


class MarketCollectorConfig(BaseModel):
    stream_prefix: str = "market_data"
    rediscover_interval_sec: int = 300
    publish_unified_stream: bool = True
    prefetch_tickers_on_start: bool = True


class MarketCollectorService(Service):
    """Collects real-time market data for symbols demanded via the event bus.

    While active, the service is in one of two running states:

    - ``RUNNING_STANDBY`` — waiting for symbol demand, no WebSocket feed.
    - ``RUNNING_COLLECTING`` — subscribed and publishing ticks.

    Symbol demand arrives via :data:`EventType.MARKET_SYMBOLS_UPDATED`.
    The collector keeps a per-``source`` registry and unions all
    submitted symbol sets when (re)starting the WebSocket feed.
    """

    State = CollectorState
    _running_states = frozenset(
        {
            CollectorState.RUNNING_STANDBY,
            CollectorState.RUNNING_COLLECTING,
        }
    )

    def __init__(
        self,
        config: MarketCollectorConfig,
        *,
        event_bus_service: RedisEventBusService,
        exchange_feed: MarketDataFeed,
        exchange_client: BaseExchangeClient,
    ) -> None:
        super().__init__(service_id=SERVICE_ID, name="Market Collector")
        self.depends_on(event_bus_service)
        self._config = config
        self._event_bus_service = event_bus_service
        self._exchange_feed = exchange_feed
        self._exchange_client = exchange_client

        self.symbols: list[str] = []
        self.metrics = CollectorMetrics()
        self._ws_task: asyncio.Task | None = None
        self._listeners: list[Listener] = []
        self._symbol_demands: dict[str, set[str]] = {}
        self._last_tick_per_symbol: dict[str, datetime] = {}
        self._last_known_tick: dict[str, TickData] = {}

        logger.info("MarketCollectorService initialized")

    @property
    def is_collecting(self) -> bool:
        """``True`` when the WebSocket feed is active."""
        return self._state == self.State.RUNNING_COLLECTING

    async def on_start(self) -> None:
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.MARKET_SYMBOLS_UPDATED,
                self._on_market_symbols_updated,
            )
        )
        await self.restart()
        if not self.is_collecting:
            self._mark_running_standby()

    async def on_stop(self) -> None:
        for listener in list(self._listeners):
            self._event_bus_service.remove_listener(listener)
        self._listeners.clear()
        await self.stop_collection()

    def collect_required_symbols(self) -> set[str]:
        """Union symbol demands submitted by every registered source."""
        symbols: set[str] = set()
        for source_symbols in self._symbol_demands.values():
            symbols |= source_symbols
        return symbols

    async def restart(self) -> None:
        """Reload the union of all submitted symbol demands and restart if changed."""
        new_symbols = sorted(self.collect_required_symbols())
        current_symbols = sorted(self.symbols)

        logger.info(
            f"MarketCollectorService.restart: current={current_symbols or 'none'} "
            f"new={new_symbols or 'none'} "
            f"changed={new_symbols != current_symbols}"
        )

        if new_symbols != current_symbols:
            logger.info(
                f"Symbol restart: {current_symbols or 'none'} → "
                f"{new_symbols or 'none'}"
            )
            await self.update_symbols(new_symbols)
        else:
            logger.debug("Symbol restart: no change")

        self.evict_stale_cache_symbols(set(new_symbols))

    async def _on_market_symbols_updated(self, payload: dict) -> None:
        event = MarketSymbolsUpdatedEvent.from_payload(payload)
        if not event.source:
            logger.warning("Ignoring MARKET_SYMBOLS_UPDATED with empty source")
            return

        if event.symbols:
            self._symbol_demands[event.source] = set(event.symbols)
        else:
            self._symbol_demands.pop(event.source, None)

        logger.info(
            "MarketCollectorService symbol demand updated: "
            f"source={event.source} "
            f"symbols={sorted(event.symbols) if event.symbols else 'none'}"
        )
        await self.restart()

    async def start_collection(self) -> None:
        """Start the WebSocket subscription for the current symbol set."""
        if self.is_collecting:
            logger.warning("Market collector already collecting")
            return

        if not self.symbols:
            logger.info(
                "MarketCollectorService has no symbol demand; staying in standby"
            )
            return

        self.metrics.connection_state = "connecting"
        logger.info(
            f"MarketCollectorService starting collection: symbols={self.symbols} "
            f"count={len(self.symbols)}"
        )

        if self._config.prefetch_tickers_on_start:
            try:
                count = await asyncio.wait_for(
                    self.prefetch_last_tickers(), timeout=5.0
                )
                logger.info(
                    f"MarketCollectorService pre-fetched {count}/"
                    f"{len(self.symbols)} bookTicker(s) into cache"
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "Pre-fetch timed out after 5s; starting WS with empty cache"
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    f"Pre-fetch failed: {exc}; starting WS with empty cache"
                )

        await self._publish_initial_ticks(self.symbols)

        logger.info(f"Starting data collection for {len(self.symbols)} symbols")

        self._ws_task = asyncio.create_task(
            self._exchange_feed.watch_ticker(
                self.symbols, callback=self._on_ticker_update
            )
        )
        self._mark_running_collecting()

    async def stop_collection(self) -> None:
        """Stop the WebSocket subscription."""
        logger.info(
            f"MarketCollectorService stopping collection: "
            f"collecting={self.is_collecting} symbols={self.symbols}"
        )
        await self._exchange_feed.close()
        self.metrics.connection_state = "disconnected"

        if self._ws_task:
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
            self._ws_task = None

        if self.is_running:
            self._mark_running_standby()

    def evict_stale_cache_symbols(self, active: set[str]) -> None:
        stale = [s for s in self._last_known_tick if s not in active]
        if not stale:
            return
        for symbol in stale:
            self._last_known_tick.pop(symbol, None)
            self._last_tick_per_symbol.pop(symbol, None)
        logger.info(f"Evicted {len(stale)} stale cache symbol(s): {stale}")

    async def update_symbols(self, symbols: list[str]) -> None:
        added = set(symbols) - set(self.symbols)
        removed = set(self.symbols) - set(symbols)

        logger.info(
            f"MarketCollectorService.update_symbols: "
            f"added={sorted(added) if added else 'none'} "
            f"removed={sorted(removed) if removed else 'none'} "
            f"total={len(symbols)}"
        )

        if self.is_collecting:
            await self.stop_collection()
            await asyncio.sleep(0.5)

        self.symbols = symbols
        logger.info(f"Updated symbols to: {symbols}")
        await self.start_collection()

        if added or removed:
            logger.info(
                f"Symbol set updated: +{len(added)} / -{len(removed)}. "
                f"Total: {len(self.symbols)}"
            )

    def add_symbols(self, symbols: list[str]) -> None:
        logger.info(f"MarketCollectorService.add_symbols: {symbols}")
        new_symbols = list(set(self.symbols + symbols))
        asyncio.create_task(self.update_symbols(new_symbols))

    def remove_symbols(self, symbols: list[str]) -> None:
        logger.info(f"MarketCollectorService.remove_symbols: {symbols}")
        remaining = [s for s in self.symbols if s not in symbols]
        asyncio.create_task(self.update_symbols(remaining))

    def _mark_running_standby(self) -> None:
        self._state = self.State.RUNNING_STANDBY
        if self._started_at is None:
            self._started_at = datetime.now(UTC)

    def _mark_running_collecting(self) -> None:
        self._state = self.State.RUNNING_COLLECTING
        if self._started_at is None:
            self._started_at = datetime.now(UTC)

    async def _publish_tick(self, tick: TickData) -> None:
        await self._event_bus_service.publish(
            EventType.MARKET_TICK,
            {"data": tick.model_dump_json()},
        )

    async def _publish_initial_ticks(self, symbols: list[str]) -> None:
        if not symbols:
            return
        published = 0
        for symbol in symbols:
            tick = self._last_known_tick.get(symbol)
            if tick is None:
                continue
            try:
                await self._publish_tick(tick)
                published += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    f"Failed to publish initial tick for {symbol}: {exc}"
                )
        if published:
            logger.info(
                f"Published initial tick(s) for {published}/{len(symbols)} symbol(s)"
            )

    async def _on_ticker_update(self, symbol: str, tick: TickData) -> None:
        try:
            now = datetime.now(timezone.utc)
            self.metrics.last_update_timestamp = now
            self._last_tick_per_symbol[symbol] = now
            self.metrics.connection_state = "connected"

            await self._publish_tick(tick)
            self._last_known_tick[symbol] = tick

        except Exception as exc:  # noqa: BLE001
            logger.error(f"Error processing ticker update: {exc}", exc_info=True)

    def get_last_known_tick(self, symbol: str) -> TickData | None:
        return self._last_known_tick.get(symbol)

    def get_all_last_known_ticks(self) -> dict[str, TickData]:
        return dict(self._last_known_tick)

    async def prefetch_last_tickers(self) -> int:
        if not self.symbols:
            return 0

        try:
            entries = await self._exchange_client.fetch_book_tickers()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"prefetch_last_tickers: fetch failed: {exc}")
            entries = []

        cached = self._cache_prefetch_entries(entries)
        if cached == 0 and entries == [] and self.symbols:
            cached = await self._prefetch_book_tickers_per_symbol()
        return cached

    async def _prefetch_book_tickers_per_symbol(self) -> int:
        """IBKR has no bulk bookTicker REST — snapshot each subscribed root."""
        fetch_one = getattr(self._exchange_client, "fetch_book_ticker", None)
        if not callable(fetch_one):
            return 0

        cached = 0
        for symbol in self.symbols:
            try:
                entry = await fetch_one(symbol)
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    f"prefetch_last_tickers: snapshot failed for {symbol}: {exc}"
                )
                continue
            if self._cache_prefetch_entry(symbol, entry):
                cached += 1
        return cached

    def _cache_prefetch_entries(self, entries: list[dict]) -> int:
        if not entries:
            return 0

        by_symbol = {
            str(entry.get("symbol", "")).upper(): entry
            for entry in entries
            if entry.get("symbol")
        }

        cached = 0
        for symbol in self.symbols:
            entry = by_symbol.get(symbol.upper())
            if entry is None:
                continue
            if self._cache_prefetch_entry(symbol, entry):
                cached += 1
        return cached

    def _cache_prefetch_entry(self, symbol: str, entry: dict) -> bool:
        try:
            bid = float(entry.get("bid_price", 0))
            ask = float(entry.get("ask_price", 0))
            bid_qty = float(entry.get("bid_qty", 0))
            ask_qty = float(entry.get("ask_qty", 0))
            timestamp_ms = int(entry.get("time", 0))
        except (TypeError, ValueError) as exc:
            logger.warning(
                f"prefetch_last_tickers: bad payload for {symbol}: {exc}"
            )
            return False

        if bid <= 0 and ask <= 0:
            return False

        tick = TickData(
            symbol=symbol,
            timestamp=timestamp_ms
            or int(datetime.now(timezone.utc).timestamp() * 1000),
            price=(bid + ask) / 2 if bid and ask else max(bid, ask),
            volume=bid_qty + ask_qty,
            bid=bid,
            ask=ask,
            bid_volume=bid_qty,
            ask_volume=ask_qty,
        )
        self._last_known_tick[symbol] = tick
        return True

    def get_metrics(self) -> dict:
        if self.metrics.last_update_timestamp:
            now = datetime.now(timezone.utc)
            delta = now - self.metrics.last_update_timestamp
            self.metrics.last_update_ms = int(delta.total_seconds() * 1000)

        last_tick_per_symbol = {
            sym: (
                self._last_tick_per_symbol[sym].isoformat()
                if sym in self._last_tick_per_symbol
                else None
            )
            for sym in self.symbols
        }

        return {
            "state": self._state.name,
            "running": self.is_running,
            "collecting": self.is_collecting,
            "symbols": self.symbols,
            "connection_state": self.metrics.connection_state,
            "uptime_seconds": self.metrics.uptime_seconds,
            "last_update_ms": self.metrics.last_update_ms,
            "last_tick_per_symbol": last_tick_per_symbol,
        }

    @staticmethod
    async def _cancel_task(task: asyncio.Task[Any] | None) -> None:
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


__all__ = [
    "SERVICE_ID",
    "CollectorState",
    "MarketCollectorConfig",
    "MarketCollectorService",
    "collector_state_label",
]
