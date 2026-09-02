"""In-process TradingAgents analyzer (ADR-020).

Call sites must run :func:`analyze_candidate` / :func:`analyze_candidate_sync`
off the asyncio event loop (e.g. ``asyncio.to_thread``). Only
:class:`~src.jobs.agent_screener.AgentScreenerJob` may invoke this module.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal, Optional

from src.agent_pipeline.schemas import AgentCandidate, AgentDecisionPayload
from src.utils.logging import logger

AssetType = Literal["crypto", "stock"]

# StockTwits/Reddit fetches fail from datacenter VPS IPs (403/429); skip social.
_SELECTED_ANALYSTS = ("market", "news", "fundamentals")

_graph: Any | None = None


def reset_graph_for_tests() -> None:
    """Clear the lazy graph singleton (unit tests only)."""
    global _graph
    _graph = None


def _get_graph() -> Any:
    global _graph
    if _graph is None:
        from tradingagents.default_config import (  # type: ignore[import-not-found]
            DEFAULT_CONFIG,
        )
        from tradingagents.graph import (  # type: ignore[import-not-found]
            trading_graph as _tg,
        )

        TradingAgentsGraph = _tg.TradingAgentsGraph

        config = DEFAULT_CONFIG.copy()
        _graph = TradingAgentsGraph(
            debug=False,
            config=config,
            selected_analysts=_SELECTED_ANALYSTS,
        )
        logger.info(
            "TradingAgentsGraph initialized for agent analyzer "
            "(analysts={})",
            ",".join(_SELECTED_ANALYSTS),
        )
    return _graph


def normalize_action(decision: Any) -> tuple[str, str, str]:
    """Return (action, rating, summary) from TradingAgents decision output."""
    if decision is None:
        return "Hold", "Hold", ""
    if isinstance(decision, str):
        text = decision.strip()
        upper = text.upper()
        if "BUY" in upper and "SELL" not in upper:
            return "Buy", "Buy", text[:2000]
        if "SELL" in upper:
            return "Sell", "Sell", text[:2000]
        return "Hold", "Hold", text[:2000]
    if isinstance(decision, dict):
        action = str(decision.get("action") or decision.get("rating") or "Hold")
        rating = str(decision.get("rating") or action)
        summary = str(
            decision.get("summary")
            or decision.get("rationale")
            or decision.get("investment_plan")
            or ""
        )[:2000]
        a = action.strip().lower()
        if a in {"buy", "overweight"}:
            return "Buy", rating, summary
        if a in {"sell", "underweight"}:
            return "Sell", rating, summary
        return "Hold", rating, summary
    text = str(decision)
    return "Hold", "Hold", text[:2000]


def analyze_candidate_sync(
    *,
    strategy_name: str,
    candidate: AgentCandidate,
    asset_type: AssetType,
    analysis_date: Optional[str] = None,
) -> AgentDecisionPayload:
    """Run TradingAgents for one candidate (blocking / sync).

    Prefer :func:`analyze_candidate` from async code (``to_thread`` wrapper).
    """
    date_str = analysis_date or datetime.now(UTC).strftime("%Y-%m-%d")
    yahoo = candidate.yahoo_ticker.strip()
    extras: dict[str, Any] = {}
    try:
        graph = _get_graph()
        _, decision = graph.propagate(yahoo, date_str, asset_type=asset_type)
        action, rating, summary = normalize_action(decision)
    except Exception as exc:
        logger.exception("propagate failed for {}", yahoo)
        action, rating = "Hold", "Hold"
        err_name = type(exc).__name__
        err_detail = str(exc).strip().replace("\n", " ")[:300]
        summary = f"analysis failed ({err_name}): {err_detail}" if err_detail else (
            f"analysis failed ({err_name})"
        )
        extras["analysis_failed"] = True
        extras["error_type"] = err_name

    action_lit: Literal["Buy", "Hold", "Sell"]
    if action == "Buy":
        action_lit = "Buy"
    elif action == "Sell":
        action_lit = "Sell"
    else:
        action_lit = "Hold"

    return AgentDecisionPayload(
        strategy_name=strategy_name,
        yahoo_ticker=yahoo,
        binance_symbol=candidate.binance_symbol,
        execution_symbol=candidate.execution_symbol,
        analysis_date=date_str,
        rating=rating,
        action=action_lit,
        summary=summary,
        extras=extras,
    )


async def analyze_candidate(
    *,
    strategy_name: str,
    candidate: AgentCandidate,
    asset_type: AssetType,
    analysis_date: Optional[str] = None,
) -> AgentDecisionPayload:
    """Async wrapper: runs :func:`analyze_candidate_sync` in a worker thread."""
    import asyncio

    return await asyncio.to_thread(
        analyze_candidate_sync,
        strategy_name=strategy_name,
        candidate=candidate,
        asset_type=asset_type,
        analysis_date=analysis_date,
    )


__all__ = [
    "AssetType",
    "analyze_candidate",
    "analyze_candidate_sync",
    "normalize_action",
    "reset_graph_for_tests",
]
