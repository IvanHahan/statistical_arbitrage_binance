"""Shared dataclasses for the offline basket walk-forward backtest."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Tuple


@dataclass(frozen=True)
class FrozenBasketSnapshot:
    """Hedge frozen at discovery as-of ``T`` (no forward re-estimation)."""

    assets: Tuple[str, ...]
    weights: Tuple[float, ...]
    spread_mean: float
    spread_std: float
    half_life_hours: float
    as_of: datetime
    lookback_days: int
    trace_pvalue: float = 0.0
    correlation: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["assets"] = list(self.assets)
        d["weights"] = list(self.weights)
        d["as_of"] = self.as_of.isoformat()
        return d


@dataclass
class SimTrade:
    """One simulated round-trip on a frozen basket within a fold."""

    assets: Tuple[str, ...]
    as_of: datetime
    entry_ts: datetime
    exit_ts: datetime
    entry_z: float
    exit_z: float
    close_reason: str
    pnl_usd: float
    hold_hours: float
    half_life_hours: float
    weights: Tuple[float, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "assets": list(self.assets),
            "as_of": self.as_of.isoformat(),
            "entry_ts": self.entry_ts.isoformat(),
            "exit_ts": self.exit_ts.isoformat(),
            "entry_z": self.entry_z,
            "exit_z": self.exit_z,
            "close_reason": self.close_reason,
            "pnl_usd": self.pnl_usd,
            "hold_hours": self.hold_hours,
            "half_life_hours": self.half_life_hours,
            "weights": list(self.weights),
        }


@dataclass
class FoldResult:
    """Discovery + simulation outcome for a single as-of ``T``."""

    as_of: datetime
    discovery_end: datetime
    n_discovered: int
    trades: List[SimTrade] = field(default_factory=list)
    baskets: List[FrozenBasketSnapshot] = field(default_factory=list)


@dataclass
class WalkForwardResult:
    """Aggregated walk-forward run."""

    folds: List[FoldResult]
    trades: List[SimTrade]
    metrics: Dict[str, Any]
    config_snapshot: Dict[str, Any] = field(default_factory=dict)
