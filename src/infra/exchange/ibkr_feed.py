"""IBKR market data feed (ADR-019 Phase 2)."""

from __future__ import annotations

import asyncio
from typing import Callable, List, Union

from src.domain import TickData
from src.infra.exchange.ibkr_client import IBKRClient
from src.infra.exchange.ibkr_contracts import normalize_symbol
from src.infra.exchange.ibkr_ticker import ib_ticker_quote, ib_ticker_timestamp_ms
from src.services.market_data_feed import TickCallback
from src.utils.logging import logger


class IBKRMarketDataFeed:
    """Streams normalized :class:`TickData` via ``reqMktData``."""

    def __init__(self, client: IBKRClient) -> None:
        self._client = client
        self._stop = asyncio.Event()
        self._subscriptions: list[tuple[str, object, object]] = []

    async def close(self) -> None:
        self._stop.set()
        ib = self._client.ib
        for _, contract, ticker in self._subscriptions:
            try:
                ib.cancelMktData(contract)
            except Exception as exc:
                logger.debug("cancelMktData failed: {}", exc)
        self._subscriptions.clear()
        self._stop.clear()
        logger.info("IBKRMarketDataFeed closed")

    async def _dispatch_tick(
        self,
        symbol: str,
        ticker: object,
        callback: TickCallback | None,
    ) -> None:
        if callback is None or self._stop.is_set():
            return
        tick = _ticker_to_tickdata(symbol, ticker)
        if tick is None:
            return
        result = callback(symbol, tick)
        if asyncio.iscoroutine(result):
            await result

    async def _seed_symbol(
        self,
        sym: str,
        contract: object,
        callback: TickCallback | None,
    ) -> None:
        """Snapshot seed — delayed CME data often has ``last`` but not bid/ask."""
        try:
            tickers = await self._client.ib.reqTickersAsync(contract)
        except Exception as exc:
            logger.debug("IBKR seed reqTickers failed for {}: {}", sym, exc)
            return
        if not tickers:
            return
        await self._dispatch_tick(normalize_symbol(sym), tickers[0], callback)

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

        for sym in symbol_list:
            contract = await self._client._resolve_contract(sym, purpose="execution")
            root = normalize_symbol(sym)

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

        logger.info("IBKRMarketDataFeed subscribed to {} symbol(s)", len(symbol_list))

        while not self._stop.is_set():
            await asyncio.sleep(0.5)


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
