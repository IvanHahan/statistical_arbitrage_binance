"""Unit tests for agent LLM ranker (ADR-020 funnel stage 2)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.agent_pipeline.ranker import rank_candidates_llm
from src.agent_pipeline.ranker_agent import RankerAgentTrace, build_nooa_llm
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


@pytest.mark.unit
def test_ranker_llm_uses_output_token_cap(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TRADINGAGENTS_MAX_TOKENS", "1024")
    monkeypatch.setenv("TRADINGAGENTS_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    captured: dict[str, object] = {}

    def _fake_get_llm_client(model: str, **kwargs: object) -> MagicMock:
        captured["model"] = model
        captured["kwargs"] = kwargs
        return MagicMock()

    monkeypatch.setattr(
        "src.agent_pipeline.ranker_agent.get_llm_client",
        _fake_get_llm_client,
    )

    build_nooa_llm(AgentStrategyConfig())

    assert captured["kwargs"]["max_tokens"] == 1024  # type: ignore[index]


@pytest.mark.unit
def test_ranker_llm_leaves_max_tokens_unset_when_cap_disabled(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("TRADINGAGENTS_MAX_TOKENS", "none")
    monkeypatch.setenv("TRADINGAGENTS_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    captured: dict[str, object] = {}

    def _fake_get_llm_client(model: str, **kwargs: object) -> MagicMock:
        captured["kwargs"] = kwargs
        return MagicMock()

    monkeypatch.setattr(
        "src.agent_pipeline.ranker_agent.get_llm_client",
        _fake_get_llm_client,
    )

    build_nooa_llm(AgentStrategyConfig())

    assert "max_tokens" not in captured["kwargs"]  # type: ignore[operator]
