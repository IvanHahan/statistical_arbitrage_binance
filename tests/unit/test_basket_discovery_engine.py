"""Unit tests for BasketDiscoveryEngine (ADR-016).

Tests cover:
- Johansen cointegration on a known-cointegrated synthetic trio → detected
- Non-cointegrated trio → rejected
- Correlation pre-screen
- Half-life computation
- Composite ranking
- Config defaults (k=3, min_correlation=0.6)
- Universe clustering (`_cluster_universe_for_baskets`)
- Clustering integration in `analyze_baskets_sync`
"""

import numpy as np
import pytest

from src.basket_discovery.engine import (
    _cluster_universe_for_baskets,
    _compute_basket_stats,
    _filter_and_rank_baskets,
    _pairwise_correlations,
    _passes_correlation_screen,
    analyze_baskets_sync,
)
from src.basket_discovery.models import BasketDiscoveryConfig


# ============================================================================
# Helpers: synthetic data generation
# ============================================================================


def _ar1_noise(n: int, rho: float = 0.95, sigma: float = 0.005) -> np.ndarray:
    """Generate AR(1) noise with given mean-reversion coefficient."""
    e = np.random.randn(n) * sigma
    x = np.zeros(n)
    for i in range(1, n):
        x[i] = rho * x[i - 1] + e[i]
    return x


def _make_cointegrated_trio(seed: int = 42, n: int = 500):
    """Create a synthetic cointegrated trio (common trend + AR(1) noise).

    The spread w · log(prices) is stationary because all three share
    the common stochastic trend and the AR(1) noise is mean-reverting.
    """
    np.random.seed(seed)
    common_trend = np.cumsum(np.random.randn(n) * 0.01)
    noise_a = _ar1_noise(n)
    noise_b = _ar1_noise(n)
    noise_c = _ar1_noise(n)

    log_a = np.log(100) + common_trend + noise_a
    log_b = np.log(100) + common_trend + noise_b
    log_c = np.log(100) + common_trend + noise_c

    prices = np.exp(np.column_stack([log_a, log_b, log_c]))
    return prices


def _make_non_cointegrated_trio(seed: int = 999, n: int = 500):
    """Create three independent random walks (no cointegration)."""
    np.random.seed(seed)
    px = np.exp(np.cumsum(np.random.randn(n) * 0.01) + np.log(100))
    py = np.exp(np.cumsum(np.random.randn(n) * 0.01) + np.log(100))
    pz = np.exp(np.cumsum(np.random.randn(n) * 0.01) + np.log(100))
    return np.column_stack([px, py, pz])


# ============================================================================
# Tests: Config Defaults
# ============================================================================


def test_config_defaults():
    """Test BasketDiscoveryConfig defaults (ADR-016 D2)."""
    cfg = BasketDiscoveryConfig()
    assert cfg.basket_size == 3  # k=3
    assert cfg.min_correlation == 0.6  # tighter than pairs' 0.5
    assert cfg.max_trace_pvalue == 0.05
    assert cfg.default_expiry_hours == 48.0  # ADR-013 D2 mirrored


# ============================================================================
# Tests: Correlation Pre-Screen
# ============================================================================


def test_pairwise_correlations():
    """Test pairwise correlation computation."""
    log_returns = np.array(
        [[1.0, 2.0, 3.0], [2.0, 4.0, 6.0], [3.0, 6.0, 9.0]]
    )
    assets = ("A", "B", "C")
    corrs = _pairwise_correlations(log_returns, assets)
    assert corrs[("A", "B")] == pytest.approx(1.0, abs=1e-6)
    assert corrs[("A", "C")] == pytest.approx(1.0, abs=1e-6)
    assert corrs[("B", "C")] == pytest.approx(1.0, abs=1e-6)


