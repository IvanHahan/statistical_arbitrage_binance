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
    """Configuration for pair discovery."""

    min_correlation: float = 0.5
    max_adf_pvalue: float = 0.05
    min_half_life_hours: float = 2.0
    max_half_life_hours: float = 30.0
    expiry_factor: float = 0.3
    max_pairs: int = 10
    timeframe: str = "1h"
    batch_size: int = 1000
    semaphore_limit: int = Field(default=5, description="Max concurrent OHLCV fetches")
    universe_top_k: int = Field(
        default=100,
        description="Number of top-volume symbols to use when universe is 'top'",
        ge=2,
    )
