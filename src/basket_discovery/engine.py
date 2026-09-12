"""Basket Discovery Engine (ADR-016).

Discovers cointegrated baskets using Johansen cointegration. The
pipeline is::

    1. Correlation pre-screen  — keep triples where ALL 3 pairwise
       log-return correlations exceed ``min_correlation``.
    2. Johansen test           — ``coint_johansen`` on the log-price
       matrix; keep triples with r >= 1 at ``max_trace_pvalue``.
    3. Extract ``w``           — the eigenvector for the strongest
       cointegrating relation.
    4. Spread + half-life      — ``spread = w · log_prices``; AR(1)
       half-life (reuses the pair engine's pure function).
    5. Composite ranking       — ``correlation × (1 − trace_pvalue) / half_life``.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd  # type: ignore[import-untyped]
from statsmodels.tsa.vector_ar.vecm import (
    coint_johansen  # type: ignore[import-untyped]
)

from src.basket_discovery.universe.grouper import (
    correlation_clusters,
    filter_pairs_by_cluster,
)
from src.sampling.policy import SamplePolicy
from src.sampling.rng import rng_for_run
from src.basket_discovery.universe.binance_volume import get_top_symbols_by_volume
from src.infra.exchange.base import BaseExchangeClient
from src.utils.logging import logger

from .models import BasketDiscoveryConfig, DiscoveredBasket

# ============================================================================
# Module-level pure functions for ProcessPoolExecutor
# ============================================================================


def _timeframe_to_minutes(timeframe: str) -> int:
    """Convert timeframe string to minutes."""
    mapping = {
        "1m": 1,
        "3m": 3,
        "5m": 5,
        "15m": 15,
        "30m": 30,
        "1h": 60,
        "2h": 120,
        "4h": 240,
        "6h": 360,
        "8h": 480,
        "12h": 720,
        "1d": 1440,
        "3d": 4320,
        "1w": 10080,
    }
    if timeframe not in mapping:
        raise ValueError(f"Unknown timeframe: {timeframe}")
    return mapping[timeframe]


def _compute_half_life(spread: np.ndarray, timeframe: str = "1h") -> float:
    """Compute half-life of mean reversion via AR(1) on the spread.

    Fits: spread_t = rho * spread_{t-1} + epsilon
    half_life = -ln(2) / ln(rho)
    """
    if len(spread) < 2:
        return float("inf")

    spread_lag = spread[:-1]
    spread_diff = np.diff(spread)

    spread_lag_mean = np.mean(spread_lag)
    spread_diff_mean = np.mean(spread_diff)

    numerator = np.sum(
        (spread_lag - spread_lag_mean) * (spread_diff - spread_diff_mean)
    )
    denominator = np.sum((spread_lag - spread_lag_mean) ** 2)

    if denominator == 0:
        return float("inf")

    beta_ols = numerator / denominator
    rho = 1 + beta_ols

    if rho <= 0 or rho >= 1:
        return float("inf")

    half_life = float(-np.log(2) / np.log(rho))

    if not np.isfinite(half_life) or half_life < 0:
        return float("inf")

    timeframe_minutes = _timeframe_to_minutes(timeframe)
    return half_life * (timeframe_minutes / 60.0)


def _pairwise_correlations(
    log_returns: np.ndarray,
    assets: Tuple[str, ...],
) -> Dict[Tuple[str, str], float]:
    """Compute all pairwise log-return correlations for a basket."""
    n = len(assets)
    corrs: Dict[Tuple[str, str], float] = {}
    for i in range(n):
        for j in range(i + 1, n):
            std_i = np.std(log_returns[:, i])
            std_j = np.std(log_returns[:, j])
            if std_i == 0 or std_j == 0:
                corrs[(assets[i], assets[j])] = 0.0
                continue
            c = float(np.corrcoef(log_returns[:, i], log_returns[:, j])[0, 1])
            if np.isnan(c):
                c = 0.0
            corrs[(assets[i], assets[j])] = c
    return corrs


def _passes_correlation_screen(
    corrs: Dict[Tuple[str, str], float],
    min_correlation: float,
) -> Tuple[bool, float]:
    """Check the **average** pairwise correlation exceeds ``min_correlation``.

    For pairs (k=2) ``mean == min`` so behaviour is identical to the pair
    engine.  For baskets (k≥3) the mean across all C(k,2) pairs captures
    overall co-movement better than the minimum — requiring *every* pair
    to exceed the threshold is unreasonably tight for larger baskets.

    Returns (passes, mean_corr).
    """
    values = list(corrs.values())
    if not values:
        return False, 0.0
    mean_corr = float(np.mean(values))
    return mean_corr >= min_correlation, mean_corr


def _compute_basket_stats(
    prices_matrix: np.ndarray,
    assets: Tuple[str, ...],
    config: BasketDiscoveryConfig,
    counters: Optional[Dict[str, int]] = None,
) -> Optional[Dict[str, Any]]:
    """Compute Johansen cointegration statistics for a basket of assets.

    Args:
        prices_matrix: Close prices shape (n_samples, n_assets)
        assets: Tuple of asset symbols
        config: Basket discovery config

    Returns:
        Dict with cointegrating_vector, spread_mean, spread_std,
        half_life_hours, trace_pvalue, correlation — or None if the
        basket fails any filter.
    """
    if len(prices_matrix) < 30:
        return None
    if np.any(prices_matrix <= 0):
        return None

    log_prices = np.log(prices_matrix)

    # Log returns for the correlation pre-screen
    log_returns = np.diff(log_prices, axis=0)
    if len(log_returns) < 10:
        return None

    # --- Step 1: correlation pre-screen ---
    corrs = _pairwise_correlations(log_returns, assets)
    passes, mean_corr = _passes_correlation_screen(corrs, config.min_correlation)
    if not passes:
        if counters is not None:
            counters["correlation_failed"] += 1
        return None
    if counters is not None:
        counters["correlation_passed"] += 1

    # --- Step 2: Johansen test ---
    # det_order=-1: no deterministic trend; k_ar_diff=1: one lag difference
    # (standard choices for financial price series).
    try:
        result = coint_johansen(log_prices, det_order=0, k_ar_diff=1)
    except Exception as e:
        logger.debug(f"Johansen failed for {assets}: {e}")
        return None

    # Trace statistics and critical values.  result.trace_stat gives the
    # trace statistics for r=0, r<=1, ...  We test the strongest relation
    # (r=0 → r>=1): if trace_stat[0] > crit_val[0] at the chosen
    # significance level, there is at least one cointegrating vector.
    trace_stats = result.trace_stat
    trace_crit = result.cvt  # critical values [90%, 95%, 99%]
    eigenvectors = result.evec  # (n_assets, n_assets) — columns are vectors

    if trace_stats is None or trace_crit is None or eigenvectors is None:
        return None

    # Use the 95% critical value (index 1) for the strongest relation (r=0).
    if len(trace_stats) == 0 or len(trace_crit) == 0:
        return None
    trace_stat_0 = float(trace_stats[0])
    if trace_crit.ndim == 2:
        crit_95 = float(trace_crit[0, 1])
    else:
        crit_95 = float(trace_crit[0][1])

    # Approximate p-value: we don't have the exact distribution, so we
    # use the trace_stat / crit_95 ratio as a proxy.  If trace_stat >
    # crit_95, we accept the relation and set a conservative p-value
    # (0.05).  A more precise p-value would require tabulated critical
    # values or a bootstrap; the composite ranking uses this as a
    # relative score, so the proxy is sufficient for ranking.
    if trace_stat_0 <= crit_95:
        if counters is not None:
            counters["johansen_failed"] += 1
        return None  # no cointegrating relation at 95%
    if counters is not None:
        counters["johansen_passed"] += 1

    trace_pvalue = 0.05  # conservative (passed 95% critical value)

    # --- Step 3: extract the cointegrating vector ---
    # The first column of eigenvectors corresponds to the largest
    # eigenvalue (the strongest cointegrating relation).
    w = eigenvectors[:, 0]

    # Normalize: divide by the first non-zero component so the vector
    # has a consistent sign convention (first component positive).
    first_nonzero = w[np.argmax(np.abs(w) > 1e-10)]
    if abs(first_nonzero) < 1e-10:
        return None
    w = w / first_nonzero

    # --- Step 4: spread + half-life ---
    spread = log_prices @ w
    if np.std(spread) == 0:
        return None

    spread_mean = float(np.mean(spread))
    spread_std = float(np.std(spread))

    half_life = _compute_half_life(spread, config.timeframe)

    if not np.isfinite(half_life) or half_life <= 0:
        return None

    return {
        "assets": assets,
        "cointegrating_vector": tuple(float(x) for x in w),
        "spread_mean": spread_mean,
        "spread_std": spread_std,
        "half_life_hours": half_life,
        "trace_pvalue": trace_pvalue,
        "correlation": mean_corr,
    }


def _filter_and_rank_baskets(
    basket_stats: List[Dict[str, Any]],
    lookback_days: int,
    config: BasketDiscoveryConfig,
) -> List[Dict[str, Any]]:
    """Apply thresholds and rank baskets by composite score (mirrors pairs).

    Expiry is per-basket: ``expiry_multiplier × half_life_hours``,
    capped at ``max_expiry_hours``.  This is necessary because basket
    statistics are frozen at discovery (unlike pair statistics which are
    recomputed every tick), so the validity window scales with the
    relationship's own time constant.
    """
    min_hl = config.min_half_life_hours
    max_hl = config.max_half_life_hours
    max_baskets = config.max_baskets
    expiry_multiplier = config.expiry_multiplier
    max_expiry_hours = config.max_expiry_hours

    discovered_at = datetime.now(timezone.utc)

    results: List[Dict[str, Any]] = []
    half_life_failed = 0
    for stats in basket_stats:
        hl = stats["half_life_hours"]
        if hl == float("inf"):
            half_life_failed += 1
            continue
        if not (min_hl <= hl <= max_hl):
            half_life_failed += 1
            continue

        expiry_hours = min(hl * expiry_multiplier, max_expiry_hours)
        expires_at = discovered_at + timedelta(hours=expiry_hours)

        dp = {
            "assets": stats["assets"],
            "cointegrating_vector": stats["cointegrating_vector"],
            "spread_mean": stats["spread_mean"],
            "spread_std": stats["spread_std"],
            "half_life_hours": hl,
            "trace_pvalue": stats["trace_pvalue"],
            "correlation": stats["correlation"],
            "discovered_at": discovered_at,
            "expires_at": expires_at,
            "lookback_days": lookback_days,
            "auto_selected": False,
        }
        results.append(dp)

    hl_pass = len(basket_stats) - half_life_failed
    if half_life_failed:
        logger.info(
            f"Half-life filter: {hl_pass}/{len(basket_stats)} passed "
            f"(failed: {half_life_failed})"
        )

    def _score(dp: Dict[str, Any]) -> float:
        hl = dp["half_life_hours"]
        if hl <= 0:
            return 0.0
        return float(dp["correlation"] * (1 - dp["trace_pvalue"]) / hl)

    results.sort(key=_score, reverse=True)

    selected = _select_diverse_baskets(
        results,
        max_baskets=max_baskets,
        max_symbol_appearances=config.max_symbol_appearances,
    )
    for dp in selected:
        dp["auto_selected"] = True
    return selected


def _select_diverse_baskets(
    ranked: List[Dict[str, Any]],
    *,
    max_baskets: int,
    max_symbol_appearances: Optional[int],
) -> List[Dict[str, Any]]:
    """Take top-scoring baskets with an optional per-symbol appearance cap.

    Without a cap this is ``ranked[:max_baskets]``. With a cap, skip any
    candidate that would push a symbol past ``max_symbol_appearances`` so
    one hub asset cannot dominate the selected set.
    """
    if max_baskets <= 0:
        return list(ranked)

    if max_symbol_appearances is None:
        return ranked[:max_baskets]

    selected: List[Dict[str, Any]] = []
    appearances: Dict[str, int] = {}
    skipped = 0
    for dp in ranked:
        assets = dp["assets"]
        if any(appearances.get(a, 0) >= max_symbol_appearances for a in assets):
            skipped += 1
            continue
        selected.append(dp)
        for a in assets:
            appearances[a] = appearances.get(a, 0) + 1
        if len(selected) >= max_baskets:
            break

    if skipped:
        logger.info(
            f"Diversity filter: selected {len(selected)}/{max_baskets} "
            f"(skipped {skipped} hub-overlapping baskets, "
            f"max_symbol_appearances={max_symbol_appearances})"
        )
    return selected


def _basket_composite_score(stats: Dict[str, Any]) -> float:
    """Composite ranking score (mirrors DiscoveredBasket.score)."""
    hl = stats["half_life_hours"]
    if hl <= 0:
        return 0.0
    return float(stats["correlation"] * (1 - stats["trace_pvalue"]) / hl)


def _select_seed_pairs(
    all_pairs: List[Tuple[float, str, str]],
    config: BasketDiscoveryConfig,
) -> List[Tuple[str, str]]:
    """Choose greedy seed pairs (top or weighted sample; ADR-022)."""
    seed_count = config.greedy_seed_pairs
    if config.seed_sample_method == "weighted_corr":
        min_corr = config.min_pair_correlation
        if min_corr is None:
            min_corr = config.min_correlation
        eligible = [(c, s1, s2) for c, s1, s2 in all_pairs if c >= min_corr]
        if not eligible:
            eligible = all_pairs[: seed_count * 2]
        weights = [max(c, 0.01) for c, _, _ in eligible]
        policy = SamplePolicy(sample_size=seed_count, seed=config.sample_seed)
        rng = rng_for_run(policy, "greedy_seed_pairs")
        seen: Set[Tuple[str, str]] = set()
        out: List[Tuple[str, str]] = []
        attempts = 0
        max_attempts = max(seed_count * 20, len(eligible))
        while len(out) < seed_count and attempts < max_attempts:
            _, s1, s2 = rng.choices(eligible, weights=weights, k=1)[0]
            attempts += 1
            key = (s1, s2) if s1 <= s2 else (s2, s1)
            if key in seen:
                continue
            seen.add(key)
            out.append((s1, s2))
        return out
    return [(s1, s2) for _, s1, s2 in all_pairs[:seed_count]]


def _greedy_basket_search(
    prices_df: pd.DataFrame,
    config: BasketDiscoveryConfig,
) -> List[Dict[str, Any]]:
    """Greedy construction: start with best seed pairs, iteratively add symbols.

    For each of the top ``greedy_seed_pairs`` correlated pairs, expands to
    ``basket_size`` by adding the candidate that maximises the composite
    score at each step.  This explores the full universe without
    combinatorial explosion: O(seed_pairs × basket_size × n) Johansen
    tests instead of O(C(n, basket_size)).

    Returns a list of unranked result dicts (no half-life / ranking applied).
    """
    symbols = list(prices_df.columns)
    basket_size = config.basket_size

    # 1. Pairwise log-return correlation matrix (one-pass, cheap O(n²)).
    log_returns = np.diff(np.log(np.maximum(prices_df.to_numpy(), 1e-10)), axis=0)
    corr_matrix = np.corrcoef(log_returns.T)

    cluster_map = correlation_clusters(symbols, log_returns, config)

    all_pairs: List[Tuple[float, str, str]] = []
    for i in range(len(symbols)):
        corr_row = corr_matrix[i]
        si = symbols[i]
        for j in range(i + 1, len(symbols)):
            c = float(corr_row[j])
            if not np.isnan(c):
                all_pairs.append((c, si, symbols[j]))
    all_pairs.sort(key=lambda x: x[0], reverse=True)
    all_pairs = filter_pairs_by_cluster(all_pairs, cluster_map)

    seed_pairs = _select_seed_pairs(all_pairs, config)
    if not seed_pairs:
        return []

    results: List[Dict[str, Any]] = []
    seen: Set[Tuple[str, ...]] = set()
    counters: Dict[str, int] = {
        "correlation_passed": 0,
        "correlation_failed": 0,
        "johansen_passed": 0,
        "johansen_failed": 0,
    }

    for s1, s2 in seed_pairs:
        basket = [s1, s2]
        remaining = [s for s in symbols if s not in basket]

        while len(basket) < basket_size and remaining:
            best_score = -1.0
            best_sym: Optional[str] = None
            for cand in remaining:
                trial = tuple(basket + [cand])
                mat = prices_df[list(trial)].dropna().to_numpy()
                stats = _compute_basket_stats(mat, trial, config, counters)
                if stats is None:
                    continue
                score = _basket_composite_score(stats)
                if score > best_score:
                    best_score = score
                    best_sym = cand

            if best_sym is None:
                break
            basket.append(best_sym)
            remaining.remove(best_sym)

        if len(basket) == basket_size:
            key = tuple(sorted(basket))
            if key not in seen:
                seen.add(key)
                mat = prices_df[basket].dropna().to_numpy()
                stats = _compute_basket_stats(mat, tuple(basket), config)
                if stats is not None:
                    results.append(stats)

    logger.info(
        f"Greedy search: {len(seed_pairs)} seeds → {len(results)} unique "
        f"baskets (k={basket_size}, universe={len(symbols)} symbols, "
        f"cluster_mode={config.cluster_mode})"
    )
    return results


def analyze_baskets_sync(
    prices_dict: Dict[str, List[float]],
    available_symbols: List[str],
    lookback_days: int,
    config: BasketDiscoveryConfig,
) -> List[Dict[str, Any]]:
    """Top-level entry point for ProcessPoolExecutor (greedy-only).

    Reconstructs numpy arrays from plain Python structures, runs greedy
    basket search on the full universe.  Returns a list of DiscoveredBasket
    dicts (picklable).
    """
    prices = {sym: np.array(prices_dict[sym]) for sym in available_symbols}
    prices_df = pd.DataFrame(prices)
    basket_stats = _greedy_basket_search(prices_df, config)
    return _filter_and_rank_baskets(basket_stats, lookback_days, config)


# ============================================================================
# BasketDiscoveryEngine — async orchestrator
# ============================================================================


class BasketDiscoveryEngine:
    """Discovers cointegrated baskets (triples) from historical price data.

    Uses Johansen cointegration on triples (k=3) for basket discovery.
    """

    def __init__(self, client: BaseExchangeClient, config: BasketDiscoveryConfig):
        self.client = client
        self.config = config

    async def discover(
        self,
        universe: List[str],
        lookback_days: int,
    ) -> List[DiscoveredBasket]:
        """Discover cointegrated baskets from a universe of symbols.

        Args:
            universe: List of trading pair symbols
            lookback_days: Number of days of historical data to analyze

        Returns:
            List of DiscoveredBasket, ranked by composite score (best first)
        """
        if len(universe) < self.config.basket_size:
            raise ValueError(
                f"Universe must contain at least {self.config.basket_size} "
                f"symbols, got {len(universe)}"
            )

        logger.info(
            f"Starting basket discovery: {len(universe)} symbols, "
            f"k={self.config.basket_size}, lookback={lookback_days}d, "
            f"timeframe={self.config.timeframe}"
        )

        prices_df = await self._fetch_historical_data(universe, lookback_days)

        if prices_df.empty:
            logger.warning("No price data fetched, returning empty results")
            return []

        available_symbols = [s for s in universe if s in prices_df.columns]
        dropped = len(universe) - len(available_symbols)
        if dropped:
            logger.warning(f"Dropped {dropped} symbols with no price data")

        logger.info(
            f"Greedy search: {len(available_symbols)} symbols, "
            f"k={self.config.basket_size}, "
            f"seeds={self.config.greedy_seed_pairs}"
        )
        basket_stats = _greedy_basket_search(prices_df, self.config)
        raw_results = _filter_and_rank_baskets(basket_stats, lookback_days, self.config)
        logger.info(f"Discovered {len(raw_results)} baskets after filtering/ranking")

        return [DiscoveredBasket(**dp) for dp in raw_results]

    async def _fetch_historical_data(
        self,
        symbols: List[str],
        lookback_days: int,
    ) -> pd.DataFrame:
        """Fetch OHLCV close prices for all symbols in parallel.

        Fetches and aligns close-price time series for the given symbols.
        """
        end_dt = datetime.now(timezone.utc)
        start_dt = end_dt - timedelta(days=lookback_days)
        start_ms = int(start_dt.timestamp() * 1000)
        end_ms = int(end_dt.timestamp() * 1000)

        timeframe = self.config.timeframe
        batch_size = self.config.batch_size
        timeframe_minutes = _timeframe_to_minutes(timeframe)
        batch_duration_ms = int(batch_size * timeframe_minutes * 60 * 1000)

        sem = asyncio.Semaphore(self.config.semaphore_limit)

        async def _fetch_symbol(symbol: str) -> pd.Series:
            async with sem:
                all_candles: List[Any] = []
                current_start = start_ms
                batch_num = 0

                while current_start < end_ms:
                    batch_num += 1
                    current_end = min(current_start + batch_duration_ms, end_ms)

                    try:
                        candles = await self.client.fetch_ohlcv(
                            symbol=symbol,
                            timeframe=timeframe,
                            limit=batch_size,
                            start_time=current_start,
                            end_time=current_end,
                        )
                    except Exception as e:
                        logger.warning(
                            f"Failed to fetch {symbol} batch {batch_num}: {e}"
                        )
                        break

                    if not candles:
                        break

                    all_candles.extend(candles)

                    last_close_time = int(candles[-1].close_time)
                    next_start = last_close_time + (timeframe_minutes * 60 * 1000)
                    if next_start <= current_start:
                        break
                    current_start = next_start

                if not all_candles:
                    logger.warning(f"No data returned for {symbol}")
                    return pd.Series(name=symbol, dtype=float)

                timestamps = [c.open_time for c in all_candles]
                closes = [c.close for c in all_candles]

                df = pd.DataFrame(
                    {"close": closes},
                    index=pd.to_datetime(timestamps, unit="ms", utc=True),
                )
                df = df[~df.index.duplicated(keep="first")]
                return df["close"].rename(symbol)

        tasks = [_fetch_symbol(s) for s in symbols]
        series_list = await asyncio.gather(*tasks, return_exceptions=True)

        valid_series: List[pd.Series] = []
        for sym, s in zip(symbols, series_list):
            if isinstance(s, BaseException):
                if isinstance(s, Exception):
                    logger.warning(f"Exception fetching {sym}: {s}")
                continue
            if s.empty:
                logger.warning(f"Empty data for {sym}, skipping")
                continue
            valid_series.append(s)

        if not valid_series:
            logger.warning("No valid price series fetched")
            return pd.DataFrame()

        prices_df = pd.concat(valid_series, axis=1)
        prices_df = prices_df.ffill().bfill().dropna()

        logger.info(
            f"Fetched prices: {len(prices_df)} rows x {len(prices_df.columns)} cols "
            f"({prices_df.index[0]} to {prices_df.index[-1]})"
        )
        return prices_df
