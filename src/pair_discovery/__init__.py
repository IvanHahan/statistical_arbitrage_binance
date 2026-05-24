"""Pair Discovery Engine for statistical arbitrage.

Fetches historical OHLCV data for a universe of crypto assets and finds
the best pairs for pairs trading based on cointegration analysis.
"""

from .engine import PairDiscoveryEngine
from .models import DiscoveredPair, DiscoveryConfig

__all__ = ["DiscoveredPair", "DiscoveryConfig", "PairDiscoveryEngine"]
