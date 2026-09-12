"""Unit tests for offline walk-forward basket backtest (ADR-028)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from src.basket_backtest.data import slice_closes_before, slice_forward_window
from src.basket_backtest.discover_at import discover_baskets_at
from src.basket_backtest.metrics import aggregate_metrics
from src.basket_backtest.models import FrozenBasketSnapshot
from src.basket_backtest.simulate import entry_allowed, simulate_frozen_basket
from src.basket_discovery.models import BasketDiscoveryConfig
from src.domain import PositionCloseReason
from src.services.basket_strategy_service import BasketStrategyConfig


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


def _synthetic_mr_prices(
    *,
    n_bars: int = 120,
    start: datetime | None = None,
    entry_bar: int = 10,
    revert_bar: int = 40,
) -> tuple[pd.DataFrame, FrozenBasketSnapshot, BasketStrategyConfig]:
    """Build a 3-asset path that enters then mean-reverts on frozen z."""
    start = start or _utc(2026, 1, 1)
    idx = pd.date_range(start, periods=n_bars, freq="1h", tz="UTC")
    # Equal weights on log prices; control spread via asset A only.
    w = np.array([1.0, -0.5, -0.5])
    mean = 0.0
    std = 0.02
    # Base prices so log-spread ≈ 0
    a = np.full(n_bars, 100.0)
    b = np.full(n_bars, 100.0)
    c = np.full(n_bars, 100.0)
    # Push z above entry: spread = w·log(p) ≈ log(a) - 0.5*log(b) - 0.5*log(c)
    # With b=c=100, spread ≈ log(a) - log(100); z = spread/std
    # Want z ≈ 2.8 at entry → log(a/100) = 2.8 * 0.02 → a = 100 * exp(0.056)
    a[entry_bar:] = 100.0 * np.exp(2.8 * std)
    # Mean-revert toward exit |z|<0.5 → log(a/100) = 0.4*0.02
    a[revert_bar:] = 100.0 * np.exp(0.4 * std)

    prices = pd.DataFrame({"A": a, "B": b, "C": c}, index=idx)
    snap = FrozenBasketSnapshot(
        assets=("A", "B", "C"),
        weights=tuple(w.tolist()),
        spread_mean=mean,
        spread_std=std,
        half_life_hours=10.0,
        as_of=idx[0].to_pydatetime(),
        lookback_days=30,
    )
    cfg = BasketStrategyConfig(
        zscore_entry=2.5,
        zscore_exit=0.5,
        zscore_stop=3.5,
        zscore_stop_min_headroom=0.4,
        zscore_adverse_expansion=1.0,
        commission_rate=0.0005,
        min_profit_margin_pct=0.0,
        half_life_multiplier=5.0,
    )
    return prices, snap, cfg


@pytest.mark.unit
def test_slice_closes_before_never_includes_as_of() -> None:
    idx = pd.date_range("2026-01-01", periods=48, freq="1h", tz="UTC")
    df = pd.DataFrame({"X": np.arange(48, dtype=float)}, index=idx)
    as_of = _utc(2026, 1, 2)  # midnight of day 2 = bar index 24 if start Jan1 00:00
    sliced = slice_closes_before(df, as_of, lookback_days=2)
    assert sliced.index.max() < as_of
    assert (sliced.index < as_of).all()


@pytest.mark.unit
def test_slice_forward_window_bounds() -> None:
    idx = pd.date_range("2026-01-01", periods=100, freq="1h", tz="UTC")
    df = pd.DataFrame({"X": np.arange(100, dtype=float)}, index=idx)
    as_of = _utc(2026, 1, 2)
    end = as_of + timedelta(days=1)
    fwd = slice_forward_window(df, as_of, end)
    assert fwd.index.min() >= as_of
    assert fwd.index.max() < end


@pytest.mark.unit
def test_discover_at_no_peek_truncation(monkeypatch: pytest.MonkeyPatch) -> None:
    idx = pd.date_range("2026-01-01", periods=200, freq="1h", tz="UTC")
    rng = np.random.default_rng(0)
    # Correlated random walk so discovery has something to chew on
    base = np.cumsum(rng.normal(0, 0.01, size=200)) + 4.6
    closes = pd.DataFrame(
        {
            "S1USDT": np.exp(base),
            "S2USDT": np.exp(base + rng.normal(0, 0.002, 200)),
            "S3USDT": np.exp(base + rng.normal(0, 0.002, 200)),
            "S4USDT": np.exp(base + rng.normal(0, 0.05, 200)),
        },
        index=idx,
    )
    as_of = _utc(2026, 1, 5)
    future_sentinel = closes.copy()
    # Poison future bars — if discovery peeks, these explode
    future_sentinel.loc[future_sentinel.index >= as_of] = 1e9

    seen_ends: list[datetime] = []

    def _fake_analyze(prices_dict, available_symbols, lookback_days, config):
        # lengths must match truncated window only
        n = len(next(iter(prices_dict.values())))
        assert n < len(closes)
        for series in prices_dict.values():
            assert all(v < 1e8 for v in series)
        seen_ends.append(as_of)
        return []

    monkeypatch.setattr(
        "src.basket_backtest.discover_at.analyze_baskets_sync",
        _fake_analyze,
    )
    cfg = BasketDiscoveryConfig(basket_size=3, max_baskets=5, lookback_days=3)
    snaps, discovery_end = discover_baskets_at(
        future_sentinel,
        as_of,
        discovery_config=cfg,
        lookback_days=3,
    )
    assert snaps == []
    assert discovery_end < as_of
    assert seen_ends == [as_of]


@pytest.mark.unit
def test_entry_gates_headroom_and_stop() -> None:
    snap = FrozenBasketSnapshot(
        assets=("A", "B", "C"),
        weights=(1.0, -0.5, -0.5),
        spread_mean=0.0,
        spread_std=0.02,
        half_life_hours=8.0,
        as_of=_utc(2026, 1, 1),
        lookback_days=30,
    )
    cfg = BasketStrategyConfig(
        zscore_entry=2.5,
        zscore_exit=0.5,
        zscore_stop=3.5,
        zscore_stop_min_headroom=0.4,
        commission_rate=0.0,
        min_profit_margin_pct=0.0,
    )
    assert entry_allowed(2.8, snap, cfg) is True
    # Knife-edge: |z|=3.2 → headroom 0.3 < 0.4
    assert entry_allowed(3.2, snap, cfg) is False
    assert entry_allowed(3.5, snap, cfg) is False
    assert entry_allowed(2.0, snap, cfg) is False


@pytest.mark.unit
def test_simulate_mean_reversion_path() -> None:
    prices, snap, cfg = _synthetic_mr_prices()
    trades = simulate_frozen_basket(prices, snap, cfg, budget_usd=300.0)
    assert len(trades) == 1
    assert trades[0].close_reason == PositionCloseReason.MEAN_REVERSION.value
    assert abs(trades[0].exit_z) < cfg.zscore_exit


@pytest.mark.unit
def test_simulate_zscore_stop_path() -> None:
    prices, snap, cfg = _synthetic_mr_prices(entry_bar=5, revert_bar=200)
    # Blow through stop instead of reverting
    a = prices["A"].to_numpy().copy()
    std = snap.spread_std
    a[20:] = 100.0 * np.exp(4.0 * std)  # z ≈ 4 > stop 3.5
    prices = prices.copy()
    prices["A"] = a
    trades = simulate_frozen_basket(prices, snap, cfg, budget_usd=300.0)
    assert len(trades) == 1
    assert trades[0].close_reason == PositionCloseReason.ZSCORE_STOP.value


@pytest.mark.unit
def test_simulate_never_reverted_at_horizon() -> None:
    prices, snap, cfg = _synthetic_mr_prices(n_bars=30, entry_bar=5, revert_bar=200)
    # Stay elevated but below stop
    a = prices["A"].to_numpy().copy()
    std = snap.spread_std
    a[5:] = 100.0 * np.exp(2.8 * std)
    prices = prices.copy()
    prices["A"] = a
    # Short max hold so we don't hit holding first — use huge multiplier
    cfg = cfg.model_copy(update={"half_life_multiplier": 100.0})
    trades = simulate_frozen_basket(prices, snap, cfg, budget_usd=300.0)
    assert len(trades) == 1
    assert trades[0].close_reason == "NEVER_REVERTED"


@pytest.mark.unit
def test_metrics_mr_hit_rate() -> None:
    from src.basket_backtest.models import SimTrade

    base = dict(
        assets=("A", "B", "C"),
        as_of=_utc(2026, 1, 1),
        entry_ts=_utc(2026, 1, 1, 1),
        exit_ts=_utc(2026, 1, 1, 5),
        entry_z=2.8,
        exit_z=0.2,
        pnl_usd=1.0,
        hold_hours=4.0,
        half_life_hours=10.0,
    )
    trades = [
        SimTrade(**base, close_reason=PositionCloseReason.MEAN_REVERSION.value),
        SimTrade(
            **{**base, "pnl_usd": -2.0, "exit_z": 3.6},
            close_reason=PositionCloseReason.ZSCORE_STOP.value,
        ),
    ]
    m = aggregate_metrics(trades)
    assert m["n_trades"] == 2
    assert m["mr_hit_rate"] == 0.5
    assert m["z_stop_rate"] == 0.5
