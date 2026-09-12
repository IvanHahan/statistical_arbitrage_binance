"""Unit tests for offline walk-forward basket backtest (ADR-028)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from src.basket_backtest.control import run_random_control
from src.basket_backtest.data import slice_closes_before, slice_forward_window
from src.basket_backtest.discover_at import discover_baskets_at
from src.basket_backtest.metrics import aggregate_metrics
from src.basket_backtest.models import FrozenBasketSnapshot
from src.basket_backtest.simulate import entry_allowed, simulate_frozen_basket
from src.basket_backtest.validation import (
    OOSValidationConfig,
    discover_validated_at,
    validate_snapshot,
)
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


def _oscillating_holdout(
    *, n_bars: int = 400, target_std: float = 0.02, rho: float = 0.93, seed: int = 4
) -> pd.DataFrame:
    """Closes whose frozen log spread is a noisy OU process.

    An AR(1) path (not a smooth sine) is what a genuinely cointegrated
    spread looks like; ``rho=0.93`` puts the half-life near 9.5h.
    """
    rng = np.random.default_rng(seed)
    sigma = target_std * np.sqrt(1 - rho**2)
    x = np.zeros(n_bars)
    for i in range(1, n_bars):
        x[i] = rho * x[i - 1] + rng.normal(0, sigma)
    idx = pd.date_range("2026-02-01", periods=n_bars, freq="1h", tz="UTC")
    return pd.DataFrame(
        {
            "A": 100.0 * np.exp(x),
            "B": np.full(n_bars, 100.0),
            "C": np.full(n_bars, 100.0),
        },
        index=idx,
    )


def _snapshot(**overrides: object) -> FrozenBasketSnapshot:
    base: dict = dict(
        assets=("A", "B", "C"),
        weights=(1.0, -0.5, -0.5),
        spread_mean=0.0,
        spread_std=0.02,
        half_life_hours=10.0,
        as_of=_utc(2026, 3, 1),
        lookback_days=90,
    )
    base.update(overrides)
    return FrozenBasketSnapshot(**base)  # type: ignore[arg-type]


@pytest.mark.unit
def test_oos_gate_passes_oscillating_spread() -> None:
    report = validate_snapshot(
        _snapshot(), _oscillating_holdout(), OOSValidationConfig()
    )
    assert report.passed is True
    assert report.reason == "pass"
    assert report.mean_crossings >= 4
    assert report.half_life_ratio == pytest.approx(1.0, abs=0.5)


@pytest.mark.unit
def test_oos_gate_tolerates_normal_tail_excursion() -> None:
    """A stationary spread that touches ~3.8 sigma once must still pass."""
    report = validate_snapshot(
        _snapshot(), _oscillating_holdout(), OOSValidationConfig()
    )
    assert report.max_abs_z > 3.0
    assert report.breach_fraction <= 0.02
    assert report.passed is True


@pytest.mark.unit
def test_oos_gate_rejects_blown_up_spread() -> None:
    holdout = _oscillating_holdout().copy()
    # Relationship breaks: spread leaves the band and stays out (v1 saw 7.6 sigma)
    holdout.loc[holdout.index[-20:], "A"] = 100.0 * np.exp(8.0 * 0.02)
    report = validate_snapshot(_snapshot(), holdout, OOSValidationConfig())
    assert report.passed is False
    assert report.reason == "broke_in_holdout"
    assert report.max_abs_z > 5.0


@pytest.mark.unit
def test_oos_gate_rejects_persistent_breach() -> None:
    """Spread parked just outside the band is a breakdown, not a tail draw."""
    holdout = _oscillating_holdout().copy()
    n = len(holdout)
    holdout.loc[holdout.index[n // 2 :], "A"] = 100.0 * np.exp(3.5 * 0.02)
    report = validate_snapshot(_snapshot(), holdout, OOSValidationConfig())
    assert report.passed is False
    assert report.reason == "persistent_breach"
    assert report.breach_fraction > 0.02


@pytest.mark.unit
def test_oos_gate_rejects_drift_without_oscillation() -> None:
    idx = pd.date_range("2026-02-01", periods=120, freq="1h", tz="UTC")
    ramp = np.linspace(0.0, 2.0 * 0.02, 120)
    holdout = pd.DataFrame(
        {
            "A": 100.0 * np.exp(ramp),
            "B": np.full(120, 100.0),
            "C": np.full(120, 100.0),
        },
        index=idx,
    )
    report = validate_snapshot(
        _snapshot(),
        holdout,
        OOSValidationConfig(max_abs_z=99.0, max_breach_fraction=1.0),
    )
    assert report.passed is False
    assert report.reason == "drift_not_oscillation"


@pytest.mark.unit
def test_oos_gate_rejects_missing_or_short_holdout() -> None:
    cfg = OOSValidationConfig()
    assert validate_snapshot(_snapshot(), pd.DataFrame(), cfg).reason == (
        "insufficient_holdout"
    )
    assert (
        validate_snapshot(
            _snapshot(assets=("A", "B", "ZZZ")), _oscillating_holdout(), cfg
        ).reason
        == "insufficient_holdout"
    )


@pytest.mark.unit
def test_discover_validated_never_peeks_past_as_of(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    idx = pd.date_range("2026-01-01", periods=24 * 70, freq="1h", tz="UTC")
    rng = np.random.default_rng(3)
    base = np.cumsum(rng.normal(0, 0.005, len(idx))) + 4.6
    closes = pd.DataFrame(
        {
            "S1USDT": np.exp(base),
            "S2USDT": np.exp(base + rng.normal(0, 0.002, len(idx))),
            "S3USDT": np.exp(base + rng.normal(0, 0.002, len(idx))),
        },
        index=idx,
    )
    as_of = idx[-1].to_pydatetime() + timedelta(hours=1)
    fit_cutoff = as_of - timedelta(days=20)

    seen: list[int] = []

    def _fake_analyze(prices_dict, available_symbols, lookback_days, config):
        # The Johansen fit must not see the held-out tail either
        seen.append(len(next(iter(prices_dict.values()))))
        return []

    monkeypatch.setattr(
        "src.basket_backtest.discover_at.analyze_baskets_sync", _fake_analyze
    )
    survivors, discovery_end, reports = discover_validated_at(
        closes,
        as_of,
        discovery_config=BasketDiscoveryConfig(basket_size=3),
        validation_config=OOSValidationConfig(validation_days=20),
        lookback_days=60,
        universe=["S1USDT", "S2USDT", "S3USDT"],
    )
    assert survivors == []
    assert reports == []
    assert discovery_end < fit_cutoff
    # Fit window is 40d of hourly bars, not the full 60d lookback
    assert seen and seen[0] <= 24 * 41


@pytest.mark.unit
def test_discover_validated_requires_room_to_fit() -> None:
    with pytest.raises(ValueError, match="widen the lookback"):
        discover_validated_at(
            pd.DataFrame(),
            _utc(2026, 3, 1),
            discovery_config=BasketDiscoveryConfig(basket_size=3),
            validation_config=OOSValidationConfig(validation_days=40),
            lookback_days=60,
        )


@pytest.mark.unit
def test_random_control_produces_comparable_trades() -> None:
    idx = pd.date_range("2026-01-01", periods=24 * 100, freq="1h", tz="UTC")
    rng = np.random.default_rng(11)
    cols = {}
    base = np.cumsum(rng.normal(0, 0.004, len(idx))) + 4.6
    for i in range(6):
        cols[f"S{i}USDT"] = np.exp(base + np.cumsum(rng.normal(0, 0.003, len(idx))))
    closes = pd.DataFrame(cols, index=idx)
    as_ofs = [idx[24 * 70].to_pydatetime()]
    cfg = BasketStrategyConfig(
        zscore_entry=1.5,
        zscore_exit=0.5,
        zscore_stop=3.5,
        zscore_stop_min_headroom=0.4,
        commission_rate=0.0005,
        min_profit_margin_pct=0.0,
    )
    trades = run_random_control(
        closes,
        as_ofs,
        strategy_cfg=cfg,
        lookback_days=60,
        horizon_days=14,
        baskets_per_fold=6,
        budget_usd=300.0,
        seed=5,
    )
    # Null must be reproducible and go through the same close-reason machinery
    assert all(len(t.assets) == 3 for t in trades)
    valid = {
        PositionCloseReason.MEAN_REVERSION.value,
        PositionCloseReason.ZSCORE_STOP.value,
        PositionCloseReason.HOLDING_PERIOD_EXCEEDED.value,
        "NEVER_REVERTED",
    }
    assert all(t.close_reason in valid for t in trades)
    again = run_random_control(
        closes,
        as_ofs,
        strategy_cfg=cfg,
        lookback_days=60,
        horizon_days=14,
        baskets_per_fold=6,
        budget_usd=300.0,
        seed=5,
    )
    assert [t.pnl_usd for t in trades] == [t.pnl_usd for t in again]


@pytest.mark.unit
def test_metrics_reports_cost_bar() -> None:
    from src.basket_backtest.models import SimTrade

    trades = [
        SimTrade(
            assets=("A", "B", "C"),
            as_of=_utc(2026, 1, 1),
            entry_ts=_utc(2026, 1, 1, 1),
            exit_ts=_utc(2026, 1, 1, 5),
            entry_z=2.8,
            exit_z=0.2,
            close_reason=PositionCloseReason.MEAN_REVERSION.value,
            pnl_usd=-0.30,
            hold_hours=4.0,
            half_life_hours=10.0,
        )
    ]
    m = aggregate_metrics(trades, commission_rate=0.0005, budget_usd=300.0)
    assert m["cost_per_trade_usd"] == pytest.approx(0.30)
    # net -0.30 with 0.30 of fees means gross is flat -> cannot beat the bar
    assert m["gross_pnl_usd"] == pytest.approx(0.0)
    assert m["beats_cost_bar"] is False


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
