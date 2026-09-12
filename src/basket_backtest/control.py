"""Random-basket null for the walk-forward harness (ADR-028 D7).

Any discovery filter has to beat chance, not just break even. This
builds random triples with a naive OLS hedge on the same folds, same
universe, and same live gates, so every result can be read against a
null instead of against zero.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import List, Mapping, Optional, Sequence

import numpy as np
import pandas as pd  # type: ignore[import-untyped]

from src.basket_backtest.data import (
    ensure_utc,
    slice_closes_before,
    slice_forward_window,
)
from src.basket_backtest.models import FrozenBasketSnapshot, SimTrade
from src.basket_backtest.simulate import simulate_frozen_basket
from src.basket_discovery.engine import _compute_half_life
from src.services.basket_strategy_service import BasketStrategyConfig

_HL_FLOOR, _HL_CEIL = 1.0, 28.0


def random_ols_snapshot(
    window: pd.DataFrame,
    assets: Sequence[str],
    as_of: datetime,
    lookback_days: int,
) -> Optional[FrozenBasketSnapshot]:
    """Hedge ``assets[0]`` on the rest by OLS on log prices (no Johansen)."""
    frame = window.loc[:, list(assets)].ffill().dropna(how="any")
    if len(frame) < 48:
        return None
    lp = np.log(frame.to_numpy(dtype=float))
    design = np.column_stack([lp[:, 1:], np.ones(len(lp))])
    beta, *_ = np.linalg.lstsq(design, lp[:, 0], rcond=None)
    weights = np.concatenate([[1.0], -beta[:-1]])

    spread = lp @ weights
    std = float(np.std(spread))
    if std <= 0:
        return None

    half_life = _compute_half_life(spread, "1h")
    if not np.isfinite(half_life):
        half_life = _HL_CEIL
    half_life = float(np.clip(half_life, _HL_FLOOR, _HL_CEIL))

    return FrozenBasketSnapshot(
        assets=tuple(assets),
        weights=tuple(weights.tolist()),
        spread_mean=float(np.mean(spread)),
        spread_std=std,
        half_life_hours=half_life,
        as_of=ensure_utc(as_of),
        lookback_days=lookback_days,
    )


def run_random_control(
    closes: pd.DataFrame,
    as_ofs: Sequence[datetime],
    *,
    strategy_cfg: BasketStrategyConfig,
    lookback_days: int,
    horizon_days: int,
    baskets_per_fold: int,
    basket_size: int = 3,
    budget_usd: float = 300.0,
    universe_per_fold: Optional[Mapping[datetime, Sequence[str]]] = None,
    seed: int = 7,
) -> List[SimTrade]:
    """Simulate random triples through the identical entry/exit gates."""
    rng = np.random.default_rng(seed)
    trades: List[SimTrade] = []

    for as_of in as_ofs:
        as_of = ensure_utc(as_of)
        window = slice_closes_before(closes, as_of, lookback_days=lookback_days)
        if window.empty:
            continue

        pool = (
            list(universe_per_fold.get(as_of, []))
            if universe_per_fold is not None
            else list(window.columns)
        )
        pool = [
            s
            for s in pool
            if s in window.columns and window[s].notna().sum() > 200
        ]
        if len(pool) < basket_size:
            continue

        forward = slice_forward_window(
            closes, as_of, as_of + timedelta(days=horizon_days)
        )
        for _ in range(baskets_per_fold):
            assets = [str(s) for s in rng.choice(pool, basket_size, replace=False)]
            snapshot = random_ols_snapshot(window, assets, as_of, lookback_days)
            if snapshot is None:
                continue
            trades.extend(
                simulate_frozen_basket(
                    forward,
                    snapshot,
                    strategy_cfg,
                    budget_usd=budget_usd,
                    one_trade=True,
                )
            )

    return trades