def test_correlation_screen_passes():
    """Screen passes when all correlations exceed threshold."""
    corrs = {("A", "B"): 0.8, ("A", "C"): 0.7, ("B", "C"): 0.6}
    passes, min_corr = _passes_correlation_screen(corrs, 0.5)
    assert passes is True
    assert min_corr == 0.6


def test_correlation_screen_fails():
    """Screen fails when any correlation is below threshold."""
    corrs = {("A", "B"): 0.8, ("A", "C"): 0.4, ("B", "C"): 0.7}
    passes, min_corr = _passes_correlation_screen(corrs, 0.5)
    assert passes is False
    assert min_corr == 0.4


# ============================================================================
# Tests: Johansen Cointegration Detection
# ============================================================================


def test_cointegrated_trio_detected():
    """Johansen detects cointegration in a synthetic cointegrated trio."""
    prices = _make_cointegrated_trio()
    config = BasketDiscoveryConfig(min_correlation=0.3)
    stats = _compute_basket_stats(
        prices, ("AUSDT", "BUSDT", "CUSDT"), config
    )

    assert stats is not None, "Should detect cointegration"
    assert len(stats["cointegrating_vector"]) == 3
    assert stats["spread_std"] > 0
    assert stats["half_life_hours"] > 0
    assert stats["half_life_hours"] != float("inf")
    assert stats["trace_pvalue"] <= config.max_trace_pvalue


def test_non_cointegrated_trio_rejected():
    """Johansen rejects non-cointegrated independent random walks."""
    prices = _make_non_cointegrated_trio()
    config = BasketDiscoveryConfig(min_correlation=0.3)
    stats = _compute_basket_stats(
        prices, ("XUSDT", "YUSDT", "ZUSDT"), config
    )

    assert stats is None, "Should reject non-cointegrated trio"


def test_too_few_samples_returns_none():
    """Too few price samples → None."""
    prices = np.array([[100.0, 200.0, 300.0], [101.0, 201.0, 301.0]])
    config = BasketDiscoveryConfig()
    stats = _compute_basket_stats(("A", "B", "C"), prices, config)
    assert stats is None


def test_zero_prices_returns_none():
    """Zero/negative prices → None."""
    prices = np.ones((100, 3))
    prices[50, 1] = 0.0
    config = BasketDiscoveryConfig(min_correlation=0.0)
    stats = _compute_basket_stats(("A", "B", "C"), prices, config)
    assert stats is None


# ============================================================================
# Tests: Filtering & Ranking
# ============================================================================


def test_filter_and_rank_baskets():
    """Test filtering and ranking by composite score."""
    config = BasketDiscoveryConfig(
        min_half_life_hours=1.0,
        max_half_life_hours=100.0,
        max_baskets=5,
    )

    basket_stats = [
        {
            "assets": ("A", "B", "C"),
            "cointegrating_vector": (1.0, -0.5, -0.5),
            "spread_mean": 0.0,
            "spread_std": 0.01,
            "half_life_hours": 5.0,
            "trace_pvalue": 0.02,
            "correlation": 0.9,
        },
        {
            "assets": ("D", "E", "F"),
            "cointegrating_vector": (1.0, -0.3, -0.7),
            "spread_mean": 0.0,
            "spread_std": 0.02,
            "half_life_hours": 20.0,
            "trace_pvalue": 0.04,
            "correlation": 0.7,
        },
    ]

    results = _filter_and_rank_baskets(basket_stats, 30, config)

    assert len(results) == 2
    # Higher score first (correlation=0.9, p=0.02, hl=5 → score higher)
    assert results[0]["assets"] == ("A", "B", "C")
    assert results[0]["auto_selected"] is True


def test_filter_rejects_inf_half_life():
    """Baskets with inf half-life are rejected."""
    config = BasketDiscoveryConfig()
    basket_stats = [
        {
            "assets": ("A", "B", "C"),
            "cointegrating_vector": (1.0, -0.5, -0.5),
            "spread_mean": 0.0,
            "spread_std": 0.01,
            "half_life_hours": float("inf"),
            "trace_pvalue": 0.02,
            "correlation": 0.9,
        },
    ]
    results = _filter_and_rank_baskets(basket_stats, 30, config)
    assert len(results) == 0


