"""Data models for the pair discovery engine."""

from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, Field


@dataclass
class DiscoveredPair:
    """A cointegrated pair discovered by the PairDiscoveryEngine."""

    pair: tuple[str, str]
    correlation: float
    adf_pvalue: float
    half_life_hours: float
    current_zscore: float
    hedge_ratio: float
    avg_spread: float
    discovered_at: datetime
    expires_at: datetime
    lookback_days: int
    auto_selected: bool = False

    def to_dict(self) -> dict:
        """Serialize to a JSON-friendly dict with ISO datetimes."""
        return {
            "pair": self.pair,
            "correlation": self.correlation,
            "adf_pvalue": self.adf_pvalue,
            "half_life_hours": self.half_life_hours,
            "current_zscore": self.current_zscore,
            "hedge_ratio": self.hedge_ratio,
            "avg_spread": self.avg_spread,
            "discovered_at": self.discovered_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "lookback_days": self.lookback_days,
            "auto_selected": self.auto_selected,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "DiscoveredPair":
        """Reconstruct from a dict, parsing ISO datetime strings if needed.

        Required because plain ``@dataclass`` does not coerce types,
        so datetime fields arriving as strings (e.g. from ``to_dict()``
        or JSON) must be parsed manually.
        """
        kwargs = dict(data)
        for key in ("discovered_at", "expires_at"):
            val = kwargs.get(key)
            if isinstance(val, str):
                # Handle trailing 'Z' (UTC) which fromisoformat doesn't accept
                kwargs[key] = datetime.fromisoformat(val.replace("Z", "+00:00"))
            # If already a datetime (or missing), leave as-is
        return cls(**kwargs)

    @property
    def score(self) -> float:
        """Composite ranking score: higher is better."""
        if self.half_life_hours <= 0:
            return 0.0
        return self.correlation * (1 - self.adf_pvalue) / self.half_life_hours


class DiscoveryConfig(BaseModel):
    """Configuration for pair discovery.

    Owns both the statistical thresholds (used by the engine's pure
    analysis functions) and the discovery-job-side knobs (used by
    :class:`PairDiscoveryJob` for the scheduled auto-discovery loop).
    The split between this config and the strategy-side
    :class:`PairSourceConfig` is the ADR-009 D4 decision: the job
    no longer reads from the strategy's pair source; everything the
    job needs lives here.
    """

    # ------------------------------------------------------------------
    # Statistical thresholds (engine-side)
    # ------------------------------------------------------------------

    min_correlation: float = 0.5
    max_adf_pvalue: float = 0.05
    min_half_life_hours: float = 2.0
    max_half_life_hours: float = 30.0
    default_expiry_hours: float = Field(
        default=48.0,
        gt=0,
        description=(
            "Absolute expiry window in hours for each discovered pair. "
            "The persisted expires_at timestamp is computed as "
            "discovered_at + timedelta(hours=default_expiry_hours). "
            "Replaces the legacy `lookback_hours * expiry_factor` "
            "formula (T-037; ADR-013 D2): the expiry is an absolute cap, "
            "decoupled from the analysis `lookback_days` knob, so a "
            "future operator who tunes lookback_days for analysis "
            "reasons does not silently change pair expiry."
        ),
    )
    max_pairs: int = Field(
        default=30,
        description=(
            "Maximum number of pairs to persist and publish per "
            "discovery run. Matches the in-repo YAML override."
        ),
        ge=1,
    )
    timeframe: str = "1h"
    batch_size: int = 1000
    semaphore_limit: int = Field(default=5, description="Max concurrent OHLCV fetches")

    # ------------------------------------------------------------------
    # Discovery-job-side knobs (PairDiscoveryJob-side; ADR-009 D4)
    # ------------------------------------------------------------------

    check_interval_sec: int = Field(
        default=900,
        description=(
            "Auto-discovery interval in seconds. Read by "
            "PairDiscoveryJob.interval_sec (the BaseJob APScheduler "
            "trigger value)."
        ),
        gt=0,
    )
    universe: list[str] | str = Field(
        default="top100",
        description=(
            "Either a literal list of symbols or a 'top<N>' string for "
            "top-N by 24h quote volume."
        ),
    )
    universe_top_k: int = Field(
        default=100,
        description=(
            "Number of top-volume symbols to use when ``universe`` is "
            "a 'top<N>' string."
        ),
        ge=2,
    )
    lookback_days: int = Field(
        default=30,
        description=(
            "Historical lookback window in days for the OHLCV fetch."
        ),
        gt=0,
    )
