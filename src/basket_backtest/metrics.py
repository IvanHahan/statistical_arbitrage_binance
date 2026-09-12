"""Summary metrics for walk-forward basket backtests (ADR-028 D4)."""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, Iterable, List, Sequence

from src.basket_backtest.models import SimTrade
from src.domain import PositionCloseReason


def aggregate_metrics(trades: Sequence[SimTrade]) -> Dict[str, Any]:
    """Compute MR hit-rate, close-reason mix, PnL, symbol concentration."""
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

    return {
        "n_trades": n,
        "mr_hit_rate": mr / n,
        "close_reason_counts": dict(reasons),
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