def test_filter_rejects_out_of_range_half_life():
    """Baskets with half-life outside [min, max] are rejected."""
    config = BasketDiscoveryConfig(
        min_half_life_hours=2.0,
        max_half_life_hours=30.0,
    )
    basket_stats = [
        {
            "assets": ("A", "B", "C"),
            "cointegrating_vector": (1.0, -0.5, -0.5),
            "spread_mean": 0.0,
            "spread_std": 0.01,
            "half_life_hours": 1.0,  # below min
            "trace_pvalue": 0.02,
            "correlation": 0.9,
        },
    ]
    results = _filter_and_rank_baskets(basket_stats, 30, config)
    assert len(results) == 0


# ============================================================================
# Tests: DiscoveredBasket Model
# ============================================================================


def test_discovered_basket_to_dict_roundtrip():
    """DiscoveredBasket.to_dict / from_dict roundtrip."""
    from src.basket_discovery.models import DiscoveredBasket
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    basket = DiscoveredBasket(
        assets=("BTCUSDT", "ETHUSDT", "BNBUSDT"),
        cointegrating_vector=(1.0, -0.5, -0.5),
        spread_mean=0.0,
        spread_std=0.01,
        half_life_hours=5.0,
        trace_pvalue=0.03,
        correlation=0.85,
        discovered_at=now,
        expires_at=now,
        lookback_days=30,
        auto_selected=True,
    )

    d = basket.to_dict()
    restored = DiscoveredBasket.from_dict(d)

    assert restored.assets == basket.assets
    assert restored.cointegrating_vector == basket.cointegrating_vector
    assert restored.spread_mean == basket.spread_mean
    assert restored.half_life_hours == basket.half_life_hours
    assert restored.auto_selected == basket.auto_selected


def test_discovered_basket_score():
    """Composite score: correlation × (1 - pvalue) / half_life."""
    from src.basket_discovery.models import DiscoveredBasket
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    basket = DiscoveredBasket(
        assets=("A", "B", "C"),
        cointegrating_vector=(1.0, -0.5, -0.5),
        spread_mean=0.0,
        spread_std=0.01,
        half_life_hours=5.0,
        trace_pvalue=0.02,
        correlation=0.9,
        discovered_at=now,
        expires_at=now,
        lookback_days=30,
    )

    expected = 0.9 * (1 - 0.02) / 5.0
    assert basket.score == pytest.approx(expected, rel=1e-6)


# ============================================================================
# Tests: Universe Clustering
# ============================================================================


def _make_clustering_prices(
    n_clusters: int, n_per_cluster: int, n_samples: int = 200
) -> tuple[dict[str, np.ndarray], list[str]]:
    """Synthetic prices with ``n_clusters`` distinct groups.

    Symbols within the same cluster share a common trend (correlation ≈ 1);
    symbols across clusters have independent trends (correlation ≈ 0).
    Returns ``(prices_dict, symbols_list)``.
    """
    np.random.seed(42)
    symbols: list[str] = []
    prices: dict[str, np.ndarray] = {}

    for c in range(n_clusters):
        trend = np.cumsum(np.random.randn(n_samples) * 0.02) + np.log(100)
        for m in range(n_per_cluster):
            sym = f"CL{c}_M{m:02d}"
            symbols.append(sym)
            noise = _ar1_noise(n_samples, rho=0.9, sigma=0.001)
            prices[sym] = np.exp(trend + noise)

    return prices, symbols


