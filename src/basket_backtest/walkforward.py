"""Walk-forward orchestration (ADR-028)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

import pandas as pd  # type: ignore[import-untyped]

from src.basket_backtest.data import (
    ensure_utc,
    slice_forward_window,
    top_symbols_by_lookback_volume,
)
from src.basket_backtest.discover_at import discover_baskets_at
from src.basket_backtest.metrics import aggregate_metrics
from src.basket_backtest.models import FoldResult, SimTrade, WalkForwardResult
from src.basket_backtest.simulate import simulate_frozen_basket
from src.basket_discovery.models import BasketDiscoveryConfig
from src.services.basket_strategy_service import BasketStrategyConfig
from src.utils.logging import logger


def iter_as_of_dates(
    start: datetime,
    end: datetime,
    *,
    step_days: int,
    to_now: bool = False,
) -> List[datetime]:
    """Generate fold as-of timestamps (UTC midnights) from start to end."""
    start = ensure_utc(start).replace(hour=0, minute=0, second=0, microsecond=0)
    end = ensure_utc(end)
    now = datetime.now(timezone.utc)
    if to_now:
        end = max(end, now)
    out: List[datetime] = []
    t = start
    while t < end:
        out.append(t)
        t = t + timedelta(days=step_days)
    return out


def run_walkforward(
    closes: pd.DataFrame,
    *,
    strategy_cfg: BasketStrategyConfig,
    discovery_cfg: BasketDiscoveryConfig,
    start: datetime,
    end: datetime,
    lookback_days: int,
    horizon_days: int,
    step_days: int = 7,
    top_k: Optional[int] = None,
    volumes: Optional[pd.DataFrame] = None,
    fixed_universe: Optional[Sequence[str]] = None,
    budget_usd: float = 300.0,
    max_baskets_per_fold: Optional[int] = None,
    to_now: bool = False,
) -> WalkForwardResult:
    """Discover at each ``T`` on past-only data; simulate ``[T, T+H)``.

    Universe per fold: ``fixed_universe`` if given, else top-``top_k`` by
    lookback volume (requires ``volumes``), else all close columns.
    """
    # ADR-028 D4 / plan: no denylist in v1 — clear exclude lists so results
    # stay data-driven (YAML may still carry live denylists).
    discovery_cfg = discovery_cfg.model_copy(update={"exclude_symbols": []})
    strategy_cfg = strategy_cfg.model_copy(update={"exclude_symbols": []})

    as_ofs = iter_as_of_dates(start, end, step_days=step_days, to_now=to_now)
    if not as_ofs:
        return WalkForwardResult(
            folds=[],
            trades=[],
            metrics=aggregate_metrics([]),
            config_snapshot=_config_snapshot(
                strategy_cfg, discovery_cfg, lookback_days, horizon_days, step_days
            ),
        )

    cap = max_baskets_per_fold or discovery_cfg.max_baskets
    folds: List[FoldResult] = []
    all_trades: List[SimTrade] = []

    for as_of in as_ofs:
        horizon_end = as_of + timedelta(days=horizon_days)
        if fixed_universe is not None:
            universe = list(fixed_universe)
        elif volumes is not None and top_k is not None:
            universe = top_symbols_by_lookback_volume(
                volumes,
                as_of,
                lookback_days=lookback_days,
                top_k=top_k,
            )
        else:
            universe = list(closes.columns)
            if top_k is not None:
                universe = universe[:top_k]

        snapshots, discovery_end = discover_baskets_at(
            closes,
            as_of,
            discovery_config=discovery_cfg,
            lookback_days=lookback_days,
            universe=universe,
        )
        snapshots = snapshots[:cap]

        fwd = slice_forward_window(closes, as_of, horizon_end)
        fold_trades: List[SimTrade] = []
        for snap in snapshots:
            fold_trades.extend(
                simulate_frozen_basket(
                    fwd,
                    snap,
                    strategy_cfg,
                    budget_usd=budget_usd,
                    one_trade=True,
                )
            )

        folds.append(
            FoldResult(
                as_of=as_of,
                discovery_end=discovery_end,
                n_discovered=len(snapshots),
                trades=fold_trades,
                baskets=snapshots,
            )
        )
        all_trades.extend(fold_trades)
        logger.info(
            "fold {}: discovered={} trades={} horizon_end={}",
            as_of.date().isoformat(),
            len(snapshots),
            len(fold_trades),
            horizon_end.date().isoformat(),
        )

    metrics = aggregate_metrics(all_trades)
    metrics["n_folds"] = len(folds)
    metrics["folds_with_discovery"] = sum(1 for f in folds if f.n_discovered > 0)
    return WalkForwardResult(
        folds=folds,
        trades=all_trades,
        metrics=metrics,
        config_snapshot=_config_snapshot(
            strategy_cfg, discovery_cfg, lookback_days, horizon_days, step_days
        ),
    )


def _config_snapshot(
    strategy_cfg: BasketStrategyConfig,
    discovery_cfg: BasketDiscoveryConfig,
    lookback_days: int,
    horizon_days: int,
    step_days: int,
) -> Dict[str, Any]:
    return {
        "strategy": strategy_cfg.model_dump(),
        "discovery": discovery_cfg.model_dump(),
        "lookback_days": lookback_days,
        "horizon_days": horizon_days,
        "step_days": step_days,
    }
