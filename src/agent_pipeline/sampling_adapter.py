"""Agent screener adapter for shared scored-pool sampling."""

from __future__ import annotations

from typing import TYPE_CHECKING, List, Sequence

from src.agent_pipeline.schemas import AgentCandidate
from src.sampling import SamplePolicy, ScoredItem, sample_from_scored_pool

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategyConfig


def _normalize_core_ids(
    pool: Sequence[AgentCandidate],
    core_tickers: Sequence[str],
) -> List[str]:
    by_yahoo = {c.yahoo_ticker.upper(): c.yahoo_ticker for c in pool}
    by_binance = {
        (c.binance_symbol or "").upper(): c.yahoo_ticker
        for c in pool
        if c.binance_symbol
    }
    by_exec = {
        (c.execution_symbol or "").upper(): c.yahoo_ticker
        for c in pool
        if c.execution_symbol
    }
    out: List[str] = []
    seen: set[str] = set()
    for raw in core_tickers:
        key = raw.strip().upper()
        yahoo = by_yahoo.get(key) or by_binance.get(key) or by_exec.get(key)
        if yahoo is None or yahoo.upper() in seen:
            continue
        out.append(yahoo)
        seen.add(yahoo.upper())
    return out


def _policy_from_config(config: "AgentStrategyConfig") -> SamplePolicy:
    return SamplePolicy(
        sample_size=max(1, config.quant_shortlist),
        method=config.sample_method,
        seed=config.sample_seed,
        epsilon=config.sample_epsilon,
        weight_alpha=config.sample_weight_alpha,
        core_ids=[],
        rotate_order="ranked",
    )


def sample_agent_candidates(
    pool: Sequence[AgentCandidate],
    config: "AgentStrategyConfig",
    *,
    strategy_name: str,
) -> List[AgentCandidate]:
    """Draw ``quant_shortlist`` candidates from a score-ranked pool."""
    if not pool:
        return []

    policy = _policy_from_config(config)
    policy = policy.model_copy(
        update={"core_ids": _normalize_core_ids(pool, config.core_tickers)}
    )
    items = [ScoredItem(id=c.yahoo_ticker, weight=c.score) for c in pool]
    selected_ids = sample_from_scored_pool(items, policy, context_key=strategy_name)

    by_yahoo = {c.yahoo_ticker.upper(): c for c in pool}
    out: List[AgentCandidate] = []
    for item_id in selected_ids:
        cand = by_yahoo.get(item_id.upper())
        if cand is not None:
            out.append(cand)
    return out


__all__ = ["sample_agent_candidates"]
