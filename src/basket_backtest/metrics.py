"""Summary metrics for walk-forward basket backtests (ADR-028 D4)."""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, Iterable, List, Sequence

from src.basket_backtest.models import SimTrade
from src.domain import PositionCloseReason


def aggregate_metrics(
    trades: Sequence[SimTrade],
    *,
    commission_rate: float | None = None,
    budget_usd: float | None = None,
) -> Dict[str, Any]:
    """Compute MR hit-rate, close-reason mix, PnL, symbol concentration.

    When ``commission_rate`` and ``budget_usd`` are given, the summary also
    reports gross PnL and the per-trade cost bar. The v1 run showed net
    losses on ~breakeven gross, so the decision metric is gross per trade
    versus round-trip cost — not net alone.
    """
    n = len(trades)
    if n == 0:
        return {
            "n_trades": 0,
            "mr_hit_rate": None,
            "close_reason_counts": {},
            "total_pnl_usd": 0.0,
            "mean_pnl_usd": None,
            "mean_hold_hours": None,
            "symbol_counts": {},
            "top_symbols": [],
        }

    reasons = Counter(t.close_reason for t in trades)
    mr = reasons.get(PositionCloseReason.MEAN_REVERSION.value, 0)
    symbol_counts: Counter[str] = Counter()
    for t in trades:
        for a in t.assets:
            symbol_counts[a] += 1

    pnls = [t.pnl_usd for t in trades]
    holds = [t.hold_hours for t in trades]
    top_symbols = [
        {"symbol": s, "count": c} for s, c in symbol_counts.most_common(20)
    ]

    cost_metrics: Dict[str, Any] = {}
    if commission_rate is not None and budget_usd is not None:
        cost_per_trade = 2.0 * commission_rate * budget_usd
        gross = float(sum(pnls)) + n * cost_per_trade
        cost_metrics = {
            "gross_pnl_usd": gross,
            "gross_per_trade_usd": gross / n,
            "cost_per_trade_usd": cost_per_trade,
            "total_commission_usd": n * cost_per_trade,
            "beats_cost_bar": (gross / n) > cost_per_trade,
        }

    return {
        "n_trades": n,
        "mr_hit_rate": mr / n,
        "close_reason_counts": dict(reasons),
        **cost_metrics,
        "z_stop_rate": reasons.get(PositionCloseReason.ZSCORE_STOP.value, 0) / n,
        "never_reverted_rate": reasons.get("NEVER_REVERTED", 0) / n,
        "holding_exceeded_rate": reasons.get(
            PositionCloseReason.HOLDING_PERIOD_EXCEEDED.value, 0
        )
        / n,
        "total_pnl_usd": float(sum(pnls)),
        "mean_pnl_usd": float(sum(pnls) / n),
        "mean_hold_hours": float(sum(holds) / n),
        "symbol_counts": dict(symbol_counts),
        "top_symbols": top_symbols,
        "win_rate": sum(1 for p in pnls if p > 0) / n,
    }


def trades_to_rows(trades: Iterable[SimTrade]) -> List[Dict[str, Any]]:
    """Flatten trades for CSV export."""
    return [t.to_dict() for t in trades]
