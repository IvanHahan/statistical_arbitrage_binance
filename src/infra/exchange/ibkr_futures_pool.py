"""IBKR futures liquid pool builder (shared by basket + agent, ADR-022/023)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import List, Sequence

from src.infra.exchange.base import BaseExchangeClient
from src.infra.exchange.ibkr_contracts import FUTURES_ROOTS, normalize_symbol
from src.utils.logging import logger

_IBKR_FUTURES_STRATA: dict[str, str] = {
    "ES": "index",
    "NQ": "index",
    "RTY": "index",
    "YM": "index",
    "CL": "energy",
    "NG": "energy",
    "GC": "metals",
    "SI": "metals",
    "HG": "metals",
    "ZB": "rates",
    "ZN": "rates",
}

IBKR_FUTURES_STRATA = _IBKR_FUTURES_STRATA


@dataclass(frozen=True)
class IbkrFuturesPoolEntry:
    """One futures root in the ranked liquid pool."""

    symbol: str
    weight: float = 1.0
    stratum: str = "other"


async def build_ibkr_futures_pool(
    client: BaseExchangeClient,
    *,
    roots: Sequence[str] | None = None,
    pool_size: int = 11,
    semaphore_limit: int = 3,
) -> List[IbkrFuturesPoolEntry]:
    """Rank IBKR futures roots by book-ticker liquidity proxy."""
    if roots:
        root_list = [normalize_symbol(r) for r in roots]
    else:
        root_list = sorted(FUTURES_ROOTS)

    async def _weight_for(root: str) -> IbkrFuturesPoolEntry:
        weight = 1.0
        try:
            ticker = await client.fetch_book_ticker(root)
            bid = float(ticker.get("bid_price") or 0)
            ask = float(ticker.get("ask_price") or 0)
            bid_q = float(ticker.get("bid_qty") or 0)
            ask_q = float(ticker.get("ask_qty") or 0)
            mid = (bid + ask) / 2 if bid and ask else max(bid, ask)
            weight = max(mid * (bid_q + ask_q), 1.0)
        except Exception as exc:
            logger.debug("IBKR liquidity proxy failed for {}: {}", root, exc)
        return IbkrFuturesPoolEntry(
            symbol=root,
            weight=weight,
            stratum=_IBKR_FUTURES_STRATA.get(root, "other"),
        )

    sem = asyncio.Semaphore(max(1, semaphore_limit))

    async def _bounded(root: str) -> IbkrFuturesPoolEntry:
        async with sem:
            return await _weight_for(root)

    pool = await asyncio.gather(*[_bounded(r) for r in root_list])
    pool_sorted = sorted(pool, key=lambda p: p.weight, reverse=True)
    cap = max(1, pool_size)
    return list(pool_sorted[:cap])


__all__ = ["IBKR_FUTURES_STRATA", "IbkrFuturesPoolEntry", "build_ibkr_futures_pool"]
