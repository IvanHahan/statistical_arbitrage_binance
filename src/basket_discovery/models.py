"""Data models for the basket discovery engine (ADR-016)."""

from dataclasses import dataclass
from datetime import datetime
from typing import Tuple

from pydantic import BaseModel, Field


@dataclass
class DiscoveredBasket:
    """A cointegrated basket discovered by BasketDiscoveryEngine.

    The basket is a triple (k=3 per ADR-016 D2) of assets with a
    cointegrating vector ``w`` such that ``w · log(prices)`` is
    stationary.  The live strategy computes ``spread = w ·
    log(current_prices)`` and z-scores it against ``spread_mean`` /
    ``spread_std`` (stored at discovery time).
    """

    assets: Tuple[str, ...]
    cointegrating_vector: Tuple[float, ...]
    spread_mean: float
    spread_std: float
    half_life_hours: float
    trace_pvalue: float
    correlation: float
    discovered_at: datetime
    expires_at: datetime
    lookback_days: int
    auto_selected: bool = False

    def to_dict(self) -> dict:
        """Serialize to a JSON-friendly dict with ISO datetimes."""
        return {
            "assets": list(self.assets),
            "cointegrating_vector": list(self.cointegrating_vector),
            "spread_mean": self.spread_mean,
            "spread_std": self.spread_std,
            "half_life_hours": self.half_life_hours,
            "trace_pvalue": self.trace_pvalue,
            "correlation": self.correlation,
            "discovered_at": self.discovered_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "lookback_days": self.lookback_days,
            "auto_selected": self.auto_selected,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "DiscoveredBasket":
        """Reconstruct from a dict, parsing ISO datetime strings if needed."""
        kwargs = dict(data)
        for key in ("discovered_at", "expires_at"):
            val = kwargs.get(key)
            if isinstance(val, str):
                kwargs[key] = datetime.fromisoformat(val.replace("Z", "+00:00"))
        assets = kwargs.get("assets")
        if isinstance(assets, list):
            kwargs["assets"] = tuple(assets)
        vec = kwargs.get("cointegrating_vector")
        if isinstance(vec, list):
            kwargs["cointegrating_vector"] = tuple(vec)
        return cls(**kwargs)

    @property
    def score(self) -> float:
        """Composite ranking score: higher is better (mirrors DiscoveredPair)."""
        if self.half_life_hours <= 0:
            return 0.0
        return self.correlation * (1 - self.trace_pvalue) / self.half_life_hours


class BasketDiscoveryConfig(BaseModel):
    """Configuration for basket discovery (mirrors DiscoveryConfig).

    Per ADR-016 D2: k=3 triples with correlation pre-screen.  The
    defaults are stricter than the pair discovery defaults
    (``min_correlation=0.6`` vs pairs' ``0.5``) because 3-asset
    cointegration needs stronger common-trend structure.
    """

    # ------------------------------------------------------------------
    # Statistical thresholds (engine-side)
    # ------------------------------------------------------------------

    basket_size: int = Field(
        default=3,
        ge=2,
        description="Number of assets per basket (k=3 per ADR-016 D2; k=4 deferred).",
    )
    min_correlation: float = Field(
        default=0.6,
        description=(
            "Minimum pairwise log-return correlation for the triple "
            "pre-screen.  Tighter than pairs' 0.5 because 3-asset "
            "cointegration needs stronger common-trend structure."
        ),
    )
    max_trace_pvalue: float = Field(
        default=0.05,
        description=(
            "Johansen trace test p-value threshold for the strongest "
            "cointegrating relation.  Default stricter-or-equal to "
            "pairs' max_adf_pvalue."
        ),
    )
    min_half_life_hours: float = 2.0
    max_half_life_hours: float = 30.0
    default_expiry_hours: float = Field(
        default=100.0,
        gt=0,
        description=(
            "Absolute expiry window in hours (ADR-013 D2 mirrored for baskets)."
        ),
    )
    max_baskets: int = Field(default=30, ge=1)
    timeframe: str = "1h"
    batch_size: int = 1000
    semaphore_limit: int = Field(default=5, description="Max concurrent OHLCV fetches")

    # ------------------------------------------------------------------
    # Discovery-job-side knobs (BasketDiscoveryJob-side; ADR-008 D5)
    # ------------------------------------------------------------------

    check_interval_sec: int = Field(
        default=900,
        description="Auto-discovery interval in seconds (BaseJob trigger value).",
        gt=0,
    )
    universe: list[str] | str = Field(
        default="top100",
        description="Either a literal list of symbols or a 'top<N>' string.",
    )
    universe_top_k: int = Field(default=100, ge=2)
    lookback_days: int = Field(default=30, gt=0)

    # ------------------------------------------------------------------
    # Universe clustering (tames combinatorial explosion for large k)
    # ------------------------------------------------------------------

    cluster_universe: bool = Field(
        default=True,
        description=(
            "Hierarchically cluster the universe by log-return correlation "
            "before enumerating combinations.  Picks one representative per "
            "cluster, dropping redundant highly-correlated symbols.  "
            "Required for large k (e.g. k=10 on top100 is infeasible: "
            "C(100,10) ≈ 1.7e13; clustering to 20 representatives reduces "
            "to C(20,10) = 184K)."
        ),
    )
    max_clusters: int = Field(
        default=20,
        ge=2,
        description=(
            "Maximum number of cluster representatives after hierarchical "
            "clustering.  The dendrogram is cut to produce at most this "
            "many groups.  Ignored when ``cluster_universe=False``."
        ),
    )