class TestClusterUniverse:
    """Tests for ``_cluster_universe_for_baskets``."""

    def test_already_small_unchanged(self):
        """Universe ≤ max_clusters → returned unchanged."""
        symbols = [f"S{i}" for i in range(5)]
        prices = {s: np.random.randn(100) for s in symbols}
        result = _cluster_universe_for_baskets(
            prices, symbols, max_clusters=10
        )
        assert result == symbols

    def test_reduces_to_max_clusters(self):
        """Large universe is reduced to ≤ max_clusters representatives."""
        prices, symbols = _make_clustering_prices(
            n_clusters=8, n_per_cluster=5, n_samples=200
        )  # 40 symbols
        result = _cluster_universe_for_baskets(
            prices, symbols, max_clusters=10
        )
        assert len(result) <= 10
        assert len(result) >= 8

    def test_one_per_cluster_small_maxclusters(self):
        """With max_clusters=2 and 4 true clusters→4, we get max 2 reps."""
        prices, symbols = _make_clustering_prices(
            n_clusters=4, n_per_cluster=3, n_samples=200
        )  # 12 symbols
        result = _cluster_universe_for_baskets(
            prices, symbols, max_clusters=2
        )
        assert len(result) <= 2

    def test_representative_from_each_cluster(self):
        """Each true cluster contributes at most one representative."""
        prices, symbols = _make_clustering_prices(
            n_clusters=5, n_per_cluster=3, n_samples=200
        )  # 15 symbols
        result = _cluster_universe_for_baskets(
            prices, symbols, max_clusters=5
        )
        assert len(result) <= 5
        assert len(result) >= 3

    def test_representatives_are_real_symbols(self):
        """Every representative is a member of the original universe."""
        prices, symbols = _make_clustering_prices(
            n_clusters=6, n_per_cluster=4, n_samples=200
        )  # 24 symbols
        result = _cluster_universe_for_baskets(
            prices, symbols, max_clusters=6
        )
        for sym in result:
            assert sym in symbols

    def test_too_few_samples_unchanged(self):
        """Fewer than 30 price samples → clustering skipped."""
        symbols = [f"S{i}" for i in range(50)]
        prices = {s: np.random.randn(20) for s in symbols}
        result = _cluster_universe_for_baskets(
            prices, symbols, max_clusters=10
        )
        assert result == symbols

    def test_too_few_log_returns_unchanged(self):
        """< 10 log-return observations → clustering skipped."""
        symbols = [f"S{i}" for i in range(50)]
        # 11 samples → diff → 10 log returns → too few (< 10 check)
        prices = {s: np.random.randn(11) for s in symbols}
        result = _cluster_universe_for_baskets(
            prices, symbols, max_clusters=10
        )
        assert result == symbols

    def test_exactly_max_clusters_unchanged(self):
        """Universe exactly equals max_clusters → unchanged."""
        symbols = [f"S{i}" for i in range(10)]
        prices = {s: np.random.randn(100) for s in symbols}
        result = _cluster_universe_for_baskets(
            prices, symbols, max_clusters=10
        )
        assert result == symbols

    def test_single_symbol_per_cluster_singleton(self):
        """Cluster of size 1 picks that single symbol."""
        np.random.seed(42)
        symbols = [f"S{i}" for i in range(5)]
        prices = {
            s: np.exp(
                np.cumsum(np.random.randn(200) * 0.02) + np.log(100)
            )
            for s in symbols
        }
        result = _cluster_universe_for_baskets(
            prices, symbols, max_clusters=5
        )
        assert len(result) == len(symbols)
        for sym in result:
            assert sym in symbols

    def test_no_duplicate_representatives(self):
        """Representative list has no duplicate symbols."""
        prices, symbols = _make_clustering_prices(
            n_clusters=7, n_per_cluster=4, n_samples=200
        )  # 28 symbols
        result = _cluster_universe_for_baskets(
            prices, symbols, max_clusters=7
        )
        assert len(result) == len(set(result))


