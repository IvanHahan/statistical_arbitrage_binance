"""Unit tests for BasketDiscoveryEngine (ADR-016)."""

import numpy as np
import pytest

from src.basket_discovery.engine import (
    _compute_basket_stats,
    _filter_and_rank_baskets,
    _pairwise_correlations,
    _passes_correlation_screen,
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
    """Test BasketDiscoveryConfig defaults."""
    cfg = BasketDiscoveryConfig()
    assert cfg.basket_size == 3
    assert cfg.min_correlation == 0.5
    assert cfg.max_trace_pvalue == 0.01
    assert cfg.expiry_multiplier == 4.0
    assert cfg.max_expiry_hours == 8.0


# ============================================================================
# Tests: Correlation Pre-Screen
# ============================================================================


def test_pairwise_correlations():
    """Test pairwise correlation computation."""
    log_returns = np.array([[1.0, 2.0, 3.0], [2.0, 4.0, 6.0], [3.0, 6.0, 9.0]])
    assets = ("A", "B", "C")
    corrs = _pairwise_correlations(log_returns, assets)
    assert corrs[("A", "B")] == pytest.approx(1.0, abs=1e-6)
    assert corrs[("A", "C")] == pytest.approx(1.0, abs=1e-6)
    assert corrs[("B", "C")] == pytest.approx(1.0, abs=1e-6)


def test_correlation_screen_passes():
    """Screen passes when **mean** correlation exceeds threshold."""
    corrs = {("A", "B"): 0.8, ("A", "C"): 0.7, ("B", "C"): 0.6}
    passes, mean_corr = _passes_correlation_screen(corrs, 0.5)
    assert passes is True
    assert mean_corr == pytest.approx(0.7)  # mean(0.8, 0.7, 0.6)


def test_correlation_screen_fails():
    """Screen fails when **mean** correlation is below threshold."""
    corrs = {("A", "B"): 0.6, ("A", "C"): 0.3, ("B", "C"): 0.4}
    passes, mean_corr = _passes_correlation_screen(corrs, 0.5)
    assert passes is False
    assert mean_corr == pytest.approx(0.4333, abs=1e-3)


# ============================================================================
# Tests: Johansen Cointegration Detection
# ============================================================================


def test_cointegrated_trio_detected():
    """Johansen detects cointegration in a synthetic cointegrated trio."""
    prices = _make_cointegrated_trio()
    config = BasketDiscoveryConfig(min_correlation=0.3, max_trace_pvalue=0.05)
    stats = _compute_basket_stats(prices, ("AUSDT", "BUSDT", "CUSDT"), config)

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
    stats = _compute_basket_stats(prices, ("XUSDT", "YUSDT", "ZUSDT"), config)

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


def test_diversity_caps_hub_symbol_appearances():
    """max_symbol_appearances prevents one hub from dominating the set."""
    config = BasketDiscoveryConfig(
        min_half_life_hours=1.0,
        max_half_life_hours=100.0,
        max_baskets=5,
        max_symbol_appearances=1,
    )
    # HUB appears in the three highest-scoring candidates; with cap=1 only
    # the first is kept, then non-overlapping baskets fill the rest.
    basket_stats = [
        {
            "assets": ("HUB", "A", "B"),
            "cointegrating_vector": (1.0, -0.5, -0.5),
            "spread_mean": 0.0,
            "spread_std": 0.01,
            "half_life_hours": 5.0,
            "trace_pvalue": 0.01,
            "correlation": 0.95,
        },
        {
            "assets": ("HUB", "C", "D"),
            "cointegrating_vector": (1.0, -0.5, -0.5),
            "spread_mean": 0.0,
            "spread_std": 0.01,
            "half_life_hours": 5.0,
            "trace_pvalue": 0.01,
            "correlation": 0.94,
        },
        {
            "assets": ("HUB", "E", "F"),
            "cointegrating_vector": (1.0, -0.5, -0.5),
            "spread_mean": 0.0,
            "spread_std": 0.01,
            "half_life_hours": 5.0,
            "trace_pvalue": 0.01,
            "correlation": 0.93,
        },
        {
            "assets": ("X", "Y", "Z"),
            "cointegrating_vector": (1.0, -0.5, -0.5),
            "spread_mean": 0.0,
            "spread_std": 0.01,
            "half_life_hours": 5.0,
            "trace_pvalue": 0.01,
            "correlation": 0.80,
        },
    ]
    results = _filter_and_rank_baskets(basket_stats, 30, config)
    assert len(results) == 2
    assert results[0]["assets"] == ("HUB", "A", "B")
    assert results[1]["assets"] == ("X", "Y", "Z")
    hub_count = sum(1 for r in results if "HUB" in r["assets"])
    assert hub_count == 1


def test_config_accepts_exclude_and_diversity_knobs():
    cfg = BasketDiscoveryConfig(
        exclude_symbols=["STXUSDT", "DASHUSDT"],
        max_symbol_appearances=2,
    )
    assert cfg.exclude_symbols == ["STXUSDT", "DASHUSDT"]
    assert cfg.max_symbol_appearances == 2


def test_filter_caps_expiry_at_max_expiry_hours():
    """Expiry is min(half_life × multiplier, max_expiry_hours) from discovery."""
    from datetime import timedelta

    config = BasketDiscoveryConfig(
        expiry_multiplier=4.0,
        max_expiry_hours=8.0,
        min_half_life_hours=1.0,
        max_half_life_hours=100.0,
    )
    basket_stats = [
        {
            "assets": ("A", "B", "C"),
            "cointegrating_vector": (1.0, -0.5, -0.5),
            "spread_mean": 0.0,
            "spread_std": 0.01,
            "half_life_hours": 5.0,  # 5 × 4 = 20h → capped to 8h
            "trace_pvalue": 0.02,
            "correlation": 0.9,
        },
        {
            "assets": ("D", "E", "F"),
            "cointegrating_vector": (1.0, -0.3, -0.7),
            "spread_mean": 0.0,
            "spread_std": 0.02,
            "half_life_hours": 1.5,  # 1.5 × 4 = 6h → below cap
            "trace_pvalue": 0.04,
            "correlation": 0.7,
        },
    ]

    results = _filter_and_rank_baskets(basket_stats, 30, config)
    assert len(results) == 2

    capped = next(r for r in results if r["assets"] == ("A", "B", "C"))
    uncapped = next(r for r in results if r["assets"] == ("D", "E", "F"))

    assert capped["expires_at"] == capped["discovered_at"] + timedelta(hours=8)
    assert uncapped["expires_at"] == uncapped["discovered_at"] + timedelta(
        hours=6
    )


# ============================================================================
# Tests: DiscoveredBasket Model
# ============================================================================


def test_discovered_basket_to_dict_roundtrip():
    """DiscoveredBasket.to_dict / from_dict roundtrip."""
    from datetime import datetime, timezone

    from src.basket_discovery.models import DiscoveredBasket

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
    from datetime import datetime, timezone

    from src.basket_discovery.models import DiscoveredBasket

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


def test_config_greedy_defaults():
    """Greedy is always enabled."""
    cfg = BasketDiscoveryConfig()
    assert cfg.greedy_seed_pairs == 1000


def test_config_min_correlation_default():
    """Default min_correlation is 0.5."""
    cfg = BasketDiscoveryConfig()
    assert cfg.min_correlation == 0.5
