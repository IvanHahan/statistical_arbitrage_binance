"""Data models for the basket discovery engine (ADR-016)."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Tuple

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
        default=0.5,
        description=(
            "Minimum **average** pairwise log-return correlation for the "
            "basket pre-screen.  Steers greedy search toward tighter "
            "clusters; also eliminates poorly-correlated baskets early."
        ),
    )
    max_trace_pvalue: float = Field(
        default=0.01,
        description=(
            "Johansen trace test p-value threshold for the strongest "
            "cointegrating relation."
        ),
    )
    min_half_life_hours: float = 2.0
    max_half_life_hours: float = 30.0
    expiry_multiplier: float = Field(
        default=4.0,
        gt=0,
        description=(
            "Expiry is ``expiry_multiplier × half_life_hours`` computed per "
            "basket at discovery time.  Default 4.0 means a basket with "
            "10h half-life expires in 40h.  Mirrors ADR-013 D2 but uses "
            "half-life instead of a fixed expiry window (basket stats are "
            "frozen at discovery, unlike pair stats which are recomputed "
            "every tick)."
        ),
    )
    max_expiry_hours: float = Field(
        default=8.0,
        gt=0,
        description=(
            "Absolute ceiling on per-basket expiry (hours from discovery). "
            "Expiry is ``min(expiry_multiplier × half_life_hours, "
            "max_expiry_hours)``."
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
        description=(
            "Literal symbol list, 'top<N>' (Binance volume rank), "
            "'auto_liquid' (liquid pool + sampler; ADR-022), or "
            "'scanner_liquid' (IBKR scanner + rank + sampler; ADR-024)."
        ),
    )
    universe_top_k: int = Field(default=100, ge=2)
    lookback_days: int = Field(default=30, gt=0)

    # ------------------------------------------------------------------
    # Universe funnel (ADR-022): liquidity pool → sample → optional cluster
    # ------------------------------------------------------------------

    liquid_pool_size: int = Field(
        default=500,
        ge=2,
        description="Max symbols in the liquid pool before sampling.",
    )
    universe_sample_size: int | None = Field(
        default=None,
        ge=2,
        description=(
            "Symbols drawn from the pool per run. None = use top-N / full list."
        ),
    )
    sample_method: Literal[
        "top_n", "weighted", "stratified", "epsilon", "rotate"
    ] = Field(
        default="top_n",
        description="How to draw universe_sample_size from the liquid pool.",
    )
    sample_epsilon: float = Field(
        default=0.2,
        ge=0.0,
        le=1.0,
        description="Exploration fraction when sample_method=epsilon.",
    )
    sample_seed: Literal["daily", "hourly", "random"] = Field(
        default="daily",
        description="RNG seed policy for sampling (logged each run).",
    )
    sample_weight_alpha: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="Volume exponent for weighted sampling (0=uniform).",
    )
    core_symbols: list[str] = Field(
        default_factory=list,
        description="Always included in the sampled universe when present in pool.",
    )
    cluster_mode: Literal["none", "correlation"] = Field(
        default="none",
        description="Optional correlation clustering before greedy Johansen seeds.",
    )
    max_cluster_size: int = Field(
        default=50,
        ge=2,
        description="Cap cluster size when cluster_mode=correlation.",
    )
    seed_sample_method: Literal["top", "weighted_corr"] = Field(
        default="top",
        description="Select greedy seed pairs: global top or weighted sample.",
    )
    min_pair_correlation: float | None = Field(
        default=None,
        description=(
            "Min pairwise corr for seed pool when seed_sample_method=weighted_corr. "
            "Defaults to min_correlation."
        ),
    )

    # ------------------------------------------------------------------
    # Greedy construction (tames combinatorial explosion for large k)
    # ------------------------------------------------------------------

    greedy_seed_pairs: int = Field(
        default=1000,
        ge=1,
        description=(
            "Number of top-correlated seed pairs to expand greedily.  "
            "Each seed produces at most one basket.  Higher = more "
            "thorough search, slower.  O(seed_pairs × k × n) Johansen "
            "tests instead of O(C(n,k))."
        ),
    )
    exclude_symbols: list[str] = Field(
        default_factory=list,
        description=(
            "Symbols dropped from the discovery universe before search. "
            "Use for names that dominate correlated losing clusters "
            "(e.g. STXUSDT / DASHUSDT hub baskets)."
        ),
    )
    # IBKR Market Scanner (ADR-024)
    scanner_scan_code: str = Field(
        default="HIGH_OPEN_INTEREST",
        description="IBKR scanner scanCode when universe=scanner_liquid.",
    )
    scanner_instrument: str = Field(
        default="FUT.US",
        description="IBKR scanner instrument filter (e.g. FUT.US).",
    )
    scanner_location_code: str = Field(
        default="",
        description="Optional IBKR scanner locationCode.",
    )
    scanner_max_rows: int = Field(
        default=300,
        ge=1,
        description="Max rows requested from IBKR Market Scanner.",
    )
    max_symbol_appearances: int | None = Field(
        default=None,
        ge=1,
        description=(
            "After ranking, greedily pick baskets so each symbol appears "
            "in at most this many selected baskets. ``None`` disables "
            "(take top ``max_baskets`` by score only). Caps hub-symbol "
            "concentration that turns one alt trend into many simultaneous "
            "stop-outs."
        ),
    )
