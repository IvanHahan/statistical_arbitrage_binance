"""AgentStrategy funnel: quant → rank → handle_decision (ADR-025)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.agent_pipeline.schemas import AgentCandidate, AgentDecisionPayload
from src.jobs.base import JobState
from src.strategies.agent_strategy import AgentStrategy, AgentStrategyConfig
from src.strategies.job_strategy import JobStrategy


@pytest.mark.asyncio
@pytest.mark.unit
async def test_run_handles_decisions_in_process(monkeypatch):
    handled: list[AgentDecisionPayload] = []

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

    monkeypatch.setattr(
        "src.strategies.agent_strategy.analyze_candidate", fake_analyze
    )

    shortlist = [
        AgentCandidate(yahoo_ticker="AAPL", binance_symbol="AAPLUSDT"),
        AgentCandidate(yahoo_ticker="MSFT", binance_symbol="MSFTUSDT"),
    ]

    async def fake_select():
        return shortlist

    cfg = AgentStrategyConfig(
        profile="equity_yahoo",
        top_k=2,
        max_positions=3,
    )
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[])
    strategy = AgentStrategy(
        config=cfg,
        position_crud=crud,
        strategy_name="agent_equity",
    )
    strategy.start_listening()

    async def capture_decision(decision):
        handled.append(decision)

    monkeypatch.setattr(strategy, "_select_candidates", fake_select)
    monkeypatch.setattr(strategy, "handle_decision", capture_decision)
    await strategy.run()

    assert len(handled) == 2
    assert {d.yahoo_ticker for d in handled} == {"AAPL", "MSFT"}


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
    assert await strategy.skip_state() == JobState.BLOCKED_ACTIVE


@pytest.mark.asyncio
@pytest.mark.unit
async def test_skip_state_blocked_when_stopped():
    cfg = AgentStrategyConfig(max_positions=3)
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[])
    strategy = AgentStrategy(
        config=cfg,
        position_crud=crud,
        strategy_name="agent_crypto",
    )
    assert isinstance(strategy, JobStrategy)
    assert await strategy.skip_state() == JobState.BLOCKED_STRATEGY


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
    assert await strategy.skip_state() is None


@pytest.mark.asyncio
@pytest.mark.unit
async def test_funnel_analyzes_top_k_not_slots(monkeypatch):
    """Analyze full top_k even when fewer open slots remain; Holds don't shrink batch."""
    analyzed: list[str] = []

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

    monkeypatch.setattr(
        "src.strategies.agent_strategy.analyze_candidate", fake_analyze
    )
    monkeypatch.setattr(
        "src.strategies.agent_strategy.publish_alert",
        AsyncMock(),
    )

    shortlist = [
        AgentCandidate(yahoo_ticker="AAPL", binance_symbol="AAPLUSDT"),
        AgentCandidate(yahoo_ticker="MSFT", binance_symbol="MSFTUSDT"),
        AgentCandidate(yahoo_ticker="NVDA", binance_symbol="NVDAUSDT"),
    ]

    async def fake_select():
        return shortlist

    cfg = AgentStrategyConfig(
        profile="equity_yahoo",
        top_k=3,
        max_positions=3,
    )
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[MagicMock(), MagicMock()])
    strategy = AgentStrategy(
        config=cfg,
        position_crud=crud,
        strategy_name="agent_equity",
    )
    strategy.start_listening()
    monkeypatch.setattr(strategy, "_select_candidates", fake_select)
    await strategy.run()

    assert analyzed == ["AAPL", "MSFT", "NVDA"]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_funnel_stops_early_when_trade_fills_slots(monkeypatch):
    """Sequential analysis stops once Buy/Sell decisions consume open slots."""
    analyzed: list[str] = []

    async def fake_analyze(**kwargs):
        cand: AgentCandidate = kwargs["candidate"]
        analyzed.append(cand.yahoo_ticker)
        action = "Buy" if cand.yahoo_ticker == "AAPL" else "Hold"
        return AgentDecisionPayload(
            strategy_name=kwargs["strategy_name"],
            yahoo_ticker=cand.yahoo_ticker,
            binance_symbol=cand.binance_symbol,
            analysis_date="2026-08-26",
            action=action,
            rating=action,
            summary="stub",
        )

    monkeypatch.setattr(
        "src.strategies.agent_strategy.analyze_candidate", fake_analyze
    )
    monkeypatch.setattr(
        "src.strategies.agent_strategy.publish_alert",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "src.strategies.agent_strategy.get_bus",
        lambda: MagicMock(publish=AsyncMock()),
    )

    shortlist = [
        AgentCandidate(yahoo_ticker="AAPL", binance_symbol="AAPLUSDT"),
        AgentCandidate(yahoo_ticker="MSFT", binance_symbol="MSFTUSDT"),
        AgentCandidate(yahoo_ticker="NVDA", binance_symbol="NVDAUSDT"),
    ]

    async def fake_select():
        return shortlist

    cfg = AgentStrategyConfig(
        profile="equity_yahoo",
        top_k=3,
        max_positions=3,
        trade_actions=["Buy", "Sell"],
    )
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[MagicMock(), MagicMock()])
    strategy = AgentStrategy(
        config=cfg,
        position_crud=crud,
        strategy_name="agent_equity",
    )
    strategy.start_listening()
    monkeypatch.setattr(strategy, "_select_candidates", fake_select)
    await strategy.run()

    assert analyzed == ["AAPL"]


@pytest.mark.unit
def test_arming_calls_scheduler_pause_resume():
    cfg = AgentStrategyConfig()
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[])
    strategy = AgentStrategy(
        config=cfg,
        position_crud=crud,
        strategy_name="agent_ibkr",
    )
    scheduler = MagicMock()
    strategy.bind_scheduler(scheduler)
    assert strategy.is_paused
    assert strategy.job_id == "agent:agent_ibkr"

    strategy.start_listening()
    scheduler.resume_job.assert_called_once_with("agent:agent_ibkr")
    assert strategy.is_running
    assert strategy.can_open_positions

    strategy.run_exit_only()
    assert strategy.running_mode == "exit_only"
    assert not strategy.can_open_positions

    strategy.stop_listening()
    scheduler.pause_job.assert_called_once_with("agent:agent_ibkr")
    assert not strategy.is_running
