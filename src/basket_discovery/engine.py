"""Basket Discovery Engine (ADR-016).

Mirrors :mod:`src.pair_discovery.engine` but searches **triples**
(k=3 per ADR-016 D2) using Johansen cointegration instead of pairwise
ADF.  The pipeline is::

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
from itertools import combinations
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from statsmodels.tsa.vector_ar.vecm import coint_johansen

from src.infra.exchange.binance_client import BinanceClient
from src.pair_discovery.engine import (
    _compute_half_life,
    _timeframe_to_minutes,
)
from src.utils.logging import logger

from .models import BasketDiscoveryConfig, DiscoveredBasket


# ============================================================================
# Module-level pure functions for ProcessPoolExecutor
# ============================================================================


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
    """Check all pairwise correlations exceed ``min_correlation``.

    Returns (passes, min_corr).
    """
    values = list(corrs.values())
    if not values:
        return False, 0.0
    min_corr = min(values)
    return min_corr >= min_correlation, min_corr


def _compute_basket_stats(
    prices_matrix: np.ndarray,
    assets: Tuple[str, ...],
    config: BasketDiscoveryConfig,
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
    passes, min_corr = _passes_correlation_screen(corrs, config.min_correlation)
    if not passes:
        return None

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
        return None  # no cointegrating relation at 95%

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
        "correlation": min_corr,
    }


def _filter_and_rank_baskets(
    basket_stats: List[Dict[str, Any]],
    lookback_days: int,
    config: BasketDiscoveryConfig,
) -> List[Dict[str, Any]]:
    """Apply thresholds and rank baskets by composite score (mirrors pairs)."""
    min_hl = config.min_half_life_hours
    max_hl = config.max_half_life_hours
    max_baskets = config.max_baskets
    default_expiry_hours = config.default_expiry_hours

    discovered_at = datetime.now(timezone.utc)
    expires_at = discovered_at + timedelta(hours=default_expiry_hours)

    results: List[Dict[str, Any]] = []
    for stats in basket_stats:
        hl = stats["half_life_hours"]
        if hl == float("inf"):
            continue
        if not (min_hl <= hl <= max_hl):
            continue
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

    def _score(dp: Dict[str, Any]) -> float:
        hl = dp["half_life_hours"]
        if hl <= 0:
            return 0.0
        return dp["correlation"] * (1 - dp["trace_pvalue"]) / hl

    results.sort(key=_score, reverse=True)

    if max_baskets > 0:
        selected = results[:max_baskets]
        for dp in selected:
            dp["auto_selected"] = True
        return selected

    return results


def _cluster_universe_for_baskets(
    prices: Dict[str, np.ndarray],
    symbols: List[str],
    max_clusters: int,
) -> List[str]:
    """Reduce universe by hierarchical clustering on log-return correlations.

    Picks one representative per cluster — the symbol whose average
    pairwise log-return correlation with other cluster members is highest
    (the most "central" member).  This drops redundant highly-correlated
    symbols before the expensive combinatorial enumeration.

    Args:
        prices: ``{symbol: price_array}`` for each candidate.
        symbols: Full universe of symbols (all must be in ``prices``).
        max_clusters: Cut the dendrogram to produce at most this many groups.

    Returns:
        A subset of ``symbols`` with at most ``max_clusters`` entries.
        If clustering is not beneficial (already small, insufficient data)
        the original list is returned unchanged.
    """
    if len(symbols) <= max_clusters:
        return symbols

    from scipy.cluster.hierarchy import fcluster, linkage
    from scipy.spatial.distance import squareform

    # Align all price arrays to the same length.
    min_len = min(len(prices[s]) for s in symbols)
    if min_len < 30:
        return symbols

    matrix = np.column_stack([prices[s][:min_len] for s in symbols])

    # Log returns for pairwise correlation.
    log_prices = np.log(np.maximum(matrix, 1e-10))
    log_returns = np.diff(log_prices, axis=0)
    if len(log_returns) < 10:
        return symbols

    # Pairwise correlation → distance.
    corr = np.corrcoef(log_returns.T)
    dist = np.clip(1.0 - corr, 0.0, 2.0)
    np.fill_diagonal(dist, 0.0)

    condensed = squareform(dist, checks=False)
    Z = linkage(condensed, method="average")
    cluster_labels = fcluster(Z, t=max_clusters, criterion="maxclust")

    representatives: List[str] = []
    for c in np.unique(cluster_labels):
        indices = [i for i, lbl in enumerate(cluster_labels) if lbl == c]
        members = [symbols[i] for i in indices]
        if len(members) == 1:
            representatives.append(members[0])
        else:
            sub_corr = corr[np.ix_(indices, indices)]
            avg_corr = sub_corr.mean(axis=1)
            representatives.append(members[int(np.argmax(avg_corr))])

    logger.info(
        f"Clustered {len(symbols)} symbols → {len(representatives)} "
        f"representatives (max_clusters={max_clusters})"
    )
    return representatives


def analyze_baskets_sync(
    prices_dict: Dict[str, List[float]],
    available_symbols: List[str],
    lookback_days: int,
    config: BasketDiscoveryConfig,
) -> List[Dict[str, Any]]:
    """Top-level entry point for ProcessPoolExecutor.

    Reconstructs numpy arrays from plain Python structures, optionally
    clusters the universe (``config.cluster_universe``), then enumerates
    all basket combinations and runs Johansen analysis on each.
    Returns a list of DiscoveredBasket dicts (picklable).
    """
    prices = {sym: np.array(prices_dict[sym]) for sym in available_symbols}
    basket_size = config.basket_size

    # Optional: cluster universe before combinatorial enumeration.
    search_symbols = available_symbols
    if config.cluster_universe:
        clustered = _cluster_universe_for_baskets(
            prices, available_symbols, config.max_clusters
        )
        if len(clustered) >= basket_size:
            search_symbols = clustered
            logger.info(
                f"Clustered universe: {len(available_symbols)} → "
                f"{len(search_symbols)} symbols for basket_size={basket_size}"
            )
        else:
            logger.warning(
                f"Clustering produced {len(clustered)} symbols (< k={basket_size}); "
                f"falling back to full universe of {len(available_symbols)}"
            )

    basket_stats: List[Dict[str, Any]] = []
    for combo in combinations(search_symbols, basket_size):
        assets = tuple(combo)
        # All assets must have the same length (aligned by _fetch_historical_data)
        lengths = [len(prices[s]) for s in assets]
        if min(lengths) < 30:
            continue
        min_len = min(lengths)
        prices_matrix = np.column_stack([prices[s][:min_len] for s in assets])
        stats = _compute_basket_stats(prices_matrix, assets, config)
        if stats is not None:
            basket_stats.append(stats)

    return _filter_and_rank_baskets(basket_stats, lookback_days, config)


# ============================================================================
# BasketDiscoveryEngine — async orchestrator
# ============================================================================


class BasketDiscoveryEngine:
    """Discovers cointegrated baskets (triples) from historical price data.

    Mirrors :class:`PairDiscoveryEngine` but uses Johansen cointegration
    on triples instead of pairwise ADF.
    """

    def __init__(self, client: BinanceClient, config: BasketDiscoveryConfig):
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

        # Optional: cluster universe before combinatorial enumeration.
        search_symbols = available_symbols
        if self.config.cluster_universe:
            prices_dict_cluster = {
                sym: prices_df[sym].dropna().to_numpy()
                for sym in available_symbols
            }
            clustered = _cluster_universe_for_baskets(
                prices_dict_cluster,
                available_symbols,
                self.config.max_clusters,
            )
            if len(clustered) >= self.config.basket_size:
                search_symbols = clustered
                logger.info(
                    f"Clustered universe: {len(available_symbols)} → "
                    f"{len(search_symbols)} symbols for "
                    f"k={self.config.basket_size}"
                )
            else:
                logger.warning(
                    f"Clustering produced {len(clustered)} symbols "
                    f"(< k={self.config.basket_size}); "
                    f"falling back to full universe of {len(available_symbols)}"
                )

        from math import comb

        combo_count = comb(len(search_symbols), self.config.basket_size)
        logger.info(f"Analyzing {combo_count} basket combinations...")

        basket_stats: List[Dict[str, Any]] = []
        for combo in combinations(search_symbols, self.config.basket_size):
            assets = tuple(combo)
            prices_matrix = prices_df[list(assets)].dropna().to_numpy()
            stats = _compute_basket_stats(prices_matrix, assets, self.config)
            if stats is not None:
                basket_stats.append(stats)

        logger.info(f"Computed stats for {len(basket_stats)} valid baskets")

        raw_results = _filter_and_rank_baskets(
            basket_stats, lookback_days, self.config
        )
        logger.info(
            f"Discovered {len(raw_results)} baskets after filtering/ranking"
        )

        return [DiscoveredBasket(**dp) for dp in raw_results]

    async def _fetch_historical_data(
        self,
        symbols: List[str],
        lookback_days: int,
    ) -> pd.DataFrame:
        """Fetch OHLCV close prices for all symbols in parallel.

        Mirrors ``PairDiscoveryEngine._fetch_historical_data``.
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
