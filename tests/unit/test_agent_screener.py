"""Screener publishes AGENT_DECISIONS after in-process analysis (ADR-020)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.agent_pipeline.schemas import AgentCandidate, AgentDecisionPayload
from src.jobs.agent_screener import AgentScreenerJob
from src.jobs.base import JobState
from src.strategies.agent_strategy import AgentStrategy, AgentStrategyConfig


@pytest.mark.asyncio
@pytest.mark.unit
async def test_screener_publishes_decisions(monkeypatch):
    published: list[tuple[str, dict]] = []

    async def fake_publish(event_type, payload):
        published.append((str(event_type), payload))

    monkeypatch.setattr(
        "src.jobs.agent_screener.get_bus",
        lambda: MagicMock(publish=fake_publish),
    )

    async def fake_analyze(**kwargs):
        cand: AgentCandidate = kwargs["candidate"]
        return AgentDecisionPayload(
            strategy_name=kwargs["strategy_name"],
            yahoo_ticker=cand.yahoo_ticker,
            binance_symbol=cand.binance_symbol,
            analysis_date="2026-08-26",
            action="Hold",
            rating="Hold",
            summary="stub",
        )

    monkeypatch.setattr("src.jobs.agent_screener.analyze_candidate", fake_analyze)

    cfg = AgentStrategyConfig(
        profile="equity_yahoo",
        universe=["AAPL", "MSFT"],
        top_k=2,
        max_positions=3,
        analysis_dry_run=True,
    )
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[])
    strategy = AgentStrategy(
        config=cfg,
        position_crud=crud,
        strategy_name="agent_equity",
    )

    job = AgentScreenerJob(strategy=strategy, config=cfg)
    await job.run()

    assert len(published) == 2
    assert all(et == "agent_decisions" for et, _ in published)
    assert {p["yahoo_ticker"] for _, p in published} == {"AAPL", "MSFT"}


@pytest.mark.asyncio
@pytest.mark.unit
async def test_skip_state_blocked_at_max_positions():
    cfg = AgentStrategyConfig(max_positions=2)
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(
        return_value=[MagicMock(), MagicMock()],
    )
    strategy = AgentStrategy(
        config=cfg,
        position_crud=crud,
        strategy_name="agent_crypto",
    )
    strategy.start_listening()

    job = AgentScreenerJob(strategy=strategy, config=cfg)
    assert await job.skip_state() == JobState.BLOCKED_ACTIVE


@pytest.mark.asyncio
@pytest.mark.unit
async def test_skip_state_runs_when_slots_available():
    cfg = AgentStrategyConfig(max_positions=3)
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[MagicMock()])
    strategy = AgentStrategy(
        config=cfg,
        position_crud=crud,
        strategy_name="agent_crypto",
    )
    strategy.start_listening()

    job = AgentScreenerJob(strategy=strategy, config=cfg)
    assert await job.skip_state() is None


@pytest.mark.asyncio
@pytest.mark.unit
async def test_run_analyzes_only_available_slots(monkeypatch):
    analyzed: list[str] = []

    monkeypatch.setattr(
        "src.jobs.agent_screener.get_bus",
        lambda: MagicMock(publish=AsyncMock()),
    )

    async def fake_analyze(**kwargs):
        cand: AgentCandidate = kwargs["candidate"]
        analyzed.append(cand.yahoo_ticker)
        return AgentDecisionPayload(
            strategy_name=kwargs["strategy_name"],
            yahoo_ticker=cand.yahoo_ticker,
            binance_symbol=cand.binance_symbol,
            analysis_date="2026-08-26",
            action="Hold",
            rating="Hold",
            summary="stub",
        )

    monkeypatch.setattr("src.jobs.agent_screener.analyze_candidate", fake_analyze)

    cfg = AgentStrategyConfig(
        profile="equity_yahoo",
        universe=["AAPL", "MSFT", "NVDA"],
        top_k=3,
        max_positions=3,
        analysis_dry_run=True,
    )
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[MagicMock(), MagicMock()])
    strategy = AgentStrategy(
        config=cfg,
        position_crud=crud,
        strategy_name="agent_equity",
    )

    job = AgentScreenerJob(strategy=strategy, config=cfg)
    await job.run()

    assert analyzed == ["AAPL"]
