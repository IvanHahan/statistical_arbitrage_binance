"""In-process TradingAgents analyzer (ADR-020).

Call sites must run :func:`analyze_candidate` / :func:`analyze_candidate_sync`
off the asyncio event loop (e.g. ``asyncio.to_thread``). Only
:class:`~src.jobs.agent_screener.AgentScreenerJob` may invoke this module.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Optional

from src.agent_pipeline.schemas import AgentCandidate, AgentDecisionPayload
from src.utils.logging import logger

AssetType = Literal["crypto", "stock"]

_graph: Any | None = None
_ohlcv_cache_patched: bool = False


def reset_graph_for_tests() -> None:
    """Clear the lazy graph singleton (unit tests only)."""
    global _graph, _ohlcv_cache_patched
    _graph = None
    _ohlcv_cache_patched = False


def _purge_poisoned_ohlcv_caches(cache_dir: str) -> int:
    """Remove 0-byte / unreadable Yahoo OHLCV cache CSVs.

    TradingAgents ``load_ohlcv`` calls ``pd.read_csv`` on existing files;
    a prior failed fetch can leave an empty file that raises
    ``EmptyDataError`` and aborts ``propagate``.
    """
    root = Path(cache_dir)
    if not root.is_dir():
        return 0
    removed = 0
    for path in root.glob("*-YFin-data-*.csv"):
        try:
            if path.stat().st_size == 0:
                path.unlink(missing_ok=True)
                removed += 1
                continue
            import pandas as pd

            pd.read_csv(path, nrows=1, encoding="utf-8")
        except Exception:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def _patch_tradingagents_empty_ohlcv_cache() -> None:
    """Harden installed TradingAgents against empty OHLCV cache files."""
    global _ohlcv_cache_patched
    if _ohlcv_cache_patched:
        return
    try:
        import pandas as pd
        from tradingagents.dataflows import (  # type: ignore[import-not-found]
            stockstats_utils as ssu,
        )
    except Exception:
        logger.warning("Could not patch TradingAgents OHLCV cache loader")
        return

    original = ssu.load_ohlcv

    def load_ohlcv_safe(symbol: str, curr_date: str) -> Any:
        try:
            return original(symbol, curr_date)
        except pd.errors.EmptyDataError:
            try:
                from tradingagents.dataflows.config import (  # type: ignore[import-not-found]
                    get_config,
                )

                removed = _purge_poisoned_ohlcv_caches(get_config()["data_cache_dir"])
                logger.warning(
                    "Empty OHLCV cache for {} — purged {} file(s), retrying",
                    symbol,
                    removed,
                )
            except Exception:
                logger.exception("Failed to purge OHLCV cache after EmptyDataError")
            return original(symbol, curr_date)

    ssu.load_ohlcv = load_ohlcv_safe  # type: ignore[assignment]
    _ohlcv_cache_patched = True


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
        cache_dir = config.get("data_cache_dir") or ""
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)
            removed = _purge_poisoned_ohlcv_caches(cache_dir)
            if removed:
                logger.info(
                    "Purged {} poisoned TradingAgents OHLCV cache file(s)", removed
                )
        _patch_tradingagents_empty_ohlcv_cache()
        _graph = TradingAgentsGraph(debug=False, config=config)
        logger.info("TradingAgentsGraph initialized for agent analyzer")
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
    try:
        graph = _get_graph()
        _, decision = graph.propagate(yahoo, date_str, asset_type=asset_type)
        action, rating, summary = normalize_action(decision)
    except Exception:
        logger.exception("propagate failed for {}", yahoo)
        action, rating, summary = "Hold", "Hold", f"error analyzing {yahoo}"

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
        analysis_date=date_str,
        rating=rating,
        action=action_lit,
        summary=summary,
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
