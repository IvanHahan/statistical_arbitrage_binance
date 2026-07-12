"""Market collector as a long-lived :class:`Service`."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel

from src.domain import TickData
from src.infra.exchange import BinanceClient, BinanceWebSocketClient
from src.market_collector.data_model import CollectorMetrics
from src.services.event_bus import EventType
from src.services.event_bus.service import RedisEventBusService
from src.services.service import Service
from src.utils.logging import logger

SERVICE_ID = "market_collector"


class MarketCollectorConfig(BaseModel):
    stream_prefix: str = "market_data"
    rediscover_interval_sec: int = 300
    publish_unified_stream: bool = True
    prefetch_tickers_on_start: bool = True


class MarketCollectorService(Service):
    """Collects real-time market data for a configured symbol list.

    Publishes ticks on the event bus. Symbol discovery and rediscovery are
    owned by
    :class:`~src.services.market_collector_controller_service.MarketCollectorControllerService`.
    """

    def __init__(
        self,
        config: MarketCollectorConfig,
        *,
        event_bus_service: RedisEventBusService,
        exchange_ws_client: BinanceWebSocketClient,
        exchange_client: BinanceClient,
    ) -> None:
        super().__init__(service_id=SERVICE_ID, name="Market Collector")
        self.depends_on(event_bus_service)
        self._config = config
        self._event_bus_service = event_bus_service
        self._exchange_ws_client = exchange_ws_client
        self._exchange_client = exchange_client

        self.symbols: list[str] = []
        self.is_collecting = False
        self.metrics = CollectorMetrics()
        self._ws_task: asyncio.Task | None = None
        self._last_tick_per_symbol: dict[str, datetime] = {}
        self._last_known_tick: dict[str, TickData] = {}

        logger.info("MarketCollectorService initialized")

    async def should_start(self) -> bool:
        return bool(self.symbols)

    async def on_start(self) -> None:
        await self.start_collection()
        self._mark_running()

    async def on_stop(self) -> None:
        await self.stop_collection()

    async def start_collection(self) -> None:
        """Start the WebSocket subscription for the current symbol set."""
        if self.is_collecting:
            logger.warning("Market collector already running")
            return

        if not self.symbols:
            logger.warning(
                "MarketCollectorService started with no symbols; "
                "WebSocket will not be opened until symbols are added."
            )
            return

        self.is_collecting = True
        self.metrics.connection_state = "connecting"
        logger.info(
            f"MarketCollectorService starting: symbols={self.symbols} "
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
            self._exchange_ws_client.watch_ticker(
                self.symbols, callback=self._on_ticker_update
            )
        )

    async def stop_collection(self) -> None:
        """Stop the WebSocket subscription."""
        logger.info(
            f"MarketCollectorService stopping: collecting={self.is_collecting} "
            f"symbols={self.symbols}"
        )
        self.is_collecting = False
        await self._exchange_ws_client.close()
        self.metrics.connection_state = "disconnected"

        if self._ws_task:
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
            self._ws_task = None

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

    async def _on_ticker_update(self, symbol: str, ticker: dict) -> None:
        try:
            tick = self._parse_ticker(symbol, ticker)
            now = datetime.now(timezone.utc)
            self.metrics.last_update_timestamp = now
            self._last_tick_per_symbol[symbol] = now
            self.metrics.connection_state = "connected"

            await self._publish_tick(tick)
            self._last_known_tick[symbol] = tick

        except Exception as exc:  # noqa: BLE001
            logger.error(f"Error processing ticker update: {exc}", exc_info=True)

    def _parse_ticker(self, symbol: str, ticker: dict) -> TickData:
        return TickData(
            symbol=ticker["s"],
            timestamp=int(ticker["E"] or datetime.now().timestamp()),
            bid_volume=float(ticker["B"]),
            ask_volume=float(ticker["A"]),
            price=(float(ticker["b"]) + float(ticker["a"])) / 2,
            volume=float(ticker["B"]) + float(ticker["A"]),
            bid=float(ticker["b"]),
            ask=float(ticker["a"]),
        )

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
            return 0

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
                continue

            if bid <= 0 and ask <= 0:
                continue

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
            cached += 1

        return cached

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
            "running": self.is_collecting,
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


__all__ = ["SERVICE_ID", "MarketCollectorConfig", "MarketCollectorService"]
