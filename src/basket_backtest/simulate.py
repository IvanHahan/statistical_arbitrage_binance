"""Pure bar-loop simulation of a frozen basket (ADR-028 D3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional

import numpy as np
import pandas as pd  # type: ignore[import-untyped]

from src.basket_backtest.models import FrozenBasketSnapshot, SimTrade
from src.domain import PositionCloseReason
from src.services.basket_strategy_service import BasketStrategyConfig


@dataclass
class _OpenPos:
    entry_ts: datetime
    entry_z: float
    entry_prices: np.ndarray
    direction: int  # -1 if entered on +z (short spread), else +1


def _spread_z(
    prices: np.ndarray,
    weights: np.ndarray,
    mean: float,
    std: float,
) -> float:
    if std <= 0 or np.any(prices <= 0):
        return float("nan")
    spread = float(np.dot(weights, np.log(prices)))
    return (spread - mean) / std


def _is_profitable(
    z: float,
    snapshot: FrozenBasketSnapshot,
    config: BasketStrategyConfig,
) -> bool:
    z_change = abs(z) - config.zscore_exit
    expected_spread_change = z_change * snapshot.spread_std
    w = np.array(snapshot.weights, dtype=float)
    total_abs_w = float(np.sum(np.abs(w)))
    expected_profit_pct = (
        expected_spread_change / total_abs_w if total_abs_w > 0 else 0.0
    )
    min_required = 2 * config.commission_rate + config.min_profit_margin_pct
    return bool(expected_profit_pct > min_required)


def _should_enter(
    z: float,
    snapshot: FrozenBasketSnapshot,
    config: BasketStrategyConfig,
) -> bool:
    if abs(z) <= config.zscore_entry:
        return False
    if config.zscore_stop is not None and abs(z) >= config.zscore_stop:
        return False
    min_headroom = config.zscore_stop_min_headroom
    if (
        config.zscore_stop is not None
        and min_headroom is not None
        and (config.zscore_stop - abs(z)) < min_headroom
    ):
        return False
    return _is_profitable(z, snapshot, config)


def _should_zscore_stop(
    z: float,
    entry_z: float,
    config: BasketStrategyConfig,
) -> bool:
    if config.zscore_stop is not None and abs(z) >= config.zscore_stop:
        return True
    expansion = config.zscore_adverse_expansion
    if expansion is None:
        return False
    if entry_z > 0 and z > entry_z:
        return bool((z - entry_z) >= expansion)
    if entry_z < 0 and z < entry_z:
        return bool((entry_z - z) >= expansion)
    return False


def _pnl_usd(
    entry_prices: np.ndarray,
    exit_prices: np.ndarray,
    weights: np.ndarray,
    direction: int,
    *,
    budget_usd: float,
    commission_rate: float,
) -> float:
    """Dollar PnL from weighted notional legs + round-trip commission."""
    abs_w = np.abs(weights)
    total = float(np.sum(abs_w))
    if total <= 0 or budget_usd <= 0:
        return 0.0
    ratios = abs_w / total
    pnl = 0.0
    for i in range(len(weights)):
        if entry_prices[i] <= 0 or exit_prices[i] <= 0:
            continue
        notional = budget_usd * float(ratios[i])
        # direction * w[i] > 0 → long the leg
        long_leg = (direction * weights[i]) > 0
        ret = (exit_prices[i] - entry_prices[i]) / entry_prices[i]
        pnl += notional * ret if long_leg else notional * (-ret)
    # Round-trip commission on full notional
    pnl -= 2.0 * commission_rate * budget_usd
    return float(pnl)


def simulate_frozen_basket(
    prices: pd.DataFrame,
    snapshot: FrozenBasketSnapshot,
    strategy_cfg: BasketStrategyConfig,
    *,
    budget_usd: float = 300.0,
    one_trade: bool = True,
) -> List[SimTrade]:
    """Simulate entry/exit on forward closes with frozen mean/std.

    ``prices`` must contain columns for every asset in ``snapshot.assets``
    and a DatetimeIndex (UTC). At most one open position at a time; when
    ``one_trade`` is True, stop after the first closed trade (fold default).
    """
    assets = snapshot.assets
    missing = [a for a in assets if a not in prices.columns]
    if missing:
        return []

    frame = prices.loc[:, list(assets)].dropna(how="any")
    if frame.empty:
        return []

    w = np.array(snapshot.weights, dtype=float)
    mean = snapshot.spread_mean
    std = snapshot.spread_std
    max_hold_hours = snapshot.half_life_hours * strategy_cfg.half_life_multiplier

    trades: List[SimTrade] = []
    open_pos: Optional[_OpenPos] = None
    traded = False

    for ts, row in frame.iterrows():
        bar_ts = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
        if bar_ts.tzinfo is None:
            bar_ts = bar_ts.replace(tzinfo=timezone.utc)
        px = row.to_numpy(dtype=float)
        z = _spread_z(px, w, mean, std)
        if np.isnan(z):
            continue

        if open_pos is not None:
            hold_h = (bar_ts - open_pos.entry_ts).total_seconds() / 3600.0
            reason: Optional[str] = None
            if abs(z) < strategy_cfg.zscore_exit:
                reason = PositionCloseReason.MEAN_REVERSION.value
            elif _should_zscore_stop(z, open_pos.entry_z, strategy_cfg):
                reason = PositionCloseReason.ZSCORE_STOP.value
            elif hold_h >= max_hold_hours:
                reason = PositionCloseReason.HOLDING_PERIOD_EXCEEDED.value

            if reason is not None:
                pnl = _pnl_usd(
                    open_pos.entry_prices,
                    px,
                    w,
                    open_pos.direction,
                    budget_usd=budget_usd,
                    commission_rate=strategy_cfg.commission_rate,
                )
                trades.append(
                    SimTrade(
                        assets=assets,
                        as_of=snapshot.as_of,
                        entry_ts=open_pos.entry_ts,
                        exit_ts=bar_ts,
                        entry_z=open_pos.entry_z,
                        exit_z=z,
                        close_reason=reason,
                        pnl_usd=pnl,
                        hold_hours=hold_h,
                        half_life_hours=snapshot.half_life_hours,
                        weights=snapshot.weights,
                    )
                )
                open_pos = None
                traded = True
                if one_trade:
                    break
            continue

        if one_trade and traded:
            break

        if _should_enter(z, snapshot, strategy_cfg):
            open_pos = _OpenPos(
                entry_ts=bar_ts,
                entry_z=z,
                entry_prices=px.copy(),
                direction=-1 if z > 0 else 1,
            )

    # Still open at end of horizon → never reverted within H
    if open_pos is not None:
        last_ts = frame.index[-1]
        bar_ts = (
            last_ts.to_pydatetime() if hasattr(last_ts, "to_pydatetime") else last_ts
        )
        if bar_ts.tzinfo is None:
            bar_ts = bar_ts.replace(tzinfo=timezone.utc)
        px = frame.iloc[-1].to_numpy(dtype=float)
        z = _spread_z(px, w, mean, std)
        hold_h = (bar_ts - open_pos.entry_ts).total_seconds() / 3600.0
        pnl = _pnl_usd(
            open_pos.entry_prices,
            px,
            w,
            open_pos.direction,
            budget_usd=budget_usd,
            commission_rate=strategy_cfg.commission_rate,
        )
        trades.append(
            SimTrade(
                assets=assets,
                as_of=snapshot.as_of,
                entry_ts=open_pos.entry_ts,
                exit_ts=bar_ts,
                entry_z=open_pos.entry_z,
                exit_z=float(z) if not np.isnan(z) else open_pos.entry_z,
                close_reason="NEVER_REVERTED",
                pnl_usd=pnl,
                hold_hours=hold_h,
                half_life_hours=snapshot.half_life_hours,
                weights=snapshot.weights,
            )
        )

    return trades


def entry_allowed(
    z: float,
    snapshot: FrozenBasketSnapshot,
    strategy_cfg: BasketStrategyConfig,
) -> bool:
    """Public helper for unit tests (mirrors live entry gates)."""
    return _should_enter(z, snapshot, strategy_cfg)
