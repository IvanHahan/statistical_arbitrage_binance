"""Universe sampling from a liquid pool (ADR-022 Stage 0b)."""

from __future__ import annotations

from typing import List, Sequence

from src.basket_discovery.models import BasketDiscoveryConfig
from src.basket_discovery.universe.types import LiquidSymbol
from src.sampling import SamplePolicy, ScoredItem, sample_from_scored_pool


def _policy_from_config(
    config: BasketDiscoveryConfig,
    *,
    sample_size: int,
) -> SamplePolicy:
    return SamplePolicy(
        sample_size=sample_size,
        method=config.sample_method,
        seed=config.sample_seed,
        epsilon=config.sample_epsilon,
        weight_alpha=config.sample_weight_alpha,
        core_ids=list(config.core_symbols),
        rotate_order="symbol",
    )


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

    policy = _policy_from_config(config, sample_size=sample_size)
    items = [
        ScoredItem(id=p.symbol, weight=p.weight, stratum=p.stratum) for p in pool
    ]
    return sample_from_scored_pool(items, policy, context_key=strategy_name)


__all__ = ["sample_universe"]
