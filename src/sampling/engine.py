"""Generic scored-pool sampling (basket universe + agent shortlist)."""

from __future__ import annotations

from typing import Dict, List, Sequence

from src.sampling.policy import SamplePolicy
from src.sampling.rng import rng_for_run
from src.sampling.types import ScoredItem


def _dedupe_preserve_order(ids: Sequence[str]) -> List[str]:
    out: List[str] = []
    seen: set[str] = set()
    for item_id in ids:
        key = item_id.upper()
        if key in seen:
            continue
        seen.add(key)
        out.append(item_id)
    return out


def _apply_core_ids(
    selected: List[str],
    pool: Sequence[ScoredItem],
    core_ids: Sequence[str],
    sample_size: int,
) -> List[str]:
    by_id: Dict[str, ScoredItem] = {p.id.upper(): p for p in pool}
    out: List[str] = []
    seen: set[str] = set()
    for raw in core_ids:
        key = raw.strip().upper()
        item = by_id.get(key)
        if item is None:
            continue
        if key in seen:
            continue
        out.append(item.id)
        seen.add(key)
    for item_id in selected:
        key = item_id.upper()
        if key in seen:
            continue
        out.append(item_id)
        seen.add(key)
    return out[:sample_size] if sample_size else out


def _by_weight_desc(pool: Sequence[ScoredItem]) -> List[ScoredItem]:
    return sorted(pool, key=lambda p: p.weight, reverse=True)


def sample_from_scored_pool(
    pool: Sequence[ScoredItem],
    policy: SamplePolicy,
    *,
    context_key: str,
) -> List[str]:
    """Draw ``policy.sample_size`` item ids from a scored pool."""
    if not pool:
        return []

    sample_size = policy.sample_size
    if sample_size >= len(pool) and policy.method != "top_n":
        sample_size = len(pool)

    method = policy.method
    if method == "top_n" or sample_size >= len(pool):
        ordered = _by_weight_desc(pool)
        selected = [p.id for p in ordered[:sample_size]]
        return _apply_core_ids(selected, pool, policy.core_ids, sample_size)

    rng = rng_for_run(policy, context_key)
    alpha = max(float(policy.weight_alpha), 0.0)

    if method == "weighted":
        remaining = list(pool)
        selected: List[str] = []
        while len(selected) < sample_size and remaining:
            weights = [max(p.weight, 1e-9) ** alpha for p in remaining]
            pick = rng.choices(remaining, weights=weights, k=1)[0]
            selected.append(pick.id)
            pick_key = pick.id.upper()
            remaining = [p for p in remaining if p.id.upper() != pick_key]
        return _apply_core_ids(selected, pool, policy.core_ids, sample_size)

    if method == "epsilon":
        ordered = _by_weight_desc(pool)
        exploit_n = max(1, int(sample_size * (1.0 - policy.epsilon)))
        explore_n = sample_size - exploit_n
        exploit = [p.id for p in ordered[:exploit_n]]
        rest = ordered[exploit_n:]
        explore = (
            [p.id for p in rng.sample(rest, min(explore_n, len(rest)))]
            if rest and explore_n > 0
            else []
        )
        selected = _dedupe_preserve_order(exploit + explore)
        return _apply_core_ids(selected, pool, policy.core_ids, sample_size)

    if method == "rotate":
        if policy.rotate_order == "symbol":
            ordered = sorted(pool, key=lambda p: p.id)
        else:
            ordered = _by_weight_desc(pool)
        offset = rng.randrange(len(ordered))
        rotated = ordered[offset:] + ordered[:offset]
        selected = [p.id for p in rotated[:sample_size]]
        return _apply_core_ids(selected, pool, policy.core_ids, sample_size)

    # stratified: equal quota per stratum
    by_stratum: dict[str, list[ScoredItem]] = {}
    for item in pool:
        by_stratum.setdefault(item.stratum, []).append(item)
    strata = sorted(by_stratum.keys())
    per = max(1, sample_size // max(len(strata), 1))
    stratified_selected: List[str] = []
    for stratum in strata:
        items = sorted(by_stratum[stratum], key=lambda p: p.weight, reverse=True)
        take = rng.sample(items, min(per, len(items)))
        stratified_selected.extend(p.id for p in take)
    stratified_selected = _dedupe_preserve_order(stratified_selected)[:sample_size]
    return _apply_core_ids(stratified_selected, pool, policy.core_ids, sample_size)


__all__ = ["sample_from_scored_pool"]
