"""In-process TradingAgents analyzer (ADR-020).

Call sites must run analysis off the asyncio event loop (``asyncio.to_thread``).
Only :class:`~src.strategies.agent_strategy.AgentStrategy` may invoke this module.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from src.agent_pipeline.pipeline import TradingAgentsPipeline, AssetType
from src.agent_pipeline.schemas import AgentCandidate, AgentDecisionPayload

_default_pipeline: TradingAgentsPipeline | None = None


def reset_graph_for_tests() -> None:
    """Clear lazy pipeline/graph cache (unit tests only)."""
    global _default_pipeline
    if _default_pipeline is not None:
        _default_pipeline.reset_graphs_for_tests()
    _default_pipeline = None


def configure_trading_agents_pipeline(pipeline: TradingAgentsPipeline) -> None:
    """Set the process-wide pipeline (composition root)."""
    global _default_pipeline
    _default_pipeline = pipeline


def get_trading_agents_pipeline() -> TradingAgentsPipeline:
    """Return the configured pipeline or construct one from env defaults."""
    global _default_pipeline
    if _default_pipeline is None:
        _default_pipeline = TradingAgentsPipeline()
    return _default_pipeline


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
    pipeline: TradingAgentsPipeline | None = None,
    strategy_config: Any | None = None,
) -> AgentDecisionPayload:
    """Run TradingAgents for one candidate (blocking / sync)."""
    active = pipeline or get_trading_agents_pipeline()
    return active.analyze_candidate_sync(
        strategy_name=strategy_name,
        candidate=candidate,
        asset_type=asset_type,
        analysis_date=analysis_date,
        strategy_config=strategy_config,
    )


async def analyze_candidate(
    *,
    strategy_name: str,
    candidate: AgentCandidate,
    asset_type: AssetType,
    analysis_date: Optional[str] = None,
    pipeline: TradingAgentsPipeline | None = None,
    strategy_config: Any | None = None,
) -> AgentDecisionPayload:
    """Async wrapper: runs :func:`analyze_candidate_sync` in a worker thread."""
    import asyncio

    active = pipeline or get_trading_agents_pipeline()

    return await asyncio.to_thread(
        active.analyze_candidate_sync,
        strategy_name=strategy_name,
        candidate=candidate,
        asset_type=asset_type,
        analysis_date=analysis_date,
        strategy_config=strategy_config,
    )


__all__ = [
    "AssetType",
    "analyze_candidate",
    "analyze_candidate_sync",
    "configure_trading_agents_pipeline",
    "get_trading_agents_pipeline",
    "normalize_action",
    "reset_graph_for_tests",
]
