"""Historical close/volume matrix fetch + as-of slicing (ADR-028)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, List, Optional, Sequence

import aiohttp
import pandas as pd  # type: ignore[import-untyped]

from src.utils.logging import logger

_FAPI_BASE = "https://fapi.binance.com"


def ensure_utc(ts: datetime) -> datetime:
    """Normalize to timezone-aware UTC."""
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def slice_closes_before(
    closes: pd.DataFrame,
    as_of: datetime,
    *,
    lookback_days: Optional[int] = None,
) -> pd.DataFrame:
    """Return closes with index ``< as_of`` (no peek), optional lookback floor.

    Discovery must never see bars at or after ``as_of``.
    """
    as_of = ensure_utc(as_of)
    if closes.empty:
        return closes.copy()
    idx = closes.index
    if idx.tz is None:
        closes = closes.copy()
        closes.index = idx.tz_localize(timezone.utc)
    mask = closes.index < as_of
    out = closes.loc[mask]
    if lookback_days is not None and lookback_days > 0:
        start = as_of - timedelta(days=lookback_days)
        out = out.loc[out.index >= start]
    return out


def slice_forward_window(
    closes: pd.DataFrame,
    as_of: datetime,
    horizon_end: datetime,
) -> pd.DataFrame:
    """Bars in ``[as_of, horizon_end)`` for forward simulation."""
    as_of = ensure_utc(as_of)
    horizon_end = ensure_utc(horizon_end)
    if closes.empty:
        return closes.copy()
    idx = closes.index
    if idx.tz is None:
        closes = closes.copy()
        closes.index = idx.tz_localize(timezone.utc)
    return closes.loc[(closes.index >= as_of) & (closes.index < horizon_end)]


def top_symbols_by_lookback_volume(
    volumes: pd.DataFrame,
    as_of: datetime,
    *,
    lookback_days: int,
    top_k: int,
) -> List[str]:
    """Rank symbols by mean volume on ``[as_of-lookback, as_of)``."""
    window = slice_closes_before(volumes, as_of, lookback_days=lookback_days)
    if window.empty:
        return []
    means = window.mean(axis=0).dropna().sort_values(ascending=False)
    return [str(s) for s in means.head(top_k).index.tolist()]


async def fetch_top_symbols_24h(
    top_k: int,
    *,
    quote_asset: str = "USDT",
    session: Optional[aiohttp.ClientSession] = None,
) -> List[str]:
    """Current top-k USDT-M futures by 24h quote volume (universe seed)."""
    own_session = session is None
    if own_session:
        session = aiohttp.ClientSession()
    assert session is not None
    try:
        async with session.get(f"{_FAPI_BASE}/fapi/v1/ticker/24hr") as resp:
            resp.raise_for_status()
            tickers = await resp.json()
        filtered = [
            t
            for t in tickers
            if str(t.get("symbol", "")).endswith(quote_asset)
            and float(t.get("quoteVolume") or 0) > 0
            and float(t.get("lastPrice") or 0) > 0
        ]
        filtered.sort(key=lambda t: float(t["quoteVolume"]), reverse=True)
        return [str(t["symbol"]) for t in filtered[:top_k]]
    finally:
        if own_session:
            await session.close()


async def _fetch_symbol_klines(
    session: aiohttp.ClientSession,
    symbol: str,
    *,
    interval: str,
    start_ms: int,
    end_ms: int,
    limit: int = 1000,
) -> pd.DataFrame:
    """Paginate public futures klines into a close/volume frame."""
    rows: List[list] = []
    current = start_ms
    # 1h → 3_600_000 ms
    interval_ms = _interval_to_ms(interval)
    while current < end_ms:
        params: dict[str, str | int] = {
            "symbol": symbol,
            "interval": interval,
            "startTime": current,
            "endTime": end_ms,
            "limit": limit,
        }
        async with session.get(f"{_FAPI_BASE}/fapi/v1/klines", params=params) as resp:
            if resp.status == 400:
                # Invalid / delisted symbol
                text = await resp.text()
                logger.warning("klines 400 for {}: {}", symbol, text[:200])
                break
            resp.raise_for_status()
            batch = await resp.json()
        if not batch:
            break
        rows.extend(batch)
        last_open = int(batch[-1][0])
        nxt = last_open + interval_ms
        if nxt <= current:
            break
        current = nxt
        if len(batch) < limit:
            break

    if not rows:
        return pd.DataFrame(columns=["close", "volume"])

    idx = pd.to_datetime([int(r[0]) for r in rows], unit="ms", utc=True)
    df = pd.DataFrame(
        {
            "close": [float(r[4]) for r in rows],
            "volume": [float(r[5]) for r in rows],
        },
        index=idx,
    )
    return df[~df.index.duplicated(keep="first")].sort_index()


def _interval_to_ms(interval: str) -> int:
    mapping = {
        "1m": 60_000,
        "5m": 300_000,
        "15m": 900_000,
        "1h": 3_600_000,
        "4h": 14_400_000,
        "1d": 86_400_000,
    }
    if interval not in mapping:
        raise ValueError(f"Unsupported interval: {interval}")
    return mapping[interval]


async def fetch_close_volume_matrix(
    symbols: Sequence[str],
    *,
    start: datetime,
    end: datetime,
    interval: str = "1h",
    semaphore_limit: int = 5,
    cache_path: Optional[Path] = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Fetch aligned close and volume DataFrames for ``symbols``.

    Optional ``cache_path`` parquet stores MultiIndex columns
    ``(field, symbol)`` for reuse across runs.
    """
    start = ensure_utc(start)
    end = ensure_utc(end)
    if cache_path is not None:
        candidates = [cache_path]
        if cache_path.suffix != ".pkl":
            candidates.append(cache_path.with_suffix(".pkl"))
        for candidate in candidates:
            if not candidate.exists():
                continue
            try:
                if candidate.suffix == ".pkl":
                    cached = pd.read_pickle(candidate)
                else:
                    cached = pd.read_parquet(candidate)
            except ImportError:
                logger.warning(
                    "Parquet engine missing; trying pickle sibling of {}",
                    candidate,
                )
                continue
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed reading cache {}: {}", candidate, exc)
                continue
            level0 = cached.columns.get_level_values(0)
            if "close" in level0:
                close_df = cached.xs("close", axis=1, level=0)
                vol_df = cached.xs("volume", axis=1, level=0)
            else:
                close_df = cached
                vol_df = pd.DataFrame(index=close_df.index)
            end_need = end - timedelta(hours=1)
            if (
                not close_df.empty
                and ensure_utc(close_df.index.min().to_pydatetime()) <= start
                and ensure_utc(close_df.index.max().to_pydatetime()) >= end_need
            ):
                cols = [s for s in symbols if s in close_df.columns]
                logger.info("Loaded cached OHLCV matrix from {}", candidate)
                return close_df[cols].copy(), vol_df.reindex(columns=cols).copy()

    start_ms = int(start.timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000)
    sem = asyncio.Semaphore(semaphore_limit)

    async with aiohttp.ClientSession() as session:

        async def _one(sym: str) -> tuple[str, pd.DataFrame]:
            async with sem:
                try:
                    df = await _fetch_symbol_klines(
                        session,
                        sym,
                        interval=interval,
                        start_ms=start_ms,
                        end_ms=end_ms,
                    )
                except Exception as exc:  # noqa: BLE001 — isolate per symbol
                    logger.warning("Failed fetching {}: {}", sym, exc)
                    return sym, pd.DataFrame(columns=["close", "volume"])
                return sym, df

        results = await asyncio.gather(*[_one(s) for s in symbols])

    close_series = []
    vol_series = []
    for sym, df in results:
        if df.empty:
            continue
        close_series.append(df["close"].rename(sym))
        vol_series.append(df["volume"].rename(sym))

    if not close_series:
        empty = pd.DataFrame()
        return empty, empty

    close_df = pd.concat(close_series, axis=1).sort_index()
    vol_df = pd.concat(vol_series, axis=1).sort_index()
    # Drop rows with any NaN so discovery/sim stay aligned
    valid = close_df.dropna(how="all")
    close_df = valid
    vol_df = vol_df.reindex(close_df.index)

    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        multi = pd.concat({"close": close_df, "volume": vol_df}, axis=1)
        try:
            multi.to_parquet(cache_path)
            logger.info("Wrote OHLCV cache to {}", cache_path)
        except ImportError:
            pkl_path = cache_path.with_suffix(".pkl")
            multi.to_pickle(pkl_path)
            logger.info(
                "Wrote OHLCV pickle cache to {} (install pyarrow for parquet)",
                pkl_path,
            )

    return close_df, vol_df


def align_symbols(
    closes: pd.DataFrame,
    symbols: Iterable[str],
    *,
    min_bars: int = 24,
) -> List[str]:
    """Symbols with enough non-null closes for discovery."""
    out: List[str] = []
    for sym in symbols:
        if sym not in closes.columns:
            continue
        if int(closes[sym].notna().sum()) >= min_bars:
            out.append(sym)
    return out
