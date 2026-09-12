"""Unit tests for basket universe sampling (ADR-022)."""

import pytest

from src.basket_discovery.models import BasketDiscoveryConfig
from src.basket_discovery.universe.sampler import sample_universe
from src.basket_discovery.universe.types import LiquidSymbol


def _pool(n: int = 10) -> list[LiquidSymbol]:
    return [
        LiquidSymbol(symbol=f"SYM{i}", weight=float(n - i), stratum=f"g{i % 3}")
        for i in range(n)
    ]


@pytest.mark.unit
def test_top_n_returns_highest_weight():
    pool = _pool(20)
    cfg = BasketDiscoveryConfig(
        universe_sample_size=5,
        sample_method="top_n",
    )
    out = sample_universe(pool, cfg, strategy_name="basket_strategy_3")
    assert out == ["SYM0", "SYM1", "SYM2", "SYM3", "SYM4"]


@pytest.mark.unit
def test_top100_compat_via_sample_size():
    pool = _pool(120)
    cfg = BasketDiscoveryConfig(
        universe="top100",
        universe_sample_size=100,
        sample_method="top_n",
    )
    out = sample_universe(pool, cfg, strategy_name="test")
    assert len(out) == 100
    assert out[0] == "SYM0"


@pytest.mark.unit
def test_core_symbols_always_included():
    pool = _pool(10)
    cfg = BasketDiscoveryConfig(
        universe_sample_size=3,
        sample_method="top_n",
        core_symbols=["SYM9", "SYM8"],
    )
    out = sample_universe(pool, cfg, strategy_name="test")
    assert "SYM9" in out
    assert "SYM8" in out
    assert len(out) == 3


@pytest.mark.unit
def test_weighted_sampling_deterministic_with_daily_seed():
    pool = _pool(50)
    cfg = BasketDiscoveryConfig(
        universe_sample_size=10,
        sample_method="weighted",
        sample_seed="daily",
    )
    a = sample_universe(pool, cfg, strategy_name="same_strategy")
    b = sample_universe(pool, cfg, strategy_name="same_strategy")
    assert a == b
    assert len(a) == 10


@pytest.mark.unit
def test_stratified_draws_from_multiple_strata():
    pool = [
        LiquidSymbol("A1", 10.0, "alpha"),
        LiquidSymbol("A2", 9.0, "alpha"),
        LiquidSymbol("B1", 8.0, "beta"),
        LiquidSymbol("B2", 7.0, "beta"),
    ]
    cfg = BasketDiscoveryConfig(
        universe_sample_size=4,
        sample_method="stratified",
        sample_seed="daily",
    )
    out = sample_universe(pool, cfg, strategy_name="strat_test")
    assert len(out) == 4
    assert {s[0] for s in out} >= {"A", "B"}
