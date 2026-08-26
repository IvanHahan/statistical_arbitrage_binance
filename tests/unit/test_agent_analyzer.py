"""Unit tests for in-process TradingAgents analyzer (ADR-020)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.agent_pipeline.analyzer import (
    analyze_candidate_sync,
    normalize_action,
    reset_graph_for_tests,
)
from src.agent_pipeline.schemas import AgentCandidate


@pytest.fixture(autouse=True)
def _reset_graph():
    reset_graph_for_tests()
    yield
    reset_graph_for_tests()


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw,expected_action",
    [
        (None, "Hold"),
        ("BUY NVDA", "Buy"),
        ("Sell recommendation", "Sell"),
        ("Hold for now", "Hold"),
        ({"action": "Overweight", "rating": "Overweight", "summary": "up"}, "Buy"),
        ({"action": "Underweight", "rating": "Underweight"}, "Sell"),
        ({"action": "Hold", "rating": "Neutral", "rationale": "wait"}, "Hold"),
    ],
)
def test_normalize_action(raw, expected_action):
    action, _rating, _summary = normalize_action(raw)
    assert action == expected_action


@pytest.mark.unit
def test_analyze_candidate_dry_run_no_graph():
    cand = AgentCandidate(yahoo_ticker="BTC-USD", binance_symbol="BTCUSDT")
    decision = analyze_candidate_sync(
        strategy_name="agent_crypto",
        candidate=cand,
        asset_type="crypto",
        dry_run=True,
    )
    assert decision.action == "Hold"
    assert decision.summary == "analysis_dry_run stub"
    assert decision.binance_symbol == "BTCUSDT"
    assert decision.strategy_name == "agent_crypto"


@pytest.mark.unit
def test_analyze_candidate_calls_propagate(monkeypatch):
    fake_graph = MagicMock()
    fake_graph.propagate.return_value = ({}, "BUY strongly")

    monkeypatch.setattr(
        "src.agent_pipeline.analyzer._get_graph",
        lambda: fake_graph,
    )
    cand = AgentCandidate(yahoo_ticker="SOL-USD", binance_symbol="SOLUSDT")
    decision = analyze_candidate_sync(
        strategy_name="agent_crypto",
        candidate=cand,
        asset_type="crypto",
        analysis_date="2026-08-26",
        dry_run=False,
    )
    fake_graph.propagate.assert_called_once_with(
        "SOL-USD", "2026-08-26", asset_type="crypto"
    )
    assert decision.action == "Buy"
    assert decision.yahoo_ticker == "SOL-USD"


@pytest.mark.unit
def test_analyze_candidate_propagate_error_holds(monkeypatch):
    fake_graph = MagicMock()
    fake_graph.propagate.side_effect = RuntimeError("llm down")
    monkeypatch.setattr(
        "src.agent_pipeline.analyzer._get_graph",
        lambda: fake_graph,
    )
    cand = AgentCandidate(yahoo_ticker="ETH-USD", binance_symbol="ETHUSDT")
    decision = analyze_candidate_sync(
        strategy_name="agent_crypto",
        candidate=cand,
        asset_type="crypto",
        dry_run=False,
    )
    assert decision.action == "Hold"
    assert "error analyzing" in decision.summary
