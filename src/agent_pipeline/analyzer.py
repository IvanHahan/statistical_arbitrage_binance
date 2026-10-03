"""In-process TradingAgents analyzer (ADR-020).

Call sites must run analysis off the asyncio event loop (``asyncio.to_thread``).
Only :class:`~src.strategies.agent_strategy.AgentStrategy` may invoke this module.
"""

from __future__ import annotations

import re
from typing import Any, Literal, Optional

from src.agent_pipeline.pipeline import TradingAgentsPipeline, AssetType
from src.agent_pipeline.schemas import AgentCandidate, AgentDecisionPayload

_default_pipeline: TradingAgentsPipeline | None = None

TradeAction = Literal["Buy", "Hold", "Sell"]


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


# TradingAgents' signal processor returns one of five tiers, ordered most
# bullish to most bearish (see tradingagents.agents.utils.rating
# RATINGS_5_TIER). Mirrored here rather than imported because the library is
# only installed in the runtime image, not in the local dev/test env.
#
# Underweight is Hold for futures entries: TA means "trim / avoid adding",
# not "open a leveraged short".
_TIER_TO_ACTION: dict[str, str] = {
    "buy": "Buy",
    "overweight": "Buy",
    "hold": "Hold",
    "underweight": "Hold",
    "sell": "Sell",
}

# Explicit short-entry language. Strips short-term / shortage noise first so
# equity "Sell = avoid" prose does not become a futures short by accident.
_SHORT_NOISE_RE = re.compile(
    r"short[\s-]?term|shortly|shortage|shortfall|shortcut|shortcoming",
    re.IGNORECASE,
)
_SHORT_THESIS_RE = re.compile(
    r"(?:"
    r"\bshort(?:ing|ed|s)?\b|"
    r"\bshort[\s-]?sell(?:ing|s)?\b|"
    r"\bsell(?:ing)?[\s-]?short\b|"
    r"\bgo\s+short\b|"
    r"\bopen(?:ing)?\s+(?:a\s+)?short\b|"
    r"\bshort\s+position\b|"
    r"\binitiate(?:d)?\s+(?:a\s+)?short\b"
    r")",
    re.IGNORECASE,
)


def has_explicit_short_thesis(summary: str) -> bool:
    """True when *summary* states an explicit short / short-sell intent."""
    if not summary or not str(summary).strip():
        return False
    cleaned = _SHORT_NOISE_RE.sub(" ", str(summary))
    return _SHORT_THESIS_RE.search(cleaned) is not None


def resolve_futures_trade_action(
    action: str,
    rating: str = "",
    summary: str = "",
) -> TradeAction:
    """Map portfolio-style Buy/Hold/Sell to a futures entry intent.

    True short mode: ``Sell`` opens a short only when the summary contains an
    explicit short thesis. ``Underweight`` never opens a short.
    """
    act = (action or "Hold").strip()
    rate = (rating or "").strip().lower()
    if act == "Buy":
        return "Buy"
    if rate == "underweight":
        return "Hold"
    if act == "Sell":
        if has_explicit_short_thesis(summary):
            return "Sell"
        return "Hold"
    return "Hold"


def _tier_action(text: str) -> tuple[str, str] | None:
    """Match an exact 5-tier rating word; return (action, tier) or None.

    Substring matching cannot be used here: "Overweight" and "Underweight"
    contain neither "buy" nor "sell", so a substring scan silently reports
    both as Hold and discards every graded call.
    """
    for word in text.replace("*", " ").replace(":", " ").split():
        tier = word.strip("*:.,()[]").lower()
        action = _TIER_TO_ACTION.get(tier)
        if action is not None:
            return action, tier.capitalize()
    return None


def normalize_action(decision: Any) -> tuple[str, str, str]:
    """Return (action, rating, summary) from TradingAgents decision output.

    ``rating`` keeps the original tier so conviction survives downstream
    (Overweight is a weaker Buy than Buy); ``action`` is the tradeable
    Buy/Hold/Sell collapse.
    """
    if decision is None:
        return "Hold", "Hold", ""
    if isinstance(decision, str):
        text = decision.strip()
        tiered = _tier_action(text)
        if tiered is not None:
            action, tier = tiered
            return action, tier, text[:2000]
        # Free prose with no rating word: fall back to a substring scan.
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
        mapped = _TIER_TO_ACTION.get(action.strip().lower())
        return mapped or "Hold", rating, summary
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
    "has_explicit_short_thesis",
    "normalize_action",
    "reset_graph_for_tests",
    "resolve_futures_trade_action",
]
