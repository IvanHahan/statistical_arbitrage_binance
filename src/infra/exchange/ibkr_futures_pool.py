"""IBKR futures liquid pool builder (shared by basket + agent, ADR-022/024)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import List, Sequence

from src.infra.exchange.base import BaseExchangeClient
from src.infra.exchange.ibkr_contracts import normalize_symbol
from src.utils.logging import logger

_IBKR_FUTURES_STRATA: dict[str, str] = {
    "ES": "index",
    "NQ": "index",
    "RTY": "index",
    "YM": "index",
    "MES": "index",
    "MNQ": "index",
    "M2K": "index",
    "MYM": "index",
    "CL": "energy",
    "NG": "energy",
    "RB": "energy",
    "HO": "energy",
    "GC": "metals",
    "SI": "metals",
    "HG": "metals",
    "PL": "metals",
    "PA": "metals",
    "ZB": "rates",
    "ZN": "rates",
    "ZF": "rates",
    "ZT": "rates",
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
    roots: Sequence[str],
    pool_size: int = 100,
    semaphore_limit: int = 3,
    scanner_weights: dict[str, float] | None = None,
) -> List[IbkrFuturesPoolEntry]:
    """Rank futures roots by book-ticker liquidity proxy (requires scanner roots)."""
    if not roots:
        logger.error("build_ibkr_futures_pool called with empty roots")
        return []

    root_list = [normalize_symbol(r) for r in roots]
    weights_map = scanner_weights or {}

    async def _weight_for(root: str) -> IbkrFuturesPoolEntry:
        weight = max(weights_map.get(root, 1.0), 1.0)
        try:
            ticker = await client.fetch_book_ticker(root)
            bid = float(ticker.get("bid_price") or 0)
            ask = float(ticker.get("ask_price") or 0)
            bid_q = float(ticker.get("bid_qty") or 0)
            ask_q = float(ticker.get("ask_qty") or 0)
            mid = (bid + ask) / 2 if bid and ask else max(bid, ask)
            book_weight = max(mid * (bid_q + ask_q), 1.0)
            weight = max(weight, book_weight)
        except Exception as exc:
            logger.debug("IBKR liquidity proxy failed for {}: {}", root, exc)
        prefix = root[:2] if len(root) >= 2 else root[:1]
        stratum = _IBKR_FUTURES_STRATA.get(root, prefix or "other")
        return IbkrFuturesPoolEntry(
            symbol=root,
            weight=weight,
            stratum=stratum,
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
