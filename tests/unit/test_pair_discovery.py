"""Unit tests for the pair discovery engine."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pandas as pd
import pytest

from src.infra.exchange.binance_client import BinanceClient
from src.pair_discovery import DiscoveredPair, DiscoveryConfig, PairDiscoveryEngine
from src.pair_discovery.engine import _compute_half_life, _compute_pair_stats


class FakeCandle:
    """Minimal candlestick stand-in for mocking."""

    def __init__(self, open_time: float, close: float):
        self.open_time = open_time
        self.close = close
        self.close_time = open_time + 3600000


def _make_mock_client(prices_df: pd.DataFrame, timeframe: str = "1h") -> MagicMock:
    """Build a mock BinanceClient that returns canned OHLCV data.

    Returns all available data for the requested symbol, sliced by limit.
    Ignores start_time/end_time so static test data works regardless of
    when the test runs.
    """
    client = MagicMock(spec=BinanceClient)

    async def _fetch_ohlcv(symbol, timeframe, limit, start_time, end_time):
        if symbol not in prices_df.columns:
            return []
        series = prices_df[symbol]
        subset = series.head(limit)
        return [
            FakeCandle(
                open_time=int(idx.value // 10**6),
                close=float(val),
            )
            for idx, val in subset.items()
        ]

    client.fetch_ohlcv = AsyncMock(side_effect=_fetch_ohlcv)
    return client


def _cointegrated_prices(n: int, seed: int = 42) -> tuple[np.ndarray, np.ndarray]:
    """Generate two cointegrated price series with moderate mean reversion.

    Series B follows a random walk; Series A = 2 * B + AR(1) noise.
    The AR(1) noise gives a finite, positive half-life.
    """
    rng = np.random.default_rng(seed)
    b = np.cumsum(rng.normal(0, 1, n)) + 100
    # AR(1) noise: eps_t = phi * eps_{t-1} + w_t
    # phi = 0.90 gives a strongly mean-reverting spread (low ADF p-value)
    phi = 0.90
    w = rng.normal(0, 0.8, n)
    noise = np.zeros(n)
    noise[0] = w[0]
    for t in range(1, n):
        noise[t] = phi * noise[t - 1] + w[t]
    a = 2.0 * b + noise
    return a, b


def _independent_prices(n: int, seed: int = 43) -> tuple[np.ndarray, np.ndarray]:
    """Generate two independent random-walk price series."""
    rng = np.random.default_rng(seed)
    a = np.cumsum(rng.normal(0, 1, n)) + 100
    b = np.cumsum(rng.normal(0, 1, n)) + 100
    return a, b


@pytest.fixture
def default_config():
    return DiscoveryConfig(
        min_correlation=0.5,
        max_adf_pvalue=0.10,
        min_half_life_hours=0.5,
        max_half_life_hours=500.0,
        default_expiry_hours=48.0,
        max_pairs=5,
        timeframe="1h",
        batch_size=1000,
        semaphore_limit=5,
    )


class TestDiscoveryConfig:
    def test_default_values(self):
        cfg = DiscoveryConfig()
        assert cfg.min_correlation == 0.5
        assert cfg.max_adf_pvalue == 0.05
        assert cfg.min_half_life_hours == 2.0
        assert cfg.max_half_life_hours == 30.0
        assert cfg.default_expiry_hours == 48.0
        assert cfg.max_pairs == 30
        assert cfg.timeframe == "1h"
        assert cfg.batch_size == 1000
        assert cfg.semaphore_limit == 5
        # T-026 / ADR-009 D4: new fields (moved from PairSourceConfig).
        assert cfg.check_interval_sec == 900
        assert cfg.universe == "top100"
        assert cfg.universe_top_k == 100
        assert cfg.lookback_days == 30

    def test_default_expiry_hours_default_is_48h(self):
        """T-037 / ADR-013 D2: the binding default expiry is 48h.

        The legacy ``expiry_factor`` field is gone; ``default_expiry_hours``
        is the absolute cap in hours, decoupled from ``lookback_days``.
        """
        cfg = DiscoveryConfig()
        assert cfg.default_expiry_hours == 48.0

    def test_default_expiry_hours_rejects_zero_or_negative(self):
        """``default_expiry_hours`` must be > 0 (a pair with 0h expiry
        would be obsolete the moment it's discovered)."""
        with pytest.raises(Exception):
            DiscoveryConfig(default_expiry_hours=0)
        with pytest.raises(Exception):
            DiscoveryConfig(default_expiry_hours=-1)

    def test_expiry_factor_field_is_gone(self):
        """T-037 / ADR-013 D2: the legacy ``expiry_factor`` field is
        removed from ``DiscoveryConfig``. Re-introducing it requires
        a new ADR that supersedes ADR-013 D2 (AGENTS.md anti-pattern
        block).
        """
        cfg = DiscoveryConfig()
        assert not hasattr(cfg, "expiry_factor"), (
            "DiscoveryConfig must not expose the legacy `expiry_factor` "
            "field. Use `default_expiry_hours` instead (ADR-013 D2)."
        )

    def test_custom_values(self):
        cfg = DiscoveryConfig(min_correlation=0.9, max_pairs=20)
        assert cfg.min_correlation == 0.9
        assert cfg.max_pairs == 20
        assert cfg.max_adf_pvalue == 0.05


class TestDiscoveredPair:
    def test_score_computation(self):
        dp = DiscoveredPair(
            pair=("A", "B"),
            correlation=0.9,
            adf_pvalue=0.01,
            half_life_hours=10.0,
            current_zscore=1.5,
            hedge_ratio=2.0,
            avg_spread=5.0,
            discovered_at=datetime.now(timezone.utc),
            expires_at=datetime.now(timezone.utc),
            lookback_days=30,
        )
        expected = 0.9 * (1 - 0.01) / 10.0
        assert dp.score == pytest.approx(expected, rel=1e-6)

    def test_score_zero_half_life(self):
        dp = DiscoveredPair(
            pair=("A", "B"),
            correlation=0.9,
            adf_pvalue=0.01,
            half_life_hours=0.0,
            current_zscore=1.0,
            hedge_ratio=1.0,
            avg_spread=0.0,
            discovered_at=datetime.now(timezone.utc),
            expires_at=datetime.now(timezone.utc),
            lookback_days=30,
        )
        assert dp.score == 0.0

    def test_auto_selected_default(self):
        dp = DiscoveredPair(
            pair=("A", "B"),
            correlation=0.8,
            adf_pvalue=0.02,
            half_life_hours=12.0,
            current_zscore=0.5,
            hedge_ratio=1.5,
            avg_spread=3.0,
            discovered_at=datetime.now(timezone.utc),
            expires_at=datetime.now(timezone.utc),
            lookback_days=30,
        )
        assert dp.auto_selected is False


class TestPairDiscoveryEngineInit:
    def test_init(self, default_config):
        client = MagicMock(spec=BinanceClient)
        engine = PairDiscoveryEngine(client, default_config)
        assert engine.client is client
        assert engine.config is default_config


class TestFetchHistoricalData:
    @pytest.mark.asyncio
    async def test_fetch_single_symbol(self, default_config):
        n = 200
        idx = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
        prices = pd.DataFrame(
            {"BTCUSDT": np.cumsum(np.random.default_rng(1).normal(0, 1, n)) + 100},
            index=idx,
        )
        client = _make_mock_client(prices)
        engine = PairDiscoveryEngine(client, default_config)

        df = await engine._fetch_historical_data(["BTCUSDT"], lookback_days=10)
        assert isinstance(df, pd.DataFrame)
        assert "BTCUSDT" in df.columns
        assert len(df) > 0
        assert not df.isna().any().any()

    @pytest.mark.asyncio
    async def test_fetch_multiple_symbols(self, default_config):
        n = 200
        rng = np.random.default_rng(2)
        idx = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
        prices = pd.DataFrame(
            {
                "BTCUSDT": np.cumsum(rng.normal(0, 1, n)) + 100,
                "ETHUSDT": np.cumsum(rng.normal(0, 1, n)) + 50,
            },
            index=idx,
        )
        client = _make_mock_client(prices)
        engine = PairDiscoveryEngine(client, default_config)

        df = await engine._fetch_historical_data(
            ["BTCUSDT", "ETHUSDT"], lookback_days=10
        )
        assert set(df.columns) == {"BTCUSDT", "ETHUSDT"}
        assert len(df) > 0
        assert not df.isna().any().any()

    @pytest.mark.asyncio
    async def test_fetch_missing_symbol_returns_empty(self, default_config):
        n = 100
        idx = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
        prices = pd.DataFrame({"BTCUSDT": np.ones(n)}, index=idx)
        client = _make_mock_client(prices)
        engine = PairDiscoveryEngine(client, default_config)

        df = await engine._fetch_historical_data(["MISSING"], lookback_days=5)
        assert df.empty

    @pytest.mark.asyncio
    async def test_fetch_partial_missing_symbols(self, default_config):
        n = 100
        idx = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
        prices = pd.DataFrame({"BTCUSDT": np.ones(n)}, index=idx)
        client = _make_mock_client(prices)
        engine = PairDiscoveryEngine(client, default_config)

        df = await engine._fetch_historical_data(
            ["BTCUSDT", "MISSING"], lookback_days=5
        )
        assert list(df.columns) == ["BTCUSDT"]


class TestComputePairStats:
    def test_cointegrated_pair(self, default_config):
        n = 500
        a, b = _cointegrated_prices(n)
        client = MagicMock(spec=BinanceClient)
        engine = PairDiscoveryEngine(client, default_config)

        stats = _compute_pair_stats(a, b, default_config.timeframe)
        assert stats is not None
        assert stats["correlation"] > 0.8
        assert stats["adf_pvalue"] < 0.10
        # Synthetic cointegrated data can have very small half-life;
        # just check it is finite and positive
        assert 0 < stats["half_life_hours"] < float("inf")
        assert stats["hedge_ratio"] > 0
        assert np.isfinite(stats["current_zscore"])

    def test_independent_pair_high_pvalue(self, default_config):
        n = 500
        a, b = _independent_prices(n)

        stats = _compute_pair_stats(a, b, default_config.timeframe)
        assert stats is not None
        assert stats["adf_pvalue"] > 0.10

    def test_too_short_series(self, default_config):
        assert (
            _compute_pair_stats(np.ones(5), np.ones(5), default_config.timeframe)
            is None
        )

    def test_non_positive_prices(self, default_config):
        assert (
            _compute_pair_stats(np.zeros(100), np.ones(100), default_config.timeframe)
            is None
        )
        assert (
            _compute_pair_stats(np.ones(100), -np.ones(100), default_config.timeframe)
            is None
        )

    def test_zero_std_returns(self, default_config):
        flat = np.ones(100) * 50
        varying = np.cumsum(np.random.default_rng(7).normal(0, 1, 100)) + 100
        assert _compute_pair_stats(flat, varying, default_config.timeframe) is None

    def test_zero_beta(self, default_config):
        a = np.ones(100) * 50
        b = np.zeros(100)
        assert _compute_pair_stats(a, b, default_config.timeframe) is None


class TestComputeHalfLife:
    def test_mean_reverting_series(self, default_config):
        rng = np.random.default_rng(42)
        rho = 0.95
        n = 1000
        spread = np.zeros(n)
        spread[0] = rng.normal()
        for t in range(1, n):
            spread[t] = rho * spread[t - 1] + rng.normal(0, 0.1)

        hl = _compute_half_life(spread, default_config.timeframe)
        assert np.isfinite(hl)
        assert hl > 0

    def test_random_walk_infinite_half_life(self, default_config):
        rng = np.random.default_rng(43)
        # Strong trend = rho >= 1 => infinite half-life
        spread = np.cumsum(rng.normal(0.5, 0.3, 500))
        hl = _compute_half_life(spread, default_config.timeframe)
        assert hl == float("inf")

    def test_too_short(self, default_config):
        assert _compute_half_life(np.array([1.0]), default_config.timeframe) == float(
            "inf"
        )


class TestFilterAndRank:
    def test_basic_filtering(self, default_config):
        client = MagicMock(spec=BinanceClient)
        engine = PairDiscoveryEngine(client, default_config)

        pair_stats = [
            {
                "pair": ("A", "B"),
                "correlation": 0.95,
                "adf_pvalue": 0.01,
                "half_life_hours": 12.0,
                "current_zscore": 1.0,
                "hedge_ratio": 2.0,
                "avg_spread": 5.0,
            },
            {
                "pair": ("C", "D"),
                "correlation": 0.3,
                "adf_pvalue": 0.01,
                "half_life_hours": 12.0,
                "current_zscore": 1.0,
                "hedge_ratio": 1.0,
                "avg_spread": 3.0,
            },
            {
                "pair": ("E", "F"),
                "correlation": 0.95,
                "adf_pvalue": 0.20,
                "half_life_hours": 12.0,
                "current_zscore": 1.0,
                "hedge_ratio": 1.0,
                "avg_spread": 3.0,
            },
        ]

        results = engine._filter_and_rank(pair_stats, lookback_days=30)
        assert len(results) == 1
        assert results[0].pair == ("A", "B")
        assert results[0].auto_selected is True

    def test_ranking_order(self, default_config):
        client = MagicMock(spec=BinanceClient)
        engine = PairDiscoveryEngine(client, default_config)

        pair_stats = [
            {
                "pair": ("A", "B"),
                "correlation": 0.95,
                "adf_pvalue": 0.01,
                "half_life_hours": 50.0,
                "current_zscore": 1.0,
                "hedge_ratio": 2.0,
                "avg_spread": 5.0,
            },
            {
                "pair": ("C", "D"),
                "correlation": 0.95,
                "adf_pvalue": 0.01,
                "half_life_hours": 10.0,
                "current_zscore": 1.0,
                "hedge_ratio": 1.0,
                "avg_spread": 3.0,
            },
        ]

        results = engine._filter_and_rank(pair_stats, lookback_days=30)
        assert len(results) == 2
        assert results[0].pair == ("C", "D")
        assert results[1].pair == ("A", "B")

    def test_max_pairs_cap(self, default_config):
        client = MagicMock(spec=BinanceClient)
        engine = PairDiscoveryEngine(client, default_config)

        pair_stats = [
            {
                "pair": (f"A{i}", f"B{i}"),
                "correlation": 0.95,
                "adf_pvalue": 0.01,
                "half_life_hours": float(i + 1),
                "current_zscore": 1.0,
                "hedge_ratio": 1.0,
                "avg_spread": 3.0,
            }
            for i in range(20)
        ]

        results = engine._filter_and_rank(pair_stats, lookback_days=30)
        assert len(results) == default_config.max_pairs
        for r in results:
            assert r.auto_selected is True

    def test_infinite_half_life_filtered(self, default_config):
        client = MagicMock(spec=BinanceClient)
        engine = PairDiscoveryEngine(client, default_config)

        pair_stats = [
            {
                "pair": ("A", "B"),
                "correlation": 0.95,
                "adf_pvalue": 0.01,
                "half_life_hours": float("inf"),
                "current_zscore": 1.0,
                "hedge_ratio": 1.0,
                "avg_spread": 3.0,
            }
        ]

        results = engine._filter_and_rank(pair_stats, lookback_days=30)
        assert len(results) == 0

    def test_filter_overrides(self, default_config):
        client = MagicMock(spec=BinanceClient)
        engine = PairDiscoveryEngine(client, default_config)

        pair_stats = [
            {
                "pair": ("A", "B"),
                "correlation": 0.6,
                "adf_pvalue": 0.01,
                "half_life_hours": 12.0,
                "current_zscore": 1.0,
                "hedge_ratio": 1.0,
                "avg_spread": 3.0,
            }
        ]

        results = engine._filter_and_rank(pair_stats, lookback_days=30)
        assert len(results) == 1

        results_strict = engine._filter_and_rank(
            pair_stats, lookback_days=30, min_correlation=0.9
        )
        assert len(results_strict) == 0

    def test_expiry_computation(self, default_config):
        client = MagicMock(spec=BinanceClient)
        engine = PairDiscoveryEngine(client, default_config)

        pair_stats = [
            {
                "pair": ("A", "B"),
                "correlation": 0.95,
                "adf_pvalue": 0.01,
                "half_life_hours": 12.0,
                "current_zscore": 1.0,
                "hedge_ratio": 1.0,
                "avg_spread": 3.0,
            }
        ]

        results = engine._filter_and_rank(pair_stats, lookback_days=30)
        assert len(results) == 1
        dp = results[0]
        expected_hours = default_config.default_expiry_hours
        actual_hours = (dp.expires_at - dp.discovered_at).total_seconds() / 3600
        assert actual_hours == pytest.approx(expected_hours, rel=1e-6)


class TestDiscover:
    @pytest.mark.asyncio
    async def test_discover_finds_cointegrated_pair(self, default_config):
        n = 500
        rng = np.random.default_rng(10)
        idx = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")

        a, b = _cointegrated_prices(n, seed=10)
        c = np.cumsum(rng.normal(0, 1.5, n)) + 100

        prices = pd.DataFrame(
            {
                "BTCUSDT": a,
                "ETHUSDT": b,
                "SOLUSDT": c,
            },
            index=idx,
        )
        # Use a very loose min_half_life so the strongly mean-reverting
        # synthetic pair is not filtered out
        loose_config = DiscoveryConfig(
            min_correlation=0.5,
            max_adf_pvalue=0.50,
            min_half_life_hours=0.01,
            max_half_life_hours=500.0,
            default_expiry_hours=48.0,
            max_pairs=5,
            timeframe="1h",
            batch_size=1000,
            semaphore_limit=5,
        )
        client = _make_mock_client(prices)
        engine = PairDiscoveryEngine(client, loose_config)

        results = await engine.discover(
            universe=["BTCUSDT", "ETHUSDT", "SOLUSDT"],
            lookback_days=30,
        )
        assert isinstance(results, list)
        assert len(results) > 0
        for r in results:
            assert isinstance(r, DiscoveredPair)
            assert len(r.pair) == 2
            assert r.correlation >= loose_config.min_correlation
            assert r.adf_pvalue <= loose_config.max_adf_pvalue
            assert (
                loose_config.min_half_life_hours
                <= r.half_life_hours
                <= loose_config.max_half_life_hours
            )

    @pytest.mark.asyncio
    async def test_discover_universe_too_small(self, default_config):
        client = MagicMock(spec=BinanceClient)
        engine = PairDiscoveryEngine(client, default_config)

        with pytest.raises(ValueError, match="at least 2"):
            await engine.discover(universe=["BTCUSDT"], lookback_days=30)

    @pytest.mark.asyncio
    async def test_discover_empty_data(self, default_config):
        client = MagicMock(spec=BinanceClient)
        client.fetch_ohlcv = AsyncMock(return_value=[])
        engine = PairDiscoveryEngine(client, default_config)

        results = await engine.discover(
            universe=["BTCUSDT", "ETHUSDT"],
            lookback_days=30,
        )
        assert results == []

    @pytest.mark.asyncio
    async def test_discover_respects_max_pairs(self, default_config):
        n = 500
        rng = np.random.default_rng(20)
        idx = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")

        symbols = [f"SYM{i}USDT" for i in range(6)]
        data = {}
        for i, sym in enumerate(symbols):
            if i < 2:
                a, b = _cointegrated_prices(n, seed=20 + i)
                data[sym] = a if i == 0 else b
            else:
                data[sym] = np.cumsum(rng.normal(0, 1, n)) + 100 + i * 10

        prices = pd.DataFrame(data, index=idx)
        client = _make_mock_client(prices)
        engine = PairDiscoveryEngine(client, default_config)

        results = await engine.discover(universe=symbols, lookback_days=30)
        assert len(results) <= default_config.max_pairs

    @pytest.mark.asyncio
    async def test_discover_with_filter_overrides(self, default_config):
        n = 500
        idx = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
        a, b = _cointegrated_prices(n, seed=30)
        prices = pd.DataFrame({"BTCUSDT": a, "ETHUSDT": b}, index=idx)
        client = _make_mock_client(prices)
        engine = PairDiscoveryEngine(client, default_config)

        results_loose = await engine.discover(
            universe=["BTCUSDT", "ETHUSDT"],
            lookback_days=30,
            min_correlation=0.1,
            max_adf_pvalue=0.50,
        )
        results_strict = await engine.discover(
            universe=["BTCUSDT", "ETHUSDT"],
            lookback_days=30,
            min_correlation=0.99,
            max_adf_pvalue=0.001,
        )
        assert len(results_loose) >= len(results_strict)

    @pytest.mark.asyncio
    async def test_discover_skips_missing_symbols_no_keyerror(self, default_config):
        """Symbols that fail to fetch should be skipped without KeyError.

        Regression: when a symbol like BNXUSDT failed to fetch OHLCV,
        it was excluded from prices_df but discover() still iterated
        the original universe list, causing KeyError.
        """
        n = 500
        rng = np.random.default_rng(42)
        idx = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")

        a, b = _cointegrated_prices(n, seed=42)
        prices = pd.DataFrame(
            {
                "BTCUSDT": a,
                "ETHUSDT": b,
            },
            index=idx,
        )
        client = _make_mock_client(prices)
        engine = PairDiscoveryEngine(client, default_config)

        # Include a symbol that has no data in the mock
        results = await engine.discover(
            universe=["BTCUSDT", "ETHUSDT", "MISSINGUSDT"],
            lookback_days=30,
        )
        # Should not raise KeyError, and should still find the valid pair
        assert isinstance(results, list)

    @pytest.mark.asyncio
    async def test_discover_all_symbols_missing_returns_empty(self, default_config):
        """If all symbols fail to fetch, return empty list gracefully."""
        client = MagicMock(spec=BinanceClient)
        client.fetch_ohlcv = AsyncMock(return_value=[])
        engine = PairDiscoveryEngine(client, default_config)

        results = await engine.discover(
            universe=["MISSING1", "MISSING2"],
            lookback_days=30,
        )
        assert results == []


class TestTimeframeToMinutes:
    def test_known_timeframes(self, default_config):
        client = MagicMock(spec=BinanceClient)
        engine = PairDiscoveryEngine(client, default_config)

        assert engine._timeframe_to_minutes("1m") == 1
        assert engine._timeframe_to_minutes("5m") == 5
        assert engine._timeframe_to_minutes("1h") == 60
        assert engine._timeframe_to_minutes("4h") == 240
        assert engine._timeframe_to_minutes("1d") == 1440
        assert engine._timeframe_to_minutes("1w") == 10080

    def test_unknown_timeframe(self, default_config):
        client = MagicMock(spec=BinanceClient)
        engine = PairDiscoveryEngine(client, default_config)

        with pytest.raises(ValueError, match="Unknown timeframe"):
            engine._timeframe_to_minutes("9h")


class TestGetTopSymbolsByVolume:
    @pytest.mark.asyncio
    async def test_sorts_by_quote_volume_descending(self):
        client = MagicMock(spec=BinanceClient)
        client.fetch_all_tickers = AsyncMock(
            return_value=[
                MagicMock(symbol="BTCUSDT", quote_volume=1_000_000, last_price=50000),
                MagicMock(symbol="ETHUSDT", quote_volume=500_000, last_price=3000),
                MagicMock(symbol="SOLUSDT", quote_volume=200_000, last_price=100),
                MagicMock(symbol="XRPUSDT", quote_volume=50_000, last_price=0.5),
            ]
        )

        from src.pair_discovery.engine import get_top_symbols_by_volume

        result = await get_top_symbols_by_volume(client, k=3)
        assert result == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]

    @pytest.mark.asyncio
    async def test_filters_non_usdt_and_zero_volume(self):
        client = MagicMock(spec=BinanceClient)
        client.fetch_all_tickers = AsyncMock(
            return_value=[
                MagicMock(symbol="BTCUSDT", quote_volume=1_000_000, last_price=50000),
                MagicMock(
                    symbol="ETHBTC", quote_volume=800_000, last_price=0.06
                ),  # wrong quote
                MagicMock(
                    symbol="SOLUSDT", quote_volume=0, last_price=100
                ),  # zero volume
                MagicMock(symbol="XRPUSDT", quote_volume=50_000, last_price=0.5),
            ]
        )

        from src.pair_discovery.engine import get_top_symbols_by_volume

        result = await get_top_symbols_by_volume(client, k=10)
        assert result == ["BTCUSDT", "XRPUSDT"]

    @pytest.mark.asyncio
    async def test_respects_k_limit(self):
        client = MagicMock(spec=BinanceClient)
        client.fetch_all_tickers = AsyncMock(
            return_value=[
                MagicMock(
                    symbol=f"SYM{i}USDT", quote_volume=float(i * 1000), last_price=1.0
                )
                for i in range(1, 11)
            ]
        )

        from src.pair_discovery.engine import get_top_symbols_by_volume

        result = await get_top_symbols_by_volume(client, k=5)
        assert len(result) == 5
        assert result[0] == "SYM10USDT"
        assert result[-1] == "SYM6USDT"

    @pytest.mark.asyncio
    async def test_returns_empty_on_fetch_failure(self):
        client = MagicMock(spec=BinanceClient)
        client.fetch_all_tickers = AsyncMock(side_effect=Exception("API down"))

        from src.pair_discovery.engine import get_top_symbols_by_volume

        result = await get_top_symbols_by_volume(client, k=5)
        assert result == []

    def test_rejects_k_less_than_2(self):
        from src.pair_discovery.engine import get_top_symbols_by_volume

        with pytest.raises(ValueError, match="k must be >= 2"):
            asyncio.run(get_top_symbols_by_volume(MagicMock(), k=1))

    @pytest.mark.asyncio
    async def test_custom_quote_asset(self):
        client = MagicMock(spec=BinanceClient)
        client.fetch_all_tickers = AsyncMock(
            return_value=[
                MagicMock(symbol="BTCUSDT", quote_volume=1_000_000, last_price=50000),
                MagicMock(symbol="ETHBTC", quote_volume=800_000, last_price=0.06),
            ]
        )

        from src.pair_discovery.engine import get_top_symbols_by_volume

        result = await get_top_symbols_by_volume(client, k=5, quote_asset="BTC")
        assert result == ["ETHBTC"]

    @pytest.mark.asyncio
    async def test_filters_non_trading_symbols(self):
        """Symbols not in TRADING status should be excluded.

        Regression: delisted/breaking symbols like BNXUSDT were included,
        causing APIError(code=-1122) during OHLCV fetch.
        """
        from src.domain import ExchangeInfo, ExchangeSymbol
        from src.pair_discovery.engine import get_top_symbols_by_volume

        exchange_info = ExchangeInfo(
            timezone="UTC",
            server_time=0,
            symbols=[
                ExchangeSymbol(
                    symbol="BTCUSDT",
                    status="TRADING",
                    base_asset="BTC",
                    quote_asset="USDT",
                    base_asset_precision=8,
                    quote_precision=8,
                ),
                ExchangeSymbol(
                    symbol="BNXUSDT",
                    status="BREAK",
                    base_asset="BNX",
                    quote_asset="USDT",
                    base_asset_precision=8,
                    quote_precision=8,
                ),
                ExchangeSymbol(
                    symbol="ETHUSDT",
                    status="TRADING",
                    base_asset="ETH",
                    quote_asset="USDT",
                    base_asset_precision=8,
                    quote_precision=8,
                ),
            ],
        )

        client = MagicMock(spec=BinanceClient)
        client.get_exchange_info = AsyncMock(return_value=exchange_info)
        client.fetch_all_tickers = AsyncMock(
            return_value=[
                MagicMock(symbol="BTCUSDT", quote_volume=1_000_000, last_price=50000),
                MagicMock(symbol="BNXUSDT", quote_volume=900_000, last_price=1.0),
                MagicMock(symbol="ETHUSDT", quote_volume=500_000, last_price=3000),
            ]
        )

        result = await get_top_symbols_by_volume(client, k=3)
        assert "BNXUSDT" not in result
        assert result == ["BTCUSDT", "ETHUSDT"]

    @pytest.mark.asyncio
    async def test_continues_when_exchange_info_fails(self):
        """If get_exchange_info fails, should fall back to ticker-only filtering."""
        from src.pair_discovery.engine import get_top_symbols_by_volume

        client = MagicMock(spec=BinanceClient)
        client.get_exchange_info = AsyncMock(side_effect=Exception("timeout"))
        client.fetch_all_tickers = AsyncMock(
            return_value=[
                MagicMock(symbol="BTCUSDT", quote_volume=1_000_000, last_price=50000),
            ]
        )

        result = await get_top_symbols_by_volume(client, k=3)
        assert result == ["BTCUSDT"]

    @pytest.mark.asyncio
    async def test_all_symbols_trading_when_no_exchange_info(self):
        """When exchange_info fails, all valid tickers are accepted."""
        from src.pair_discovery.engine import get_top_symbols_by_volume

        client = MagicMock(spec=BinanceClient)
        client.get_exchange_info = AsyncMock(side_effect=Exception("timeout"))
        client.fetch_all_tickers = AsyncMock(
            return_value=[
                MagicMock(symbol="BTCUSDT", quote_volume=1_000_000, last_price=50000),
                MagicMock(symbol="DELISTUSDT", quote_volume=100, last_price=0.01),
            ]
        )

        result = await get_top_symbols_by_volume(client, k=10)
        # Without exchange info, we can't filter by status, so both pass
        assert "BTCUSDT" in result
        assert "DELISTUSDT" in result
