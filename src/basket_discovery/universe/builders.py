"""Exchange-specific liquid pool builders (ADR-022 Stage 0)."""

from __future__ import annotations

import asyncio
import re
from typing import List, Literal

from src.basket_discovery.universe.binance_volume import get_top_symbols_by_volume
from src.basket_discovery.models import BasketDiscoveryConfig
from src.basket_discovery.universe.types import LiquidSymbol
from src.infra.exchange.base import BaseExchangeClient
from src.infra.exchange.ibkr_contracts import FUTURES_ROOTS, normalize_symbol
from src.utils.logging import logger

# IBKR futures asset-class strata for stratified sampling (ADR-022).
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


def _parse_top_n(universe: str, default_k: int) -> int:
    match = re.search(r"\d+", universe)
    return int(match.group()) if match else default_k


def _effective_pool_size(config: BasketDiscoveryConfig) -> int:
    universe = config.universe
    if isinstance(universe, str) and universe.lower().startswith("top"):
        return _parse_top_n(universe, config.universe_top_k)
    return config.liquid_pool_size


async def build_binance_liquid_pool(
    client: BaseExchangeClient,
    config: BasketDiscoveryConfig,
) -> List[LiquidSymbol]:
    k = _effective_pool_size(config)
    symbols = await get_top_symbols_by_volume(client, k=k)
    if not symbols:
        return []
    tickers = await client.fetch_all_tickers()
    vol_map = {t.symbol.upper(): float(t.quote_volume) for t in tickers}
    return [
        LiquidSymbol(
            symbol=sym,
            weight=vol_map.get(sym.upper(), 1.0),
            stratum=_crypto_stratum(sym),
        )
        for sym in symbols
    ]


def _crypto_stratum(symbol: str) -> str:
    """Coarse bucket for stratified crypto sampling (prefix of base asset)."""
    base = symbol.upper()
    for quote in ("USDT", "USDC", "BUSD"):
        if base.endswith(quote) and len(base) > len(quote):
            base = base[: -len(quote)]
            break
    return base[:1] if base else "other"


async def build_explicit_liquid_pool(
    config: BasketDiscoveryConfig,
) -> List[LiquidSymbol]:
    universe = config.universe
    if not isinstance(universe, list):
        return []
    return [
        LiquidSymbol(
            symbol=s.strip().upper(),
            weight=1.0,
            stratum=_IBKR_FUTURES_STRATA.get(s.strip().upper(), "other"),
        )
        for s in universe
    ]


async def build_ibkr_futures_liquid_pool(
    client: BaseExchangeClient,
    config: BasketDiscoveryConfig,
) -> List[LiquidSymbol]:
    if isinstance(config.universe, list):
        roots = [normalize_symbol(s) for s in config.universe]
    else:
        roots = sorted(FUTURES_ROOTS)

    async def _weight_for(root: str) -> LiquidSymbol:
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
        return LiquidSymbol(
            symbol=root,
            weight=weight,
            stratum=_IBKR_FUTURES_STRATA.get(root, "other"),
        )

    sem = asyncio.Semaphore(max(1, config.semaphore_limit))

    async def _bounded(root: str) -> LiquidSymbol:
        async with sem:
            return await _weight_for(root)

    pool = await asyncio.gather(*[_bounded(r) for r in roots])
    pool_sorted = sorted(pool, key=lambda p: p.weight, reverse=True)
    cap = _effective_pool_size(config)
    return list(pool_sorted[:cap])


async def build_liquid_pool(
    client: BaseExchangeClient,
    config: BasketDiscoveryConfig,
    *,
    exchange: Literal["binance", "ibkr"],
) -> List[LiquidSymbol]:
    universe = config.universe
    if isinstance(universe, list):
        return await build_explicit_liquid_pool(config)

    if exchange == "ibkr":
        return await build_ibkr_futures_liquid_pool(client, config)

    if isinstance(universe, str) and universe.lower() == "auto_liquid":
        return await build_binance_liquid_pool(client, config)

    if isinstance(universe, str) and universe.lower().startswith("top"):
        return await build_binance_liquid_pool(client, config)

    logger.warning("Unknown universe spec {!r}; empty pool", universe)
    return []


__all__ = [
    "build_binance_liquid_pool",
    "build_explicit_liquid_pool",
    "build_ibkr_futures_liquid_pool",
    "build_liquid_pool",
]
