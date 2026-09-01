"""IBKR market data feed (ADR-019 Phase 2)."""

from __future__ import annotations

import asyncio
from typing import List, Union

from src.domain import TickData
from src.infra.exchange.ibkr_client import IBKRClient
from src.infra.exchange.ibkr_contracts import normalize_symbol
from src.services.market_data_feed import TickCallback
from src.utils.logging import logger


class IBKRMarketDataFeed:
    """Streams normalized :class:`TickData` via ``reqMktData``."""

    def __init__(self, client: IBKRClient) -> None:
        self._client = client
        self._stop = asyncio.Event()
        self._subscriptions: list[tuple[object, object]] = []

    async def close(self) -> None:
        self._stop.set()
        ib = self._client.ib
        for contract, ticker in self._subscriptions:
            try:
                ib.cancelMktData(contract)
            except Exception as exc:
                logger.debug("cancelMktData failed: {}", exc)
        self._subscriptions.clear()
        self._stop.clear()
        logger.info("IBKRMarketDataFeed closed")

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

            def _make_handler(symbol: str):
                def _on_update(ticker: object) -> None:
                    if callback is None or self._stop.is_set():
                        return
                    tick = _ticker_to_tickdata(symbol, ticker)
                    if tick is None:
                        return
                    result = callback(symbol, tick)
                    if asyncio.iscoroutine(result):
                        asyncio.create_task(result)

                return _on_update

            ticker = ib.reqMktData(contract, "", False, False)
            handler = _make_handler(normalize_symbol(sym))
            ticker.updateEvent += handler
            self._subscriptions.append((contract, ticker))

        logger.info("IBKRMarketDataFeed subscribed to {} symbol(s)", len(symbol_list))

        while not self._stop.is_set():
            await asyncio.sleep(0.5)


def _ticker_to_tickdata(symbol: str, ticker: object) -> TickData | None:
    bid = float(getattr(ticker, "bid", 0) or 0)
    ask = float(getattr(ticker, "ask", 0) or 0)
    if bid <= 0 and ask <= 0:
        return None
    mid = (bid + ask) / 2 if bid and ask else max(bid, ask)
    bid_sz = float(getattr(ticker, "bidSize", 0) or 0)
    ask_sz = float(getattr(ticker, "askSize", 0) or 0)
    ts = getattr(ticker, "time", None)
    timestamp = int(ts.timestamp() * 1000) if ts is not None else 0
    return TickData(
        symbol=symbol,
        timestamp=timestamp,
        price=mid,
        volume=bid_sz + ask_sz,
        bid=bid,
        ask=ask,
        bid_volume=bid_sz,
        ask_volume=ask_sz,
    )


__all__ = ["IBKRMarketDataFeed"]
