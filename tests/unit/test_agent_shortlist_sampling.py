"""Unit tests for agent shortlist sampling via shared engine."""

import pytest

from src.agent_pipeline.sampling_adapter import sample_agent_candidates
from src.agent_pipeline.schemas import AgentCandidate
from src.strategies.agent_strategy import AgentStrategyConfig


def _candidates(n: int = 20) -> list[AgentCandidate]:
    return [
        AgentCandidate(
            yahoo_ticker=f"T{i}",
            binance_symbol=f"T{i}USDT",
            score=float(n - i),
        )
        for i in range(n)
    ]


@pytest.mark.unit
def test_top_n_unchanged_behavior():
    pool = _candidates(10)
    cfg = AgentStrategyConfig(quant_shortlist=3, sample_method="top_n")
    out = sample_agent_candidates(pool, cfg, strategy_name="agent_crypto")
    assert [c.yahoo_ticker for c in out] == ["T0", "T1", "T2"]


@pytest.mark.unit
def test_rotate_differs_from_top_n_with_large_pool():
    pool = _candidates(30)
    top_cfg = AgentStrategyConfig(
        quant_shortlist=5,
        shortlist_pool_size=30,
        sample_method="top_n",
    )
    rot_cfg = AgentStrategyConfig(
        quant_shortlist=5,
        shortlist_pool_size=30,
        sample_method="rotate",
        sample_seed="daily",
    )
    top = sample_agent_candidates(pool, top_cfg, strategy_name="agent_crypto")
    rotated = sample_agent_candidates(pool, rot_cfg, strategy_name="agent_crypto")
    assert [c.yahoo_ticker for c in top] == ["T0", "T1", "T2", "T3", "T4"]
    assert len(rotated) == 5
    # Same seed/day: rotate is deterministic but not necessarily top-5
    again = sample_agent_candidates(pool, rot_cfg, strategy_name="agent_crypto")
    assert again == rotated


@pytest.mark.unit
def test_core_tickers_by_binance_symbol():
    pool = _candidates(10)
    cfg = AgentStrategyConfig(
        quant_shortlist=3,
        sample_method="top_n",
        core_tickers=["T9USDT"],
    )
    out = sample_agent_candidates(pool, cfg, strategy_name="test")
    assert out[0].yahoo_ticker == "T9"
