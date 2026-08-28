"""Decision → AgentStrategy → TRADE_SIGNAL (ADR-020)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.agent_pipeline.schemas import AgentDecisionPayload
from src.strategies.agent_strategy import AgentStrategy, AgentStrategyConfig


@pytest.mark.asyncio
@pytest.mark.unit
async def test_decision_to_signal(monkeypatch):
    published: list[tuple[str, dict]] = []

    async def fake_publish(event_type, payload):
        published.append((str(event_type), payload))

    monkeypatch.setattr(
        "src.strategies.agent_strategy.get_bus",
        lambda: MagicMock(publish=fake_publish),
    )
    monkeypatch.setattr(
        "src.strategies.agent_strategy.publish_alert",
        AsyncMock(),
    )

    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[])
    strategy = AgentStrategy(
        config=AgentStrategyConfig(profile="crypto_binance"),
        position_crud=crud,
        strategy_name="agent_crypto",
    )
    strategy.start_listening()

    decision = AgentDecisionPayload(
        strategy_name="agent_crypto",
        yahoo_ticker="BTC-USD",
        binance_symbol="BTCUSDT",
        analysis_date="2026-08-26",
        action="Buy",
        rating="Overweight",
        summary="in-process analyzer",
        confidence=0.7,
    )
    await strategy.handle_decision(decision)

    assert len(published) == 1
    assert published[0][0] == "trade_signal"
    assert "BTCUSDT" in published[0][1]["data"]
