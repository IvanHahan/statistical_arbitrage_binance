"""Unit tests for IBKR futures AgentStrategy path (ADR-023)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.agent_pipeline.schemas import AgentDecisionPayload
from src.strategies.agent_strategy import AgentStrategy, AgentStrategyConfig


@pytest.fixture
def ibkr_strategy():
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[])
    cfg = AgentStrategyConfig(profile="futures_ibkr", max_positions=2)
    return AgentStrategy(
        config=cfg,
        position_crud=crud,
        strategy_name="agent_ibkr",
    )


@pytest.mark.asyncio
async def test_futures_ibkr_buy_emits_es_leg(ibkr_strategy, monkeypatch):
    published = []

    async def fake_publish(event_type, payload):
        published.append(payload)

    monkeypatch.setattr(
        "src.strategies.agent_strategy.get_bus",
        lambda: MagicMock(publish=fake_publish),
    )
    monkeypatch.setattr(
        "src.strategies.agent_strategy.publish_alert",
        AsyncMock(),
    )
    ibkr_strategy.start_listening()
    await ibkr_strategy.handle_decision(
        AgentDecisionPayload(
            strategy_name="agent_ibkr",
            yahoo_ticker="ES=F",
            execution_symbol="ES",
            analysis_date="2026-09-01",
            action="Buy",
            rating="Buy",
            summary="bullish macro",
            confidence=0.75,
        )
    )
    assert len(published) == 1
    payload = published[0]["data"]
    assert "ES" in payload
    assert "symbol" in payload


@pytest.mark.asyncio
async def test_futures_ibkr_missing_execution_symbol_skips(ibkr_strategy, monkeypatch):
    published = []
    alerts = AsyncMock()

    async def fake_publish(event_type, payload):
        published.append(payload)

    monkeypatch.setattr(
        "src.strategies.agent_strategy.get_bus",
        lambda: MagicMock(publish=fake_publish),
    )
    monkeypatch.setattr(
        "src.strategies.agent_strategy.publish_alert",
        alerts,
    )
    ibkr_strategy.start_listening()
    await ibkr_strategy.handle_decision(
        AgentDecisionPayload(
            strategy_name="agent_ibkr",
            yahoo_ticker="ES=F",
            analysis_date="2026-09-01",
            action="Buy",
            rating="Buy",
            summary="bullish macro",
        )
    )
    assert published == []
    alerts.assert_awaited_once()
    assert "execution_symbol" in alerts.await_args.args[0]
