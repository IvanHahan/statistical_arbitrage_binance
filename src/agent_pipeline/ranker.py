"""NOOA CodeAct ranker for agent screener stage-2 (ADR-020)."""

from __future__ import annotations

from typing import TYPE_CHECKING, List

from src.agent_pipeline.ranker_agent import rank_with_nooa_agent
from src.agent_pipeline.schemas import AgentCandidate
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategyConfig


def _order_by_ranked_tickers(
    candidates: List[AgentCandidate],
    ranked_tickers: List[str],
    pick_n: int,
) -> List[AgentCandidate]:
    by_yahoo = {c.yahoo_ticker.upper(): c for c in candidates}
    out: List[AgentCandidate] = []
    seen: set[str] = set()
    for ticker in ranked_tickers:
        key = ticker.upper()
        if key in seen:
            continue
        cand = by_yahoo.get(key)
        if cand is None:
            continue
        out.append(cand)
        seen.add(key)
        if len(out) >= pick_n:
            return out
    for c in candidates:
        key = c.yahoo_ticker.upper()
        if key in seen:
            continue
        out.append(c)
        if len(out) >= pick_n:
            break
    return out


async def rank_candidates_llm(
    candidates: List[AgentCandidate],
    pick_n: int,
    config: "AgentStrategyConfig",
) -> List[AgentCandidate]:
    """Rank shortlist via NOOA CodeAct agent; quant order on failure."""
    if not candidates or pick_n <= 0:
        return []
    pick_n = min(pick_n, len(candidates))
    if len(candidates) <= pick_n:
        return candidates[:pick_n]

    try:
        ranked_tickers, trace = await rank_with_nooa_agent(
            candidates, pick_n, config
        )
        logger.info(
            "Agent NOOA ranker web_search_calls=%d page_fetch_calls=%d",
            trace.web_search_calls,
            trace.page_fetch_calls,
        )
        if not ranked_tickers:
            logger.warning("Agent NOOA ranker returned empty; using quant order")
            return candidates[:pick_n]
        ordered = _order_by_ranked_tickers(candidates, ranked_tickers, pick_n)
        logger.info(
            "Agent ranker picked %d/%d: %s",
            len(ordered),
            pick_n,
            [c.yahoo_ticker for c in ordered],
        )
        return ordered
    except Exception:
        logger.exception("Agent NOOA ranker failed; falling back to quant order")
        return candidates[:pick_n]


__all__ = ["rank_candidates_llm"]
