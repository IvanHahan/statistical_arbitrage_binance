"""Unit tests for correlation clustering in greedy search (ADR-022)."""

from datetime import datetime, timezone
from unittest.mock import patch

import numpy as np
import pytest

from src.basket_discovery.engine import _select_seed_pairs
from src.basket_discovery.models import BasketDiscoveryConfig
from src.basket_discovery.universe.grouper import (
    correlation_clusters,
    filter_pairs_by_cluster,
)


@pytest.mark.unit
def test_filter_pairs_keeps_same_cluster_only():
    pairs = [
        (0.9, "A", "B"),
        (0.8, "A", "C"),
        (0.7, "B", "C"),
        (0.6, "D", "E"),
    ]
    cluster_map = {"A": 1, "B": 1, "C": 1, "D": 2, "E": 2}
    out = filter_pairs_by_cluster(pairs, cluster_map)
    assert (0.9, "A", "B") in out
    assert (0.6, "D", "E") in out
    assert (0.8, "A", "C") in out
    assert (0.7, "B", "C") in out
    assert len(out) == 4


@pytest.mark.unit
def test_correlation_clusters_disabled_returns_single_cluster():
    symbols = ["A", "B", "C"]
    log_returns = np.random.randn(50, 3)
    cfg = BasketDiscoveryConfig(cluster_mode="none")
    out = correlation_clusters(symbols, log_returns, cfg)
    assert out == {"A": 0, "B": 0, "C": 0}


@pytest.mark.unit
def test_select_seed_pairs_top_vs_weighted():
    pairs = [(0.9 - i * 0.01, f"S{i}", f"S{i+1}") for i in range(20)]
    top_cfg = BasketDiscoveryConfig(greedy_seed_pairs=3, seed_sample_method="top")
    weighted_cfg = BasketDiscoveryConfig(
        greedy_seed_pairs=3,
        seed_sample_method="weighted_corr",
        min_pair_correlation=0.5,
    )
    top = _select_seed_pairs(pairs, top_cfg)
    weighted = _select_seed_pairs(pairs, weighted_cfg)
    assert len(top) == 3
    assert top[0] == ("S0", "S1")
    assert len(weighted) == 3


@pytest.mark.unit
def test_select_seed_pairs_weighted_respects_daily_sample_seed():
    pairs = [(0.9 - i * 0.01, f"S{i}", f"S{i+1}") for i in range(20)]
    cfg = BasketDiscoveryConfig(
        greedy_seed_pairs=3,
        seed_sample_method="weighted_corr",
        min_pair_correlation=0.5,
        sample_seed="daily",
    )
    fixed = datetime(2026, 3, 1, 10, 0, 0, tzinfo=timezone.utc)
    with patch("datetime.datetime") as mock_dt:
        mock_dt.now.return_value = fixed
        mock_dt.side_effect = lambda *args, **kwargs: datetime(*args, **kwargs)
        first = _select_seed_pairs(pairs, cfg)
        second = _select_seed_pairs(pairs, cfg)
    assert first == second
    assert len(first) == 3


@pytest.mark.unit
def test_select_seed_pairs_weighted_daily_seed_changes_by_day():
    pairs = [(0.9 - i * 0.01, f"S{i}", f"S{i+1}") for i in range(20)]
    cfg = BasketDiscoveryConfig(
        greedy_seed_pairs=3,
        seed_sample_method="weighted_corr",
        min_pair_correlation=0.5,
        sample_seed="daily",
    )
    day_a = datetime(2026, 3, 1, 10, 0, 0, tzinfo=timezone.utc)
    day_b = datetime(2026, 3, 2, 10, 0, 0, tzinfo=timezone.utc)
    with patch("datetime.datetime") as mock_dt:
        mock_dt.side_effect = lambda *args, **kwargs: datetime(*args, **kwargs)
        mock_dt.now.return_value = day_a
        out_a = _select_seed_pairs(pairs, cfg)
        mock_dt.now.return_value = day_b
        out_b = _select_seed_pairs(pairs, cfg)
    assert out_a != out_b
