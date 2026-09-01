"""IBKR futures liquid pool builders (ADR-022 / ADR-024)."""

from __future__ import annotations

import re
from typing import List, Literal

from src.basket_discovery.models import BasketDiscoveryConfig
from src.basket_discovery.universe.binance_volume import get_top_symbols_by_volume
from src.basket_discovery.universe.ibkr_roots import resolve_ibkr_roots_for_config
from src.basket_discovery.universe.types import LiquidSymbol
from src.infra.exchange.base import BaseExchangeClient
from src.infra.exchange.ibkr_futures_pool import (
    IBKR_FUTURES_STRATA,
    build_ibkr_futures_pool,
)
from src.utils.logging import logger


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
            stratum=IBKR_FUTURES_STRATA.get(s.strip().upper(), "other"),
        )
        for s in universe
    ]


async def build_ibkr_futures_liquid_pool(
    client: BaseExchangeClient,
    config: BasketDiscoveryConfig,
) -> List[LiquidSymbol]:
    roots, scanner_weights = await resolve_ibkr_roots_for_config(client, config)
    if not roots:
        return []

    entries = await build_ibkr_futures_pool(
        client,
        roots=roots,
        pool_size=_effective_pool_size(config),
        semaphore_limit=config.semaphore_limit,
        scanner_weights=scanner_weights,
    )
    return [
        LiquidSymbol(symbol=e.symbol, weight=e.weight, stratum=e.stratum)
        for e in entries
    ]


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
