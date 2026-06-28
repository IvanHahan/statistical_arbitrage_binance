"""Pair Discovery Engine implementation.

Fetches historical OHLCV data and finds cointegrated pairs for statistical arbitrage.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from itertools import combinations
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd  # type: ignore[import-untyped]
from statsmodels.tsa.stattools import adfuller  # type: ignore[import-untyped]

from src.infra.exchange.binance_client import BinanceClient
from src.utils.logging import logger

from .models import DiscoveredPair, DiscoveryConfig


async def get_top_symbols_by_volume(
    client: BinanceClient,
    k: int,
    quote_asset: str = "USDT",
) -> List[str]:
    """Fetch top k symbols by 24h quote volume from Binance Futures.

    Filters out symbols that are not in TRADING status to avoid
    APIError(code=-1122) "Invalid symbol status" during OHLCV fetch.

    Args:
        client: Binance client instance.
        k: Number of top symbols to return.
        quote_asset: Quote asset to filter by (default: USDT).

    Returns:
        List of symbol names sorted by descending quote volume.
    """
    if k < 2:
        raise ValueError(f"k must be >= 2, got {k}")

    try:
        exchange_info = await client.get_exchange_info()
        valid_symbols = {
            s.symbol for s in exchange_info.symbols if s.status == "TRADING"
        }
    except Exception as e:
        logger.warning(f"Failed to fetch exchange info: {e}")
        valid_symbols = set()

    try:
        tickers = await client.fetch_all_tickers()
    except Exception as e:
        logger.warning(f"Failed to fetch all tickers: {e}")
        return []

    # Filter: quote asset match, non-zero volume, and valid trading status
    filtered = [
        t
        for t in tickers
        if t.symbol.endswith(quote_asset)
        and t.quote_volume > 0
        and t.last_price > 0
        and (not valid_symbols or t.symbol in valid_symbols)
    ]

    # Sort by descending quote volume
    filtered.sort(key=lambda t: t.quote_volume, reverse=True)

    top_k = [t.symbol for t in filtered[:k]]
    logger.info(
        f"Selected top {len(top_k)} {quote_asset} symbols by 24h volume "
        f"(scanned {len(filtered)} total)"
    )
    return top_k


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

    Args:
        spread: Array of spread values
        timeframe: Timeframe string for converting periods to hours

    Returns:
        Half-life in hours (or a large default if non-mean-reverting)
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


def _compute_pair_stats(
    prices1: np.ndarray,
    prices2: np.ndarray,
    timeframe: str = "1h",
) -> Optional[Dict[str, Any]]:
    """Compute cointegration statistics for a pair of price series.

    Args:
        prices1: Close prices for symbol i
        prices2: Close prices for symbol j
        timeframe: Timeframe string for half-life computation

    Returns:
        Dict with correlation, hedge_ratio, adf_pvalue, half_life_hours,
        current_zscore, avg_spread — or None if computation fails
    """
    if len(prices1) < 30 or len(prices2) < 30:
        return None

    if np.any(prices1 <= 0) or np.any(prices2 <= 0):
        return None

    log_p1 = np.log(prices1)
    log_p2 = np.log(prices2)

    log_ret1 = np.diff(log_p1)
    log_ret2 = np.diff(log_p2)

    if len(log_ret1) < 10 or len(log_ret2) < 10:
        return None

    if np.std(log_ret1) == 0 or np.std(log_ret2) == 0:
        return None

    correlation = float(np.corrcoef(log_ret1, log_ret2)[0, 1])

    if np.isnan(correlation):
        return None

    try:
        beta = float(
            np.linalg.lstsq(prices2[:, np.newaxis], prices1[:, np.newaxis], rcond=None)[
                0
            ][0][0]
        )
    except Exception:
        return None

    if not np.isfinite(beta) or beta == 0:
        return None

    spread = prices1 - beta * prices2

    if np.std(spread) == 0:
        return None

    try:
        adf_result = adfuller(spread, regression="ct", autolag="AIC")
        adf_pvalue = float(adf_result[1])
    except Exception:
        adf_pvalue = 1.0

    half_life = _compute_half_life(spread, timeframe)

    current_spread = spread[-1]
    mean_spread = float(np.mean(spread))
    std_spread = float(np.std(spread))
    current_zscore = (
        (current_spread - mean_spread) / std_spread if std_spread > 0 else 0.0
    )
    avg_spread = mean_spread

    return {
        "correlation": correlation,
        "hedge_ratio": beta,
        "adf_pvalue": adf_pvalue,
        "half_life_hours": half_life,
        "current_zscore": float(current_zscore),
        "avg_spread": avg_spread,
    }


def _filter_and_rank_sync(
    pair_stats: List[Dict[str, Any]],
    lookback_days: int,
    config: DiscoveryConfig,
    **filters: Any,
) -> List[Dict[str, Any]]:
    """Apply thresholds and rank pairs by composite score.

    Pure function version that returns dicts (picklable)
    instead of DiscoveredPair objects.

    Args:
        pair_stats: List of dicts with computed pair statistics
        lookback_days: Lookback period in days
        config: DiscoveryConfig for default thresholds
        **filters: Optional overrides

    Returns:
        Ranked list of DiscoveredPair dicts (best first), capped at max_pairs
    """
    min_correlation = filters.get("min_correlation", config.min_correlation)
    max_adf_pvalue = filters.get("max_adf_pvalue", config.max_adf_pvalue)
    min_hl = filters.get("min_half_life_hours", config.min_half_life_hours)
    max_hl = filters.get("max_half_life_hours", config.max_half_life_hours)
    max_pairs = filters.get("max_pairs", config.max_pairs)
    default_expiry_hours = filters.get(
        "default_expiry_hours", config.default_expiry_hours
    )

    discovered_at = datetime.now(timezone.utc)
    expires_at = discovered_at + timedelta(hours=default_expiry_hours)

    results: List[Dict[str, Any]] = []
    for stats in pair_stats:
        hl = stats["half_life_hours"]
        if hl == float("inf"):
            continue

        if stats["correlation"] < min_correlation:
            continue
        if stats["adf_pvalue"] > max_adf_pvalue:
            continue
        if not (min_hl <= hl <= max_hl):
            continue

        pair = stats["pair"]
        dp = {
            "pair": pair,
            "correlation": stats["correlation"],
            "adf_pvalue": stats["adf_pvalue"],
            "half_life_hours": hl,
            "current_zscore": stats["current_zscore"],
            "hedge_ratio": stats["hedge_ratio"],
            "avg_spread": stats["avg_spread"],
            "discovered_at": discovered_at,
            "expires_at": expires_at,
            "lookback_days": lookback_days,
            "auto_selected": False,
        }
        results.append(dp)

    # Sort by composite score:
    # higher correlation, lower p-value, shorter half-life = better
    def _score(dp: Dict[str, Any]) -> float:
        hl = dp["half_life_hours"]
        if hl <= 0:
            return 0.0
        return float(dp["correlation"] * (1 - dp["adf_pvalue"]) / hl)

    results.sort(key=_score, reverse=True)

    if max_pairs > 0:
        selected = results[:max_pairs]
        for dp in selected:
            dp["auto_selected"] = True
        return selected

    return results


def analyze_pairs_sync(
    prices_dict: Dict[str, List[float]],
    available_symbols: List[str],
    lookback_days: int,
    config: DiscoveryConfig,
    **filters: Any,
) -> List[Dict[str, Any]]:
    """Top-level entry point for ProcessPoolExecutor.

    Reconstructs numpy arrays from plain Python structures, runs all pair
    analysis, and returns a list of DiscoveredPair dicts (picklable).
    """
    prices = {sym: np.array(prices_dict[sym]) for sym in available_symbols}

    pair_stats = []
    for sym_i, sym_j in combinations(available_symbols, 2):
        stats = _compute_pair_stats(prices[sym_i], prices[sym_j], config.timeframe)
        if stats is not None:
            stats["pair"] = (sym_i, sym_j)
            pair_stats.append(stats)

    return _filter_and_rank_sync(pair_stats, lookback_days, config, **filters)


# ============================================================================
# PairDiscoveryEngine — async orchestrator
# ============================================================================


class PairDiscoveryEngine:
    """Discovers cointegrated trading pairs from historical price data."""

    def __init__(self, client: BinanceClient, config: DiscoveryConfig):
        self.client = client
        self.config = config

    async def discover(
        self,
        universe: List[str],
        lookback_days: int,
        **filters: Any,
    ) -> List[DiscoveredPair]:
        """Discover cointegrated pairs from a universe of symbols.

        Args:
            universe: List of trading pair symbols (e.g., ["BTCUSDT", "ETHUSDT"])
            lookback_days: Number of days of historical data to analyze
            **filters: Optional override filters (min_correlation, max_adf_pvalue, etc.)

        Returns:
            List of DiscoveredPair, ranked by composite score (best first)
        """
        if len(universe) < 2:
            raise ValueError(
                f"Universe must contain at least 2 symbols, got {len(universe)}"
            )

        logger.info(
            f"Starting pair discovery: {len(universe)} symbols, "
            f"lookback={lookback_days}d, timeframe={self.config.timeframe}"
        )

        prices_df = await self._fetch_historical_data(universe, lookback_days)

        if prices_df.empty:
            logger.warning("No price data fetched, returning empty results")
            return []

        available_symbols = [s for s in universe if s in prices_df.columns]
        dropped = len(universe) - len(available_symbols)
        if dropped:
            logger.warning(f"Dropped {dropped} symbols with no price data")

        pair_count = len(available_symbols) * (len(available_symbols) - 1) // 2
        logger.info(f"Analyzing {pair_count} pairs...")

        pair_stats: List[Dict[str, Any]] = []
        for sym_i, sym_j in combinations(available_symbols, 2):
            prices_i = prices_df[sym_i].values
            prices_j = prices_df[sym_j].values

            stats = _compute_pair_stats(prices_i, prices_j, self.config.timeframe)
            if stats is not None:
                stats["pair"] = (sym_i, sym_j)
                pair_stats.append(stats)

        logger.info(f"Computed stats for {len(pair_stats)} valid pairs")

        raw_results = _filter_and_rank_sync(
            pair_stats, lookback_days, self.config, **filters
        )
        logger.info(f"Discovered {len(raw_results)} pairs after filtering/ranking")

        return [DiscoveredPair(**dp) for dp in raw_results]

    def _filter_and_rank(
        self,
        pair_stats: List[Dict[str, Any]],
        lookback_days: int,
        **filters: Any,
    ) -> List[DiscoveredPair]:
        """Apply thresholds and rank pairs by composite score.

        Delegates to the module-level _filter_and_rank_sync for pure computation.
        """
        raw_results = _filter_and_rank_sync(
            pair_stats, lookback_days, self.config, **filters
        )
        return [DiscoveredPair(**dp) for dp in raw_results]

    async def _fetch_historical_data(
        self,
        symbols: List[str],
        lookback_days: int,
    ) -> pd.DataFrame:
        """Fetch OHLCV close prices for all symbols in parallel.

        Args:
            symbols: List of trading pair symbols
            lookback_days: Days of historical data to fetch

        Returns:
            DataFrame with DatetimeIndex and one column per symbol (close prices)
        """
        end_dt = datetime.now(timezone.utc)
        start_dt = end_dt - timedelta(days=lookback_days)
        start_ms = int(start_dt.timestamp() * 1000)
        end_ms = int(end_dt.timestamp() * 1000)

        timeframe = self.config.timeframe
        batch_size = self.config.batch_size
        timeframe_minutes = self._timeframe_to_minutes(timeframe)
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

    def _timeframe_to_minutes(self, timeframe: str) -> int:
        """Convert timeframe string to minutes."""
        return _timeframe_to_minutes(timeframe)
