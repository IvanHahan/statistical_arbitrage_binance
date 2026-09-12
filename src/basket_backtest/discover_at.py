"""No-peek discovery at as-of ``T`` (ADR-028 D2)."""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional, Sequence

import pandas as pd  # type: ignore[import-untyped]

from src.basket_backtest.data import ensure_utc, slice_closes_before
from src.basket_backtest.models import FrozenBasketSnapshot
from src.basket_discovery.engine import analyze_baskets_sync
from src.basket_discovery.models import BasketDiscoveryConfig
from src.utils.logging import logger


def discover_baskets_at(
    closes: pd.DataFrame,
    as_of: datetime,
    *,
    discovery_config: BasketDiscoveryConfig,
    lookback_days: Optional[int] = None,
    universe: Optional[Sequence[str]] = None,
) -> tuple[List[FrozenBasketSnapshot], datetime]:
    """Run ``analyze_baskets_sync`` on closes strictly before ``as_of``.

    Returns ``(snapshots, discovery_end)`` where ``discovery_end`` is the
    last bar timestamp used (always ``< as_of``). Empty list if too little
    data.
    """
    as_of = ensure_utc(as_of)
    lb = lookback_days if lookback_days is not None else discovery_config.lookback_days
    window = slice_closes_before(closes, as_of, lookback_days=lb)

    if window.empty:
        logger.warning("discover_at {}: empty lookback window", as_of.isoformat())
        return [], as_of

    discovery_end = ensure_utc(window.index.max().to_pydatetime())
    if discovery_end >= as_of:
        raise AssertionError(
            f"no-peek violated: discovery_end={discovery_end} >= as_of={as_of}"
        )

    if universe is not None:
        cols = [s for s in universe if s in window.columns]
    else:
        cols = list(window.columns)

    # Drop columns that are all-NaN in the window
    usable = [c for c in cols if int(window[c].notna().sum()) >= 10]
    if len(usable) < discovery_config.basket_size:
        logger.warning(
            "discover_at {}: only {} usable symbols (need {})",
            as_of.isoformat(),
            len(usable),
            discovery_config.basket_size,
        )
        return [], discovery_end

    # Forward-fill small gaps then drop remaining NaN rows for Johansen
    aligned = window[usable].ffill().dropna(how="any")
    if len(aligned) < 24:
        logger.warning(
            "discover_at {}: only {} aligned bars after dropna",
            as_of.isoformat(),
            len(aligned),
        )
        return [], discovery_end

    discovery_end = ensure_utc(aligned.index.max().to_pydatetime())
    if discovery_end >= as_of:
        raise AssertionError(
            f"no-peek violated after align: "
            f"discovery_end={discovery_end} >= as_of={as_of}"
        )

    prices_dict = {sym: aligned[sym].astype(float).tolist() for sym in usable}
    raw = analyze_baskets_sync(
        prices_dict,
        list(usable),
        lb,
        discovery_config,
    )

    snapshots: List[FrozenBasketSnapshot] = []
    for row in raw:
        assets = tuple(row["assets"])
        weights = tuple(float(x) for x in row["cointegrating_vector"])
        snapshots.append(
            FrozenBasketSnapshot(
                assets=assets,
                weights=weights,
                spread_mean=float(row["spread_mean"]),
                spread_std=float(row["spread_std"]),
                half_life_hours=float(row["half_life_hours"]),
                as_of=as_of,
                lookback_days=lb,
                trace_pvalue=float(row.get("trace_pvalue", 0.0)),
                correlation=float(row.get("correlation", 0.0)),
            )
        )

    logger.info(
        "discover_at {}: {} baskets (universe={}, bars={}, end={})",
        as_of.date().isoformat(),
        len(snapshots),
        len(usable),
        len(aligned),
        discovery_end.isoformat(),
    )
    return snapshots, discovery_end
