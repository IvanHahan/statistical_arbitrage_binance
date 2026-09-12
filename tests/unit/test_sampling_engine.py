"""Unit tests for shared scored-pool sampling engine."""

import pytest

from src.sampling import SamplePolicy, ScoredItem, sample_from_scored_pool


def _pool(n: int = 20) -> list[ScoredItem]:
    return [
        ScoredItem(id=f"S{i}", weight=float(n - i), stratum=f"g{i % 3}")
        for i in range(n)
    ]


@pytest.mark.unit
def test_top_n_by_weight():
    pool = _pool(10)
    policy = SamplePolicy(sample_size=3, method="top_n")
    out = sample_from_scored_pool(pool, policy, context_key="test")
    assert out == ["S0", "S1", "S2"]


@pytest.mark.unit
def test_weighted_unique_and_deterministic():
    pool = _pool(50)
    policy = SamplePolicy(
        sample_size=10,
        method="weighted",
        seed="daily",
    )
    a = sample_from_scored_pool(pool, policy, context_key="same")
    b = sample_from_scored_pool(pool, policy, context_key="same")
    assert a == b
    assert len(a) == 10
    assert len(set(a)) == 10


@pytest.mark.unit
def test_rotate_symbol_vs_ranked():
    pool = _pool(10)
    ranked_policy = SamplePolicy(
        sample_size=3,
        method="rotate",
        seed="daily",
        rotate_order="ranked",
    )
    symbol_policy = SamplePolicy(
        sample_size=3,
        method="rotate",
        seed="daily",
        rotate_order="symbol",
    )
    ranked = sample_from_scored_pool(pool, ranked_policy, context_key="ctx")
    symbol = sample_from_scored_pool(pool, symbol_policy, context_key="ctx")
    assert len(ranked) == 3
    assert len(symbol) == 3


@pytest.mark.unit
def test_core_ids_prepended():
    pool = _pool(10)
    policy = SamplePolicy(
        sample_size=3,
        method="top_n",
        core_ids=["S9"],
    )
    out = sample_from_scored_pool(pool, policy, context_key="test")
    assert out[0] == "S9"
    assert len(out) == 3


@pytest.mark.unit
def test_stratified_covers_strata():
    pool = [
        ScoredItem("A1", 10.0, "alpha"),
        ScoredItem("A2", 9.0, "alpha"),
        ScoredItem("B1", 8.0, "beta"),
        ScoredItem("B2", 7.0, "beta"),
    ]
    policy = SamplePolicy(
        sample_size=4,
        method="stratified",
        seed="daily",
    )
    out = sample_from_scored_pool(pool, policy, context_key="strat")
    assert len(out) == 4
    assert {x[0] for x in out} >= {"A", "B"}
