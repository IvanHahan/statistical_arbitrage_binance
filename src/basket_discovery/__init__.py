"""Basket Discovery Engine for statistical arbitrage (ADR-016).

Fetches historical OHLCV data for a universe of crypto assets and finds
cointegrated baskets (triples) using Johansen cointegration.
"""

from .engine import (
    BasketDiscoveryEngine,
    analyze_baskets_sync,
    get_top_symbols_by_volume,
)
from .models import BasketDiscoveryConfig, DiscoveredBasket

__all__ = [
    "DiscoveredBasket",
    "BasketDiscoveryConfig",
    "BasketDiscoveryEngine",
    "analyze_baskets_sync",
    "get_top_symbols_by_volume",
]
