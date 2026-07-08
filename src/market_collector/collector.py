"""Market Data Collector for real-time WebSocket price feed ingestion."""

import asyncio
from datetime import datetime, timezone
from collections.abc import Awaitable
from typing import Callable, Dict, List, Optional, Set

from pydantic import BaseModel

from src.domain import TickData
from src.infra.exchange import BinanceClient, BinanceWebSocketClient
from src.position_manager.base import BasePositionManager
from src.strategies.base_strategy import BaseStrategy
from src.streams.publisher import BasePublisher
from src.utils.logging import logger

from .data_model import CollectorMetrics


class MarketCollectorConfig(BaseModel):

    stream_prefix: str = "market_data"
    rediscover_interval_sec: int = 300
    publish_unified_stream: bool = True
    sample_interval_sec: float = 1.0
    prefetch_tickers_on_start: bool = True


class MarketDataCollector:
    """Collects real-time market data from exchange WebSocket
    and publishes to Redis Streams.
    """

    def __init__(
        self,
        config: MarketCollectorConfig,
        exchange_client: BinanceWebSocketClient,
        publisher: Optional[BasePublisher] = None,
        position_manager: Optional[BasePositionManager] = None,
        strategies: Optional[Dict[str, BaseStrategy]] = None,
        rest_client: Optional["BinanceClient"] = None,
    ):
        self.exchange_client = exchange_client
        self.publisher = publisher
        self.position_manager = position_manager
        self.strategies = strategies or {}
        self._on_data_callbacks: List[Callable[[TickData], Awaitable[None]]] = []
        self.config = config
        self.rest_client = rest_client

        # Direct symbol property — starts empty and is populated dynamically
        self.symbols: List[str] = []

        # State management
        self.is_running = False
        self.metrics = CollectorMetrics()
        self._ws_task: asyncio.Task | None = None

        # Per-symbol last tick tracking
        self._last_tick_per_symbol: Dict[str, datetime] = {}

        # Last known tick per symbol — source of truth for the periodic
        # heartbeat job (T-029). Updated reactively from the WS path;
        # read by ``TickerHeartbeatJob`` on a fixed cadence to give
        # quiet pairs a steady heartbeat. Never published from here.
        self._last_known_tick: Dict[str, TickData] = {}

        logger.info("MarketDataCollector initialized")

    def register_callback(
        self, callback: Callable[[TickData], Awaitable[None]]
    ) -> None:
        """Register a callback to be invoked on each tick."""
        self._on_data_callbacks.append(callback)
        logger.debug(f"Registered callback: {callback.__name__}")

    async def start(self) -> None:
        """Start collecting market data from WebSocket.

        If ``config.prefetch_tickers_on_start`` is True and a
        ``rest_client`` was supplied, the collector first fetches the
        current best bid/ask for every active symbol from the REST
        bookTicker endpoint and seeds ``_last_known_tick`` with the
        result. This gives the heartbeat job data from t=0 instead of
        waiting for the first reactive WS message (which can be 20+
        minutes for low-liquidity pairs). The pre-fetch is best-effort
        and never blocks start(): it has a 5s timeout, swallows
        exceptions, and logs a warning on partial or total failure.
        """
        if self.is_running:
            logger.warning("Collector already running")
            return

        if not self.symbols:
            logger.warning(
                "MarketDataCollector started with no symbols; "
                "WebSocket will not be opened until symbols are added."
            )
            return

        self.is_running = True
        self.metrics.connection_state = "connecting"
        logger.info(
            f"MarketDataCollector starting: symbols={self.symbols} "
            f"count={len(self.symbols)}"
        )

        if self.config.prefetch_tickers_on_start:
            try:
                count = await asyncio.wait_for(
                    self.prefetch_last_tickers(), timeout=5.0
                )
                logger.info(
                    f"MarketDataCollector pre-fetched {count}/"
                    f"{len(self.symbols)} bookTicker(s) into cache"
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "Pre-fetch timed out after 5s; starting WS with empty cache"
                )
            except Exception as e:
                logger.warning(f"Pre-fetch failed: {e}; starting WS with empty cache")

        logger.info(f"Starting data collection for {len(self.symbols)} symbols")

        self._ws_task = asyncio.create_task(
            self.exchange_client.watch_ticker(
                self.symbols, callback=self._on_ticker_update
            )
        )

    async def stop(self) -> None:
        """Stop collecting market data."""
        logger.info(
            f"MarketDataCollector stopping: running={self.is_running} "
            f"symbols={self.symbols}"
        )
        self.is_running = False
        # Close the WS first so no late tick can flip connection_state
        # back to "connected" after we set it.
        await self.exchange_client.close()
        self.metrics.connection_state = "disconnected"

        if self._ws_task:
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
            self._ws_task = None

    async def get_active_symbols(self) -> Set[str]:
        """Retrieve active symbols from open positions and listening strategies.

        Returns:
            Union of active-position symbols and symbols from all strategies
            whose ``is_listening`` flag is True.
        """
        symbols: Set[str] = set()

        if self.position_manager is not None:
            try:
                pm_symbols = await self.position_manager.get_active_symbols()
                logger.info(
                    f"MarketDataCollector active-position symbols: "
                    f"{sorted(pm_symbols) if pm_symbols else 'none'}"
                )
                symbols.update(pm_symbols)
            except Exception as e:
                logger.warning(f"Failed to query active position symbols: {e}")

        for strategy in self.strategies.values():
            try:
                listening = strategy.is_listening
                strat_symbols = set(strategy.symbols) if listening else set()
                name = getattr(strategy, "strategy_name", type(strategy).__name__)
                logger.info(
                    f"MarketDataCollector strategy '{name}': "
                    f"is_listening={listening} "
                    f"symbols={sorted(strat_symbols) if strat_symbols else 'none'}"
                )
                if listening:
                    symbols.update(strat_symbols)
            except Exception as e:
                name = getattr(strategy, "strategy_name", type(strategy).__name__)
                logger.warning(
                    f"Failed to get symbols from {name}: {e}"
                )

        logger.info(
            f"MarketDataCollector get_active_symbols result: "
            f"{sorted(symbols) if symbols else 'none'}"
        )
        return symbols

    async def restart(self) -> None:
        """Rediscover active symbols and restart the WebSocket if changed.

        Also evicts the last-known-tick cache for any symbol that is no
        longer in the active set, so the heartbeat job never publishes a
        stale price for a removed symbol.
        """
        new_symbols = sorted(await self.get_active_symbols())
        current_symbols = sorted(self.symbols)

        logger.info(
            f"MarketDataCollector.restart: current={current_symbols or 'none'} "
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

        self._evict_stale_cache_symbols(set(new_symbols))

    def _evict_stale_cache_symbols(self, active: Set[str]) -> None:
        """Drop cache entries whose symbol is no longer in *active*.

        Called from :meth:`restart` after rediscovery so that
        :class:`src.market_collector.jobs.TickerHeartbeatJob` cannot
        re-publish a price for a symbol that the strategies/positions
        no longer care about. Also clears
        :attr:`_last_tick_per_symbol` for the same symbols so the
        per-symbol "last tick" diagnostic in :meth:`get_metrics` does
        not report a stale age for a removed symbol.
        """
        stale = [s for s in self._last_known_tick if s not in active]
        if not stale:
            return
        for s in stale:
            self._last_known_tick.pop(s, None)
            self._last_tick_per_symbol.pop(s, None)
        logger.info(f"Evicted {len(stale)} stale cache symbol(s): {stale}")

    async def update_symbols(self, symbols: list[str]) -> None:
        """Update the symbol list and restart the WebSocket connection."""
        added = set(symbols) - set(self.symbols)
        removed = set(self.symbols) - set(symbols)

        logger.info(
            f"MarketDataCollector.update_symbols: "
            f"added={sorted(added) if added else 'none'} "
            f"removed={sorted(removed) if removed else 'none'} "
            f"total={len(symbols)}"
        )

        if self.is_running:
            await self.stop()
            await asyncio.sleep(0.5)

        self.symbols = symbols
        logger.info(f"Updated symbols to: {symbols}")
        await self.start()

        if added or removed:
            logger.info(
                f"Symbol set updated: +{len(added)} / -{len(removed)}. "
                f"Total: {len(self.symbols)}"
            )

    def add_symbols(self, symbols: list[str]) -> None:
        """Add symbols to the current subscription list."""
        logger.info(f"MarketDataCollector.add_symbols: {symbols}")
        new_symbols = list(set(self.symbols + symbols))
        asyncio.create_task(self.update_symbols(new_symbols))

    def remove_symbols(self, symbols: list[str]) -> None:
        """Remove symbols from the current subscription list."""
        logger.info(f"MarketDataCollector.remove_symbols: {symbols}")
        remaining = [s for s in self.symbols if s not in symbols]
        asyncio.create_task(self.update_symbols(remaining))

    async def _on_ticker_update(self, symbol: str, ticker: Dict) -> None:
        try:
            tick = self._parse_ticker(symbol, ticker)
            now = datetime.now(timezone.utc)
            self.metrics.last_update_timestamp = now
            self._last_tick_per_symbol[symbol] = now
            self.metrics.connection_state = "connected"

            if self.publisher:
                await self.publisher.publish(
                    f"{self.config.stream_prefix}:{tick.symbol}",
                    {"data": tick.model_dump_json()},
                )
                if self.config.publish_unified_stream:
                    await self.publisher.publish(
                        f"{self.config.stream_prefix}:all",
                        {"data": tick.model_dump_json()},
                    )

            self._last_known_tick[symbol] = tick

            for callback in self._on_data_callbacks:
                try:
                    await callback(tick)
                except Exception as e:
                    logger.error(f"Error in data callback: {str(e)}", exc_info=True)

        except Exception as e:
            logger.error(f"Error processing ticker update: {str(e)}", exc_info=True)

    def _parse_ticker(self, symbol: str, ticker: Dict) -> TickData:
        tick = TickData(
            symbol=ticker["s"],
            timestamp=int(ticker["E"] or datetime.now().timestamp()),
            bid_volume=float(ticker["B"]),
            ask_volume=float(ticker["A"]),
            price=(float(ticker["b"]) + float(ticker["a"])) / 2,
            volume=float(ticker["B"]) + float(ticker["A"]),
            bid=float(ticker["b"]),
            ask=float(ticker["a"]),
        )
        return tick

    def get_last_known_tick(self, symbol: str) -> Optional[TickData]:
        """Return the last cached tick for *symbol*, or ``None``.

        Populated by the reactive WS path; read by scheduled jobs
        (e.g. :class:`src.market_collector.jobs.TickerHeartbeatJob`)
        that need the freshest known price without subscribing to
        the WS stream themselves.
        """
        return self._last_known_tick.get(symbol)

    def get_all_last_known_ticks(self) -> Dict[str, TickData]:
        """Return a shallow copy of the last-known-tick cache.

        Iteration is safe for the caller; the underlying dict is
        not mutated during iteration by the collector's WS path
        because asyncio is single-threaded and the WS callback
        resumes only at await points.
        """
        return dict(self._last_known_tick)

    async def prefetch_last_tickers(self) -> int:
        """Pre-populate ``_last_known_tick`` from the REST bookTicker endpoint.

        Hits ``/fapi/v1/ticker/bookTicker`` (no symbol filter) and
        builds a :class:`TickData` for every active symbol whose
        bid/ask is in the response. Returns the number of symbols
        successfully cached. Per-symbol failures are logged and
        skipped; the method never raises so a transient REST outage
        cannot stop :meth:`start` from spinning up the WS.

        No-op (returns 0) if ``rest_client`` is None or ``self.symbols``
        is empty.
        """
        if self.rest_client is None:
            logger.debug("prefetch_last_tickers: no rest_client; skipping")
            return 0
        if not self.symbols:
            return 0

        try:
            entries = await self.rest_client.fetch_book_tickers()
        except Exception as exc:
            logger.warning(f"prefetch_last_tickers: fetch failed: {exc}")
            return 0

        if not entries:
            return 0

        by_symbol = {
            str(e.get("symbol", "")).upper(): e for e in entries if e.get("symbol")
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

    def get_metrics(self) -> Dict:
        """Get collector metrics and health status."""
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
            "running": self.is_running,
            "symbols": self.symbols,
            "connection_state": self.metrics.connection_state,
            "uptime_seconds": self.metrics.uptime_seconds,
            "last_update_ms": self.metrics.last_update_ms,
            "last_tick_per_symbol": last_tick_per_symbol,
        }