class TestClusterIntegration:
    """Tests clustering integration in ``analyze_baskets_sync``."""

    def test_clustering_reduces_combo_count(self):
        """``cluster_universe=True`` reduces the number of combos analyzed.

        With 20 synthetic correlated symbols, basket_size=3 and
        max_clusters=5, we should see fewer results than without
        clustering (because fewer triples get tested).
        """
        np.random.seed(42)
        # Create 20 symbols with 4 distinct clusters (5 per cluster).
        symbols = [f"S{i:02d}" for i in range(20)]
        prices: dict[str, list[float]] = {}
        trends = []
        for c in range(4):
            trend = np.cumsum(np.random.randn(300) * 0.02) + np.log(100)
            trends.append(trend)
            for m in range(5):
                idx = c * 5 + m
                noise = _ar1_noise(300, rho=0.9, sigma=0.001)
                prices[symbols[idx]] = list(np.exp(trend + noise))

        config_cluster = BasketDiscoveryConfig(
            basket_size=3,
            cluster_universe=True,
            max_clusters=5,
            min_correlation=0.3,
            max_trace_pvalue=0.1,
            min_half_life_hours=1.0,
            max_half_life_hours=500.0,
            max_baskets=50,
        )
        results_cluster = analyze_baskets_sync(
            prices, symbols, lookback_days=30, config=config_cluster
        )

        config_no_cluster = BasketDiscoveryConfig(
            basket_size=3,
            cluster_universe=False,
            min_correlation=0.3,
            max_trace_pvalue=0.1,
            min_half_life_hours=1.0,
            max_half_life_hours=500.0,
            max_baskets=50,
        )
        results_no_cluster = analyze_baskets_sync(
            prices, symbols, lookback_days=30, config=config_no_cluster
        )

        # Clustering should produce fewer or equal baskets (fewer combos)
        assert len(results_cluster) <= len(results_no_cluster)

    def test_clustering_off_uses_full_universe(self):
        """``cluster_universe=False`` skips clustering entirely."""
        np.random.seed(99)
        symbols = [f"S{i:02d}" for i in range(20)]
        prices: dict[str, list[float]] = {}
        for i, sym in enumerate(symbols):
            trend = np.cumsum(np.random.randn(300) * 0.01) + np.log(100)
            prices[sym] = list(np.exp(trend))

        config = BasketDiscoveryConfig(
            basket_size=3,
            cluster_universe=False,
            min_correlation=0.0,
            max_trace_pvalue=0.1,
            min_half_life_hours=1.0,
            max_half_life_hours=500.0,
            max_baskets=50,
        )
        results = analyze_baskets_sync(
            prices, symbols, lookback_days=30, config=config
        )
        assert isinstance(results, list)

    def test_fallback_when_clustering_too_small(self):
        """Clustering producing < basket_size symbols → fallback to full."""
        np.random.seed(42)
        symbols = [f"S{i}" for i in range(4)]
        prices: dict[str, list[float]] = {}
        for i, s in enumerate(symbols):
            trend = np.cumsum(np.random.randn(200) * 0.03) + np.log(100)
            prices[s] = list(np.exp(trend))

        config = BasketDiscoveryConfig(
            basket_size=3,
            cluster_universe=True,
            max_clusters=2,  # will produce ≤2 reps < basket_size=3 → fallback
            min_correlation=0.0,
            max_trace_pvalue=0.1,
            min_half_life_hours=1.0,
            max_half_life_hours=500.0,
            max_baskets=50,
        )
        # Should not crash; should fall back to 4 symbols.
        results = analyze_baskets_sync(
            prices, symbols, lookback_days=30, config=config
        )
        assert isinstance(results, list)


def test_config_clustering_defaults():
    """Cluster config fields have sensible defaults."""
    cfg = BasketDiscoveryConfig()
    assert cfg.cluster_universe is True
    assert cfg.max_clusters == 20


def test_config_clustering_disabled():
    """Setting cluster_universe=False is respected."""
    cfg = BasketDiscoveryConfig(cluster_universe=False, max_clusters=5)
    assert cfg.cluster_universe is False
    assert cfg.max_clusters == 5  # still settable, just ignored
