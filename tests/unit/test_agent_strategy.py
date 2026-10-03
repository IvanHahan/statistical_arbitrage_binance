"""Unit tests for AgentStrategy decision policy (ADR-020)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.agent_pipeline.schemas import AgentDecisionPayload
from src.domain import Signal
from src.strategies.agent_strategy import AgentStrategy, AgentStrategyConfig
from src.strategies.continuous_strategy import TickListener
from src.strategies.job_strategy import JobStrategy
from src.strategies.strategy import Strategy


@pytest.fixture
def position_crud():
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[])
    return crud


@pytest.fixture
def strategy(position_crud):
    cfg = AgentStrategyConfig(
        profile="crypto_binance",
        max_positions=2,
        symbol_map={},
    )
    return AgentStrategy(
        config=cfg,
        position_crud=position_crud,
        strategy_name="agent_crypto",
    )


def test_agent_strategy_is_job_strategy_not_tick_listener(strategy):
    assert isinstance(strategy, JobStrategy)
    assert isinstance(strategy, Strategy)
    assert not isinstance(strategy, TickListener)


@pytest.mark.asyncio
async def test_hold_does_not_emit_signal(strategy, monkeypatch):
    published = []
    alerts = AsyncMock()

    async def fake_publish(event_type, payload):
        published.append((event_type, payload))

    monkeypatch.setattr(
        "src.strategies.agent_strategy.get_bus",
        lambda: MagicMock(publish=fake_publish),
    )
    monkeypatch.setattr(
        "src.strategies.agent_strategy.publish_alert",
        alerts,
    )
    strategy.start_listening()
    await strategy.handle_decision(
        AgentDecisionPayload(
            strategy_name="agent_crypto",
            yahoo_ticker="SOL-USD",
            binance_symbol="SOLUSDT",
            analysis_date="2026-08-26",
            action="Hold",
            rating="Hold",
            summary="neutral",
        )
    )
    assert published == []
    alerts.assert_awaited_once()
    assert alerts.await_args.kwargs.get("level") == "info"


@pytest.mark.asyncio
async def test_analysis_failed_alerts_warning(strategy, monkeypatch):
    published = []
    alerts = AsyncMock()

    async def fake_publish(event_type, payload):
        published.append((event_type, payload))

    monkeypatch.setattr(
        "src.strategies.agent_strategy.get_bus",
        lambda: MagicMock(publish=fake_publish),
    )
    monkeypatch.setattr(
        "src.strategies.agent_strategy.publish_alert",
        alerts,
    )
    strategy.start_listening()
    await strategy.handle_decision(
        AgentDecisionPayload(
            strategy_name="agent_crypto",
            yahoo_ticker="TRUMP-USD",
            binance_symbol="TRUMPUSDT",
            analysis_date="2026-08-29",
            action="Hold",
            rating="Hold",
            summary="analysis failed (NoMarketDataError): stale OHLCV",
            extras={"analysis_failed": True, "error_type": "NoMarketDataError"},
        )
    )
    assert published == []
    alerts.assert_awaited_once()
    assert alerts.await_args.kwargs.get("level") == "warning"
    assert "analysis FAILED" in alerts.await_args.args[0]
    assert "TRUMP-USD" in alerts.await_args.args[0]


@pytest.mark.asyncio
async def test_buy_emits_trade_signal(strategy, monkeypatch):
    published = []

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
    strategy.start_listening()
    await strategy.handle_decision(
        AgentDecisionPayload(
            strategy_name="agent_crypto",
            yahoo_ticker="SOL-USD",
            binance_symbol="SOLUSDT",
            analysis_date="2026-08-26",
            action="Buy",
            rating="Buy",
            summary="bullish",
            confidence=0.8,
        )
    )
    assert len(published) == 1
    assert published[0][0] == "trade_signal"
    assert "SOLUSDT" in published[0][1]["data"]


@pytest.mark.asyncio
async def test_sell_without_short_thesis_does_not_emit(strategy, monkeypatch):
    """True short mode: portfolio Sell/avoid is not a futures short entry."""
    published = []
    alerts = AsyncMock()

    async def fake_publish(event_type, payload):
        published.append((event_type, payload))

    monkeypatch.setattr(
        "src.strategies.agent_strategy.get_bus",
        lambda: MagicMock(publish=fake_publish),
    )
    monkeypatch.setattr(
        "src.strategies.agent_strategy.publish_alert",
        alerts,
    )
    strategy.start_listening()
    await strategy.handle_decision(
        AgentDecisionPayload(
            strategy_name="agent_crypto",
            yahoo_ticker="MSTR-USD",
            binance_symbol="MSTRUSDT",
            analysis_date="2026-10-03",
            action="Sell",
            rating="Sell",
            summary="Recommend exiting or avoiding the position",
        )
    )
    assert published == []
    assert "short thesis" in alerts.await_args.args[0].lower()


@pytest.mark.asyncio
async def test_sell_with_short_thesis_emits_short(strategy, monkeypatch):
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
    strategy.start_listening()
    await strategy.handle_decision(
        AgentDecisionPayload(
            strategy_name="agent_crypto",
            yahoo_ticker="NEAR-USD",
            binance_symbol="NEARUSDT",
            analysis_date="2026-10-03",
            action="Sell",
            rating="Sell",
            summary="Initiate a short position into strength",
        )
    )
    assert len(published) == 1
    signal = Signal.model_validate_json(published[0]["data"])
    assert signal.legs[0].side == "SELL"
    assert signal.legs[0].symbol == "NEARUSDT"
    assert signal.metadata["raw_action"] == "Sell"


@pytest.mark.asyncio
async def test_unmapped_equity_skips(position_crud, monkeypatch):
    cfg = AgentStrategyConfig(profile="equity_yahoo", symbol_map={})
    strategy = AgentStrategy(
        config=cfg,
        position_crud=position_crud,
        strategy_name="agent_equity",
    )
    alerts = []

    async def fake_alert(msg, level="info"):
        alerts.append(msg)

    monkeypatch.setattr(
        "src.strategies.agent_strategy.publish_alert",
        fake_alert,
    )
    monkeypatch.setattr(
        "src.strategies.agent_strategy.get_bus",
        lambda: MagicMock(publish=AsyncMock()),
    )
    strategy.start_listening()
    await strategy.handle_decision(
        AgentDecisionPayload(
            strategy_name="agent_equity",
            yahoo_ticker="AAPL",
            binance_symbol=None,
            analysis_date="2026-08-26",
            action="Buy",
            rating="Buy",
            summary="earnings",
        )
    )
    assert any("no Binance symbol" in a for a in alerts)


@pytest.mark.asyncio
async def test_exit_only_ignores_opens(strategy, monkeypatch):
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
    strategy.start_listening()
    strategy.run_exit_only()
    await strategy.handle_decision(
        AgentDecisionPayload(
            strategy_name="agent_crypto",
            yahoo_ticker="SOL-USD",
            binance_symbol="SOLUSDT",
            analysis_date="2026-08-26",
            action="Buy",
            rating="Buy",
            summary="bullish",
        )
    )
    assert published == []


@pytest.mark.asyncio
async def test_position_budget_size_on_signal_metadata(position_crud, monkeypatch):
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
    cfg = AgentStrategyConfig(
        profile="crypto_binance",
        position_budget_size=250.0,
    )
    strategy = AgentStrategy(
        config=cfg,
        position_crud=position_crud,
        strategy_name="agent_crypto",
    )
    strategy.start_listening()
    await strategy.handle_decision(
        AgentDecisionPayload(
            strategy_name="agent_crypto",
            yahoo_ticker="SOL-USD",
            binance_symbol="SOLUSDT",
            analysis_date="2026-08-26",
            action="Buy",
            rating="Buy",
            summary="bullish",
        )
    )
    assert len(published) == 1
    signal = Signal.model_validate_json(published[0]["data"])
    assert signal.metadata["position_budget_usd"] == 250.0


@pytest.mark.asyncio
async def test_no_position_budget_size_omits_metadata_key(position_crud, monkeypatch):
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
    strategy = AgentStrategy(
        config=AgentStrategyConfig(profile="crypto_binance"),
        position_crud=position_crud,
        strategy_name="agent_crypto",
    )
    strategy.start_listening()
    await strategy.handle_decision(
        AgentDecisionPayload(
            strategy_name="agent_crypto",
            yahoo_ticker="SOL-USD",
            binance_symbol="SOLUSDT",
            analysis_date="2026-08-26",
            action="Buy",
            rating="Buy",
            summary="bullish",
        )
    )
    signal = Signal.model_validate_json(published[0]["data"])
    assert "position_budget_usd" not in signal.metadata


@pytest.mark.asyncio
async def test_holding_period_knobs_stamped_on_signal(position_crud, monkeypatch):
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
    cfg = AgentStrategyConfig(
        profile="crypto_binance",
        max_holding_period=604800.0,
    )
    strategy = AgentStrategy(
        config=cfg,
        position_crud=position_crud,
        strategy_name="agent_crypto",
    )
    strategy.start_listening()
    await strategy.handle_decision(
        AgentDecisionPayload(
            strategy_name="agent_crypto",
            yahoo_ticker="SOL-USD",
            binance_symbol="SOLUSDT",
            analysis_date="2026-08-26",
            action="Buy",
            rating="Buy",
            summary="bullish",
        )
    )
    signal = Signal.model_validate_json(published[0]["data"])
    assert signal.metadata["max_holding_period"] == 604800.0
    assert "max_profitable_holding_period_enabled" not in signal.metadata


@pytest.mark.asyncio
async def test_trailing_and_take_profit_knobs_stamped_on_signal(
    position_crud, monkeypatch
):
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
    cfg = AgentStrategyConfig(
        profile="crypto_binance",
        stop_loss_pct=0.04,
        trailing_stop_activation_pct=0.015,
        trailing_stop_pct=0.01,
        take_profit_pct=0.06,
    )
    strategy = AgentStrategy(
        config=cfg,
        position_crud=position_crud,
        strategy_name="agent_crypto",
    )
    strategy.start_listening()
    await strategy.handle_decision(
        AgentDecisionPayload(
            strategy_name="agent_crypto",
            yahoo_ticker="SOL-USD",
            binance_symbol="SOLUSDT",
            analysis_date="2026-08-26",
            action="Buy",
            rating="Buy",
            summary="bullish",
        )
    )
    signal = Signal.model_validate_json(published[0]["data"])
    assert signal.metadata["stop_loss_pct"] == 0.04
    assert signal.metadata["trailing_stop_activation_pct"] == 0.015
    assert signal.metadata["trailing_stop_pct"] == 0.01
    assert signal.metadata["take_profit_pct"] == 0.06
    assert "stop_loss_mode" not in signal.metadata


def test_get_strategy_class_agent():
    from src.strategies import get_strategy_class

    # Agent is JobStrategy-hosted; builder constructs it directly (ADR-025).
    assert get_strategy_class("agent_crypto") is None
    assert get_strategy_class("agent_equity") is None
    assert get_strategy_class("agent_ibkr") is None
