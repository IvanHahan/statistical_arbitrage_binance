"""Screener publishes AGENT_DECISIONS after in-process analysis (ADR-020)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.agent_pipeline.schemas import AgentCandidate, AgentDecisionPayload
from src.jobs.agent_screener import AgentScreenerJob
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
        analysis_dry_run=True,
    )
    crud = MagicMock()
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
