"""IBKR market data feed (ADR-019 Phase 2)."""

from __future__ import annotations

import asyncio
import time
from typing import Callable, List, Union

from src.domain import TickData
from src.infra.exchange.ibkr_client import IBKRClient
from src.infra.exchange.ibkr_contracts import normalize_symbol
from src.infra.exchange.ibkr_ticker import ib_ticker_quote, ib_ticker_timestamp_ms
from src.services.market_data_feed import TickCallback
from src.utils.logging import logger

_POLL_INTERVAL_SEC = 2.0


class IBKRMarketDataFeed:
    """Streams normalized :class:`TickData` via ``reqMktData``."""

    def __init__(self, client: IBKRClient) -> None:
        self._client = client
        self._stop = asyncio.Event()
        self._subscriptions: list[tuple[str, object, object]] = []
        self._seeded_symbols: set[str] = set()
        self._logged_first_tick: set[str] = set()

    async def close(self) -> None:
        self._stop.set()
        ib = self._client.ib
        for _, contract, ticker in self._subscriptions:
            try:
                ib.cancelMktData(contract)
            except Exception as exc:
                logger.debug("cancelMktData failed: {}", exc)
        self._subscriptions.clear()
        self._seeded_symbols.clear()
        self._logged_first_tick.clear()
        self._stop.clear()
        logger.info("IBKRMarketDataFeed closed")

    async def _dispatch_tick(
        self,
        symbol: str,
        ticker: object,
        callback: TickCallback | None,
    ) -> bool:
        if callback is None or self._stop.is_set():
            return False
        tick = _ticker_to_tickdata(symbol, ticker)
        if tick is None:
            return False
        if symbol not in self._logged_first_tick:
            self._logged_first_tick.add(symbol)
            logger.info(
                "IBKRMarketDataFeed first tick for {} price={} ts={}",
                symbol,
                tick.price,
                tick.timestamp,
            )
        result = callback(symbol, tick)
        if asyncio.iscoroutine(result):
            await result
        return True

    async def _seed_symbol(
        self,
        sym: str,
        contract: object,
        callback: TickCallback | None,
    ) -> None:
        """Snapshot seed — delayed CME data often has ``last`` but not bid/ask."""
        root = normalize_symbol(sym)
        try:
            tickers = await self._client.ib.reqTickersAsync(contract)
        except Exception as exc:
            logger.warning("IBKR seed reqTickers failed for {}: {}", root, exc)
            return
        if not tickers:
            logger.warning("IBKR seed reqTickers returned no rows for {}", root)
            return
        if await self._dispatch_tick(root, tickers[0], callback):
            self._seeded_symbols.add(root)

    async def watch_ticker(
        self,
        symbols: Union[str, List[str]],
        callback: TickCallback | None = None,
    ) -> None:
        symbol_list = [symbols] if isinstance(symbols, str) else list(symbols)
        if not symbol_list:
            raise ValueError("At least one symbol must be provided")

        await self._client.ensure_connected()
        ib = self._client.ib

        subscribed = 0
        for sym in symbol_list:
            root = normalize_symbol(sym)
            try:
                contract = await self._client._resolve_contract(
                    sym, purpose="execution"
                )
            except Exception as exc:
                logger.error(
                    "IBKRMarketDataFeed failed to resolve contract for {}: {}",
                    root,
                    exc,
                )
                continue

            def _make_handler(symbol: str) -> Callable[[object], None]:
                def _on_update(ticker: object) -> None:
                    if callback is None or self._stop.is_set():
                        return
                    coro = self._dispatch_tick(symbol, ticker, callback)
                    asyncio.create_task(coro)

                return _on_update

            ticker = ib.reqMktData(contract, "", False, False)
            ticker.updateEvent += _make_handler(root)
            self._subscriptions.append((root, contract, ticker))
            asyncio.create_task(self._seed_symbol(sym, contract, callback))
            subscribed += 1

        if subscribed == 0:
            logger.error(
                "IBKRMarketDataFeed subscribed to 0/{} symbol(s); "
                "check root map / contract resolution",
                len(symbol_list),
            )
            return

        logger.info(
            "IBKRMarketDataFeed subscribed to {}/{} symbol(s)",
            subscribed,
            len(symbol_list),
        )

        last_poll = time.monotonic()
        while not self._stop.is_set():
            await asyncio.sleep(0.25)
            now = time.monotonic()
            if now - last_poll < _POLL_INTERVAL_SEC:
                continue
            last_poll = now
            for root, _contract, ticker in list(self._subscriptions):
                await self._dispatch_tick(root, ticker, callback)


def _ticker_to_tickdata(symbol: str, ticker: object) -> TickData | None:
    quote = ib_ticker_quote(ticker)
    if quote is None:
        return None
    price, bid, ask, bid_sz, ask_sz = quote
    timestamp = ib_ticker_timestamp_ms(ticker)
    return TickData(
        symbol=symbol,
        timestamp=timestamp,
        price=price,
        volume=bid_sz + ask_sz,
        bid=bid,
        ask=ask,
        bid_volume=bid_sz,
        ask_volume=ask_sz,
    )


__all__ = ["IBKRMarketDataFeed"]
