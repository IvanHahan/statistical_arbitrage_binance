"""Out-of-sample validation gate for discovered baskets (ADR-028 D6).

The v1 walk-forward showed that in-sample half-life carries no forward
information: mean-reversion hit rate was flat (~12%) across every
half-life bucket, and 51% of entries diverged past the z-stop and ran to
a median 7.6 sigma. The mechanism suspected is selection bias — greedy
Johansen runs tens of thousands of tests at ``p<0.01`` and keeps the top
scorers, which manufactures false positives in bulk.

This module splits the lookback into a **fit** slice and a held-out
**validation** slice, both strictly before the as-of ``T``, and keeps
only baskets whose frozen hedge still behaves like a mean-reverting
spread on data the Johansen fit never saw.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd  # type: ignore[import-untyped]
from pydantic import BaseModel, Field

from src.basket_backtest.data import ensure_utc, slice_closes_before
from src.basket_backtest.discover_at import discover_baskets_at
from src.basket_backtest.models import FrozenBasketSnapshot
from src.basket_discovery.engine import _compute_half_life
from src.basket_discovery.models import BasketDiscoveryConfig
from src.utils.logging import logger


class OOSValidationConfig(BaseModel):
    """Hold-out gates applied to a Johansen hedge fit on past-only data."""

    validation_days: int = Field(
        default=30,
        gt=0,
        description=(
            "Held-out slice at the end of the lookback. Johansen fits on "
            "[T-lookback, T-validation_days); gates run on the remainder."
        ),
    )
    max_abs_z: float = Field(
        default=5.0,
        gt=0,
        description=(
            "Reject on an extreme single excursion. Kept loose on purpose: "
            "the max of N draws grows with N, so a genuinely stationary "
            "spread touches 3 sigma routinely over a 720-bar hold-out "
            "(expected max of 720 normals is ~3.2). Broken spreads in the "
            "v1 run sat at a median 7.6 sigma, which is what this catches."
        ),
    )
    breach_z: float = Field(
        default=3.0,
        gt=0,
        description="Level used for the persistent-breach test below.",
    )
    max_breach_fraction: float = Field(
        default=0.02,
        ge=0.0,
        le=1.0,
        description=(
            "Reject if more than this fraction of hold-out bars sit beyond "
            "``breach_z``. Distinguishes 'spread lives outside the band' "
            "(real breakdown) from a normal tail excursion."
        ),
    )
    min_mean_crossings: int = Field(
        default=4,
        ge=0,
        description=(
            "Minimum times the hold-out spread crosses its fit mean. "
            "Separates genuine oscillation from slow drift."
        ),
    )
    max_half_life_ratio: float = Field(
        default=3.0,
        gt=0,
        description=(
            "Reject if hold-out half-life exceeds fit half-life by more "
            "than this factor (unstable time constant)."
        ),
    )
    max_std_ratio: float = Field(
        default=2.5,
        gt=0,
        description=(
            "Reject if hold-out spread std exceeds fit std by more than "
            "this factor (variance regime change)."
        ),
    )


@dataclass
class OOSReport:
    """Per-basket gate outcome, kept for diagnostics."""

    assets: Tuple[str, ...]
    passed: bool
    reason: str
    max_abs_z: float
    mean_crossings: int
    half_life_ratio: float
    std_ratio: float
    breach_fraction: float = 0.0


def _frozen_spread(prices: pd.DataFrame, weights: Sequence[float]) -> np.ndarray:
    w = np.asarray(weights, dtype=float)
    log_prices: np.ndarray = np.asarray(prices.to_numpy(dtype=float))
    spread: np.ndarray = np.log(log_prices) @ w
    return spread


def validate_snapshot(
    snapshot: FrozenBasketSnapshot,
    holdout: pd.DataFrame,
    config: OOSValidationConfig,
) -> OOSReport:
    """Apply hold-out gates to one frozen hedge.

    ``snapshot`` carries the fit-window mean/std/half-life; ``holdout``
    holds closes the Johansen fit never saw.
    """
    assets = snapshot.assets
    missing = [a for a in assets if a not in holdout.columns]
    frame = (
        pd.DataFrame()
        if missing
        else holdout.loc[:, list(assets)].ffill().dropna(how="any")
    )
    if frame.empty or len(frame) < max(4, config.min_mean_crossings + 1):
        return OOSReport(assets, False, "insufficient_holdout", 0.0, 0, 0.0, 0.0)

    if snapshot.spread_std <= 0:
        return OOSReport(assets, False, "degenerate_fit_std", 0.0, 0, 0.0, 0.0)
    spread = _frozen_spread(frame, snapshot.weights)

    z = (spread - snapshot.spread_mean) / snapshot.spread_std
    abs_z = np.abs(z)
    max_abs_z = float(np.max(abs_z))
    breach_fraction = float(np.mean(abs_z > config.breach_z))
    centered = spread - snapshot.spread_mean
    signs = np.sign(centered)
    nonzero = signs[signs != 0]
    crossings = int(np.count_nonzero(np.diff(nonzero) != 0)) if nonzero.size else 0

    holdout_std = float(np.std(spread))
    std_ratio = holdout_std / snapshot.spread_std

    holdout_hl = _compute_half_life(spread, "1h")
    hl_ratio = (
        float("inf")
        if not np.isfinite(holdout_hl) or snapshot.half_life_hours <= 0
        else holdout_hl / snapshot.half_life_hours
    )

    reason = "pass"
    if max_abs_z > config.max_abs_z:
        reason = "broke_in_holdout"
    elif breach_fraction > config.max_breach_fraction:
        reason = "persistent_breach"
    elif crossings < config.min_mean_crossings:
        reason = "drift_not_oscillation"
    elif not np.isfinite(hl_ratio) or hl_ratio > config.max_half_life_ratio:
        reason = "half_life_unstable"
    elif std_ratio > config.max_std_ratio:
        reason = "variance_regime_change"

    return OOSReport(
        assets=assets,
        passed=reason == "pass",
        reason=reason,
        max_abs_z=max_abs_z,
        mean_crossings=crossings,
        half_life_ratio=hl_ratio if np.isfinite(hl_ratio) else -1.0,
        std_ratio=std_ratio,
        breach_fraction=breach_fraction,
    )


def _restat_on_full_lookback(
    snapshot: FrozenBasketSnapshot,
    closes: pd.DataFrame,
    as_of: datetime,
    lookback_days: int,
) -> Optional[FrozenBasketSnapshot]:
    """Re-freeze mean/std on the whole lookback, keeping hold-out weights.

    All bars used stay strictly before ``as_of``, so this does not peek.
    The weights are the ones validated out-of-sample; only the z-scoring
    statistics widen to the full history the live strategy would have.
    """
    window = slice_closes_before(closes, as_of, lookback_days=lookback_days)
    missing = [a for a in snapshot.assets if a not in window.columns]
    if missing:
        return None
    frame = window.loc[:, list(snapshot.assets)].ffill().dropna(how="any")
    if len(frame) < 24:
        return None
    spread = _frozen_spread(frame, snapshot.weights)
    std = float(np.std(spread))
    if std <= 0:
        return None
    return FrozenBasketSnapshot(
        assets=snapshot.assets,
        weights=snapshot.weights,
        spread_mean=float(np.mean(spread)),
        spread_std=std,
        half_life_hours=snapshot.half_life_hours,
        as_of=ensure_utc(as_of),
        lookback_days=lookback_days,
        trace_pvalue=snapshot.trace_pvalue,
        correlation=snapshot.correlation,
    )


def discover_validated_at(
    closes: pd.DataFrame,
    as_of: datetime,
    *,
    discovery_config: BasketDiscoveryConfig,
    validation_config: OOSValidationConfig,
    lookback_days: int,
    universe: Optional[Sequence[str]] = None,
) -> tuple[List[FrozenBasketSnapshot], datetime, List[OOSReport]]:
    """Fit Johansen on the early lookback, gate on the held-out tail.

    Returns ``(surviving_snapshots, discovery_end, reports)``. The fit
    never sees the hold-out slice, and neither ever sees bars at or after
    ``as_of``.
    """
    as_of = ensure_utc(as_of)
    val_days = validation_config.validation_days
    fit_days = lookback_days - val_days
    if fit_days < val_days:
        raise ValueError(
            f"lookback_days={lookback_days} leaves only {fit_days}d to fit "
            f"against {val_days}d of validation; widen the lookback."
        )

    fit_end = as_of - timedelta(days=val_days)
    candidates, discovery_end = discover_baskets_at(
        closes,
        fit_end,
        discovery_config=discovery_config,
        lookback_days=fit_days,
        universe=universe,
    )

    holdout = closes.loc[(closes.index >= fit_end) & (closes.index < as_of)]
    survivors: List[FrozenBasketSnapshot] = []
    reports: List[OOSReport] = []
    for cand in candidates:
        report = validate_snapshot(cand, holdout, validation_config)
        reports.append(report)
        if not report.passed:
            continue
        restated = _restat_on_full_lookback(cand, closes, as_of, lookback_days)
        if restated is not None:
            survivors.append(restated)

    if reports:
        rejects: dict[str, int] = {}
        for r in reports:
            if not r.passed:
                rejects[r.reason] = rejects.get(r.reason, 0) + 1
        logger.info(
            "oos_gate {}: {}/{} survived (fit={}d holdout={}d, rejects={})",
            as_of.date().isoformat(),
            len(survivors),
            len(candidates),
            fit_days,
            val_days,
            rejects or "none",
        )

    return survivors, discovery_end, reports
