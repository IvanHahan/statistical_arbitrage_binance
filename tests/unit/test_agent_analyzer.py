"""Unit tests for in-process TradingAgents analyzer (ADR-020)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.agent_pipeline.analyzer import (
    analyze_candidate_sync,
    configure_trading_agents_pipeline,
    has_explicit_short_thesis,
    normalize_action,
    reset_graph_for_tests,
    resolve_futures_trade_action,
)
from src.agent_pipeline.pipeline import TradingAgentsPipeline
from src.agent_pipeline.schemas import AgentCandidate


@pytest.fixture(autouse=True)
def _reset_pipeline():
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
        # Underweight = trim/avoid, not a futures short entry.
        ({"action": "Underweight", "rating": "Underweight"}, "Hold"),
        ({"action": "Hold", "rating": "Neutral", "rationale": "wait"}, "Hold"),
    ],
)
def test_normalize_action(raw, expected_action):
    action, _rating, _summary = normalize_action(raw)
    assert action == expected_action


@pytest.mark.unit
@pytest.mark.parametrize(
    "tier,expected_action",
    [
        ("Buy", "Buy"),
        ("Overweight", "Buy"),
        ("Hold", "Hold"),
        ("Underweight", "Hold"),
        ("Sell", "Sell"),
    ],
)
def test_normalize_action_handles_all_five_tiers(tier, expected_action):
    """``process_signal`` returns a bare 5-tier word, not prose.

    Overweight/Underweight contain neither "buy" nor "sell", so a substring
    scan reported them as Hold and discarded every graded call.
    """
    action, rating, _summary = normalize_action(tier)
    assert action == expected_action
    assert rating == tier


@pytest.mark.unit
def test_normalize_action_preserves_tier_for_conviction():
    """Rating keeps the tier so Overweight stays distinguishable from Buy."""
    assert normalize_action("Overweight")[1] == "Overweight"
    assert normalize_action("Buy")[1] == "Buy"
    assert normalize_action("Underweight")[1] == "Underweight"


@pytest.mark.unit
@pytest.mark.parametrize(
    "tier,expected",
    [
        ("**Underweight**", "Hold"),
        ("Rating: Underweight", "Hold"),
        (" sell ", "Sell"),
    ],
)
def test_normalize_action_tolerates_markdown_and_labels(tier, expected):
    assert normalize_action(tier)[0] == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "summary,expected",
    [
        ("Recommend exiting or avoiding the position", False),
        ("Trim exposure; underweight vs peers", False),
        ("Short-term volatility; do not buy", False),
        ("Initiate a short position on weakness", True),
        ("We are shorting the name into strength", True),
        ("Consider sell-short if break fails", True),
        ("Go short the perpetual", True),
        ("", False),
    ],
)
def test_has_explicit_short_thesis(summary, expected):
    assert has_explicit_short_thesis(summary) is expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "action,rating,summary,expected",
    [
        ("Buy", "Buy", "bullish", "Buy"),
        ("Buy", "Overweight", "constructive", "Buy"),
        ("Hold", "Hold", "mixed", "Hold"),
        ("Hold", "Underweight", "trim", "Hold"),
        ("Sell", "Underweight", "initiate a short", "Hold"),
        ("Sell", "Sell", "avoid / exit the name", "Hold"),
        ("Sell", "Sell", "open a short on the break", "Sell"),
        ("Sell", "Sell", "we are shorting here", "Sell"),
    ],
)
def test_resolve_futures_trade_action(action, rating, summary, expected):
    assert (
        resolve_futures_trade_action(action, rating=rating, summary=summary)
        == expected
    )


@pytest.mark.unit
def test_pipeline_get_graph_uses_configured_analysts(monkeypatch):
    mock_cls = MagicMock(return_value=MagicMock())
    mock_config = MagicMock(
        DEFAULT_CONFIG={
            "data_cache_dir": "/tmp/ta-cache",
            "results_dir": "/tmp/ta-results",
        }
    )
    monkeypatch.setitem(
        __import__("sys").modules,
        "tradingagents.default_config",
        mock_config,
    )
    fake_tg = MagicMock()
    fake_tg.TradingAgentsGraph = mock_cls
    monkeypatch.setitem(
        __import__("sys").modules,
        "tradingagents.graph.trading_graph",
        fake_tg,
    )
    monkeypatch.setitem(
        __import__("sys").modules,
        "tradingagents.graph",
        MagicMock(trading_graph=fake_tg),
    )

    pipeline = TradingAgentsPipeline()
    analysts = ("market", "news", "fundamentals")
    pipeline._get_graph(analysts)
    mock_cls.assert_called_once()
    assert mock_cls.call_args.kwargs["selected_analysts"] == analysts


@pytest.mark.unit
def test_analyze_candidate_calls_propagate(monkeypatch):
    fake_graph = MagicMock()
    fake_graph.propagate.return_value = ({}, "BUY strongly")
    pipeline = TradingAgentsPipeline()
    pipeline._get_graph = MagicMock(  # type: ignore[method-assign]
        return_value=fake_graph
    )
    configure_trading_agents_pipeline(pipeline)

    cand = AgentCandidate(yahoo_ticker="SOL-USD", binance_symbol="SOLUSDT")
    decision = analyze_candidate_sync(
        strategy_name="agent_crypto",
        candidate=cand,
        asset_type="crypto",
        analysis_date="2026-08-26",
        pipeline=pipeline,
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
    pipeline = TradingAgentsPipeline()
    pipeline._get_graph = MagicMock(  # type: ignore[method-assign]
        return_value=fake_graph
    )
    configure_trading_agents_pipeline(pipeline)

    cand = AgentCandidate(yahoo_ticker="ETH-USD", binance_symbol="ETHUSDT")
    decision = analyze_candidate_sync(
        strategy_name="agent_crypto",
        candidate=cand,
        asset_type="crypto",
        pipeline=pipeline,
    )
    assert decision.action == "Hold"
    assert decision.extras.get("analysis_failed") is True
    assert decision.extras.get("error_type") == "RuntimeError"
    assert "analysis failed" in decision.summary
    assert "llm down" in decision.summary
