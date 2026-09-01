"""Universe sampling from a liquid pool (ADR-022 Stage 0b)."""

from __future__ import annotations

import hashlib
import random
from datetime import datetime, timezone
from typing import List, Sequence

from src.basket_discovery.models import BasketDiscoveryConfig
from src.basket_discovery.universe.types import LiquidSymbol
from src.utils.logging import logger


def _rng_for_run(
    config: BasketDiscoveryConfig,
    strategy_name: str,
) -> random.Random:
    if config.sample_seed == "random":
        seed = random.randrange(2**32)
    elif config.sample_seed == "hourly":
        now = datetime.now(timezone.utc)
        key = f"{strategy_name}:{now.strftime('%Y-%m-%d-%H')}"
        seed = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16)
    else:
        now = datetime.now(timezone.utc)
        key = f"{strategy_name}:{now.strftime('%Y-%m-%d')}"
        seed = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16)
    logger.info(
        "Universe sampler seed={} method={} strategy={}",
        seed,
        config.sample_method,
        strategy_name,
    )
    return random.Random(seed)


def _apply_core_symbols(
    selected: List[str],
    pool: Sequence[LiquidSymbol],
    core_symbols: Sequence[str],
    sample_size: int,
) -> List[str]:
    pool_set = {p.symbol.upper() for p in pool}
    core = [s.upper() for s in core_symbols if s.upper() in pool_set]
    out: List[str] = []
    seen: set[str] = set()
    for sym in core:
        if sym not in seen:
            out.append(sym)
            seen.add(sym)
    for sym in selected:
        if sym not in seen:
            out.append(sym)
            seen.add(sym)
    return out[:sample_size] if sample_size else out


def sample_universe(
    pool: Sequence[LiquidSymbol],
    config: BasketDiscoveryConfig,
    *,
    strategy_name: str,
) -> List[str]:
    """Draw the discovery universe from a liquid pool."""
    if not pool:
        return []

    sample_size = config.universe_sample_size
    if sample_size is None:
        sample_size = len(pool)

    method = config.sample_method
    if method == "top_n" or sample_size >= len(pool):
        ordered = sorted(pool, key=lambda p: p.weight, reverse=True)
        selected = [p.symbol for p in ordered[:sample_size]]
        return _apply_core_symbols(selected, pool, config.core_symbols, sample_size)

    rng = _rng_for_run(config, strategy_name)

    if method == "weighted":
        remaining = list(pool)
        selected: List[str] = []
        while len(selected) < sample_size and remaining:
            weights = [
                max(p.weight, 1e-9) ** config.sample_weight_alpha for p in remaining
            ]
            pick = rng.choices(remaining, weights=weights, k=1)[0]
            selected.append(pick.symbol)
            pick_key = pick.symbol.upper()
            remaining = [p for p in remaining if p.symbol.upper() != pick_key]
        return _apply_core_symbols(selected, pool, config.core_symbols, sample_size)

    if method == "epsilon":
        ordered = sorted(pool, key=lambda p: p.weight, reverse=True)
        exploit_n = max(1, int(sample_size * (1.0 - config.sample_epsilon)))
        explore_n = sample_size - exploit_n
        exploit = [p.symbol for p in ordered[:exploit_n]]
        rest = [p for p in ordered[exploit_n:]]
        explore = (
            [p.symbol for p in rng.sample(rest, min(explore_n, len(rest)))]
            if rest and explore_n > 0
            else []
        )
        selected = _dedupe_preserve_order(exploit + explore)
        return _apply_core_symbols(selected, pool, config.core_symbols, sample_size)

    if method == "rotate":
        ordered = sorted(pool, key=lambda p: p.symbol)
        offset = _rng_for_run(config, strategy_name).randrange(len(ordered))
        rotated = ordered[offset:] + ordered[:offset]
        selected = [p.symbol for p in rotated[:sample_size]]
        return _apply_core_symbols(selected, pool, config.core_symbols, sample_size)

    # stratified: equal quota per stratum
    by_stratum: dict[str, list[LiquidSymbol]] = {}
    for item in pool:
        by_stratum.setdefault(item.stratum, []).append(item)
    strata = sorted(by_stratum.keys())
    per = max(1, sample_size // max(len(strata), 1))
    stratified_selected: List[str] = []
    for stratum in strata:
        items = sorted(by_stratum[stratum], key=lambda p: p.weight, reverse=True)
        take = rng.sample(items, min(per, len(items)))
        stratified_selected.extend(p.symbol for p in take)
    stratified_selected = _dedupe_preserve_order(stratified_selected)[:sample_size]
    return _apply_core_symbols(
        stratified_selected, pool, config.core_symbols, sample_size
    )


def _dedupe_preserve_order(symbols: Sequence[str]) -> List[str]:
    out: List[str] = []
    seen: set[str] = set()
    for sym in symbols:
        key = sym.upper()
        if key in seen:
            continue
        seen.add(key)
        out.append(sym)
    return out


__all__ = ["sample_universe"]
