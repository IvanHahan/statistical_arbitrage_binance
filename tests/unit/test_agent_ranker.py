"""Unit tests for agent LLM ranker (ADR-020 funnel stage 2)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from src.agent_pipeline.ranker import rank_candidates_llm
from src.agent_pipeline.ranker_agent import RankerAgentTrace
from src.agent_pipeline.schemas import AgentCandidate
from src.strategies.agent_strategy import AgentStrategyConfig


@pytest.mark.asyncio
@pytest.mark.unit
async def test_rank_candidates_llm_orders_by_nooa(monkeypatch):
    cands = [
        AgentCandidate(yahoo_ticker="AAPL", binance_symbol="AAPLUSDT", score=1),
        AgentCandidate(yahoo_ticker="MSFT", binance_symbol="MSFTUSDT", score=2),
        AgentCandidate(yahoo_ticker="NVDA", binance_symbol="NVDAUSDT", score=3),
    ]
    monkeypatch.setattr(
        "src.agent_pipeline.ranker.rank_with_nooa_agent",
        AsyncMock(
            return_value=(
                ["NVDA", "AAPL"],
                RankerAgentTrace(web_search_calls=1),
            )
        ),
    )
    cfg = AgentStrategyConfig(screen_mode="llm_rank")
    out = await rank_candidates_llm(cands, 2, cfg)
    assert [c.yahoo_ticker for c in out] == ["NVDA", "AAPL"]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_rank_candidates_llm_empty_nooa_falls_back_to_quant(monkeypatch):
    cands = [
        AgentCandidate(yahoo_ticker="AAPL", score=1),
        AgentCandidate(yahoo_ticker="MSFT", score=2),
    ]
    monkeypatch.setattr(
        "src.agent_pipeline.ranker.rank_with_nooa_agent",
        AsyncMock(return_value=([], RankerAgentTrace())),
    )
    cfg = AgentStrategyConfig()
    out = await rank_candidates_llm(cands, 1, cfg)
    assert [c.yahoo_ticker for c in out] == ["AAPL"]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_rank_candidates_llm_fallback_on_error(monkeypatch):
    cands = [
        AgentCandidate(yahoo_ticker="AAPL", score=1),
        AgentCandidate(yahoo_ticker="MSFT", score=2),
    ]
    monkeypatch.setattr(
        "src.agent_pipeline.ranker.rank_with_nooa_agent",
        AsyncMock(side_effect=RuntimeError("nooa down")),
    )
    cfg = AgentStrategyConfig()
    out = await rank_candidates_llm(cands, 1, cfg)
    assert [c.yahoo_ticker for c in out] == ["AAPL"]
