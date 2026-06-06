"""Pair Discovery Engine for statistical arbitrage.

Fetches historical OHLCV data for a universe of crypto assets and finds
the best pairs for pairs trading based on cointegration analysis.
"""

from .engine import PairDiscoveryEngine, get_top_symbols_by_volume
from .models import DiscoveredPair, DiscoveryConfig

__all__ = [
    "DiscoveredPair",
    "DiscoveryConfig",
    "PairDiscoveryEngine",
    "get_top_symbols_by_volume",
]
