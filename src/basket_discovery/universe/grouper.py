"""Universe grouping before Johansen (ADR-022 Stage 1)."""

from __future__ import annotations

from typing import Dict, List, Sequence, Tuple

import numpy as np

from src.basket_discovery.models import BasketDiscoveryConfig


def correlation_clusters(
    symbols: Sequence[str],
    log_returns: np.ndarray,
    config: BasketDiscoveryConfig,
) -> Dict[str, int]:
    """Assign each symbol to a cluster id via hierarchical correlation clustering.

    Returns ``symbol -> cluster_id``. Empty when clustering disabled or n<3.
    """
    if config.cluster_mode != "correlation" or len(symbols) < 3:
        return {s: 0 for s in symbols}

    try:
        from scipy.cluster.hierarchy import fcluster, linkage
        from scipy.spatial.distance import squareform
    except ImportError:
        return {s: 0 for s in symbols}

    corr = np.corrcoef(log_returns.T)
    corr = np.nan_to_num(corr, nan=0.0)
    np.fill_diagonal(corr, 1.0)
    dist = np.sqrt(np.maximum(2.0 * (1.0 - corr), 0.0))
    condensed = squareform(dist, checks=False)
    max_size = config.max_cluster_size
    n = len(symbols)
    # Target number of clusters so average size <= max_cluster_size
    target_clusters = max(1, int(np.ceil(n / max_size)))
    z = linkage(condensed, method="average")
    labels = fcluster(z, t=target_clusters, criterion="maxclust")
    return {symbols[i]: int(labels[i]) for i in range(n)}


def filter_pairs_by_cluster(
    pairs: Sequence[Tuple[float, str, str]],
    cluster_map: Dict[str, int],
) -> List[Tuple[float, str, str]]:
    """Keep pairs whose symbols share a cluster (or all when single cluster)."""
    if not cluster_map:
        return list(pairs)
    unique = set(cluster_map.values())
    if len(unique) <= 1:
        return list(pairs)
    out: List[Tuple[float, str, str]] = []
    for corr, s1, s2 in pairs:
        if cluster_map.get(s1, 0) == cluster_map.get(s2, 0):
            out.append((corr, s1, s2))
    return out


__all__ = ["correlation_clusters", "filter_pairs_by_cluster"]
