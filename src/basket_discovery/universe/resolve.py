"""Orchestrate liquid pool → sample → exclude (ADR-022)."""

from __future__ import annotations

import re
from typing import List, Literal, Sequence

from src.basket_discovery.models import BasketDiscoveryConfig
from src.basket_discovery.universe.builders import build_liquid_pool
from src.basket_discovery.universe.sampler import sample_universe
from src.infra.exchange.base import BaseExchangeClient
from src.utils.logging import logger


def _normalize_sample_config(config: BasketDiscoveryConfig) -> BasketDiscoveryConfig:
    """Map legacy ``top<N>`` universe strings to sampler settings."""
    universe = config.universe
    if isinstance(universe, str) and universe.lower().startswith("top"):
        match = re.search(r"\d+", universe)
        k = int(match.group()) if match else config.universe_top_k
        updates: dict = {}
        if config.universe_sample_size is None:
            updates["universe_sample_size"] = k
        if config.sample_method == "top_n" and config.liquid_pool_size == 500:
            updates["liquid_pool_size"] = max(k, config.liquid_pool_size)
        if updates:
            return config.model_copy(update=updates)
    if isinstance(universe, str) and universe.lower() in (
        "auto_liquid",
        "scanner_liquid",
    ):
        updates = {}
        if config.universe_sample_size is None:
            updates["universe_sample_size"] = 80
        if updates:
            return config.model_copy(update=updates)
    return config


async def resolve_discovery_universe(
    client: BaseExchangeClient,
    config: BasketDiscoveryConfig,
    *,
    exchange: Literal["binance", "ibkr"],
    strategy_name: str,
    fallback_symbols: Sequence[str] = (),
) -> List[str]:
    """Build the symbol list for one discovery run."""
    cfg = _normalize_sample_config(config)

    if isinstance(cfg.universe, list):
        pool = await build_liquid_pool(client, cfg, exchange=exchange)
    else:
        pool = await build_liquid_pool(client, cfg, exchange=exchange)

    if not pool:
        if fallback_symbols:
            logger.warning(
                "Universe pool empty for '{}' (exchange={}); using {} "
                "emergency fallback symbol(s)",
                strategy_name,
                exchange,
                len(fallback_symbols),
            )
            return list(fallback_symbols)
        logger.error(
            "Universe pool empty for '{}' (exchange={}); discovery cannot proceed",
            strategy_name,
            exchange,
        )
        return []

    if isinstance(cfg.universe, list) and cfg.universe_sample_size is None:
        symbols = [p.symbol for p in pool]
    else:
        symbols = sample_universe(pool, cfg, strategy_name=strategy_name)

    excluded = {s.upper() for s in (cfg.exclude_symbols or [])}
    if excluded:
        symbols = [s for s in symbols if s.upper() not in excluded]

    logger.info(
        "Resolved universe for '{}': {} symbol(s) (exchange={}, method={})",
        strategy_name,
        len(symbols),
        exchange,
        cfg.sample_method,
    )
    return symbols


__all__ = ["resolve_discovery_universe"]
