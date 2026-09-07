"""Finviz overview screener for equity_ibkr (ADR-027)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Sequence

from src.utils.logging import logger

# Finviz P/E "Under N" presets (nearest ≤ configured max).
_PE_UNDER_BUCKETS: tuple[int, ...] = (5, 10, 15, 20, 25, 30, 35, 40, 45, 50)
# Finviz P/B "Under N" presets.
_PB_UNDER_BUCKETS: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10)


@dataclass(frozen=True)
class FinvizRow:
    """One Finviz screener row with parsed metrics."""

    symbol: str
    pe: Optional[float] = None
    pb: Optional[float] = None
    volume: Optional[float] = None
    market_cap: Optional[float] = None
    # IBKR execution ticker when different from Finviz (e.g. BRK-B → BRK B).
    execution_symbol: Optional[str] = None


def _nearest_under_label(value: float, buckets: Sequence[int], prefix: str) -> str:
    """Map a numeric cap to the tightest Finviz ``Under N`` preset ≤ cap."""
    eligible = [b for b in buckets if b <= float(value)]
    n = max(eligible) if eligible else buckets[0]
    return f"{prefix} {n}"


def _market_cap_filter_label(min_usd: float) -> Optional[str]:
    """Map min market cap to a Finviz ``+Over`` style preset."""
    if min_usd >= 10_000_000_000:
        return "+Large (over $10bln)"
    if min_usd >= 2_000_000_000:
        return "+Mid (over $2bln)"
    if min_usd >= 300_000_000:
        return "+Small (over $300mln)"
    if min_usd >= 50_000_000:
        return "+Micro (over $50mln)"
    return None


def build_finviz_filters(
    *,
    max_trailing_pe: Optional[float] = None,
    max_price_to_book: Optional[float] = None,
    min_market_cap_usd: Optional[float] = None,
    min_avg_volume_label: str = "Over 100K",
    country: str = "USA",
) -> dict[str, str]:
    """Build finvizfinance ``filters_dict`` from agent config gates."""
    filters: dict[str, str] = {
        "Country": country,
        "Average Volume": min_avg_volume_label,
    }
    if max_trailing_pe is not None and max_trailing_pe > 0:
        filters["P/E"] = _nearest_under_label(
            max_trailing_pe, _PE_UNDER_BUCKETS, "Under"
        )
    if max_price_to_book is not None and max_price_to_book > 0:
        filters["P/B"] = _nearest_under_label(
            max_price_to_book, _PB_UNDER_BUCKETS, "Under"
        )
    if min_market_cap_usd is not None and min_market_cap_usd > 0:
        mcap = _market_cap_filter_label(min_market_cap_usd)
        if mcap is not None:
            filters["Market Cap."] = mcap
    return filters


def _to_float(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    try:
        import math

        if isinstance(raw, (int, float)):
            val = float(raw)
            return val if math.isfinite(val) else None
        text = str(raw).strip().replace(",", "")
        if not text or text in {"-", "N/A", "na", "None"}:
            return None
        mult = 1.0
        if text[-1] in "KMBTkmbt":
            suffix = text[-1].upper()
            mult = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[suffix]
            text = text[:-1]
        val = float(text) * mult
        return val if math.isfinite(val) else None
    except (TypeError, ValueError, KeyError):
        return None


def parse_finviz_dataframe(df: Any, *, max_rows: int) -> list[FinvizRow]:
    """Parse a Finviz overview/valuation DataFrame into :class:`FinvizRow`."""
    if df is None:
        return []
    try:
        if getattr(df, "empty", False):
            return []
    except Exception:
        return []

    out: list[FinvizRow] = []
    try:
        records = df.to_dict(orient="records")
    except Exception:
        return []

    for rec in records:
        if len(out) >= max(1, max_rows):
            break
        ticker = rec.get("Ticker") or rec.get("ticker") or ""
        symbol = str(ticker).strip().upper()
        if not symbol:
            continue
        pe = _to_float(rec.get("P/E") if "P/E" in rec else rec.get("PE"))
        pb = _to_float(rec.get("P/B") if "P/B" in rec else rec.get("PB"))
        volume = _to_float(rec.get("Volume") if "Volume" in rec else rec.get("Vol"))
        mcap = _to_float(
            rec.get("Market Cap")
            if "Market Cap" in rec
            else rec.get("Market Cap.")
        )
        out.append(
            FinvizRow(
                symbol=symbol,
                pe=pe,
                pb=pb,
                volume=volume,
                market_cap=mcap,
            )
        )
    return out


def fetch_finviz_screener_rows(
    *,
    max_trailing_pe: Optional[float] = None,
    max_price_to_book: Optional[float] = None,
    min_market_cap_usd: Optional[float] = None,
    min_avg_volume_label: str = "Over 100K",
    max_rows: int = 200,
) -> list[FinvizRow]:
    """Sync Finviz overview screen (call via ``asyncio.to_thread``)."""
    try:
        from finvizfinance.screener.overview import Overview
    except ImportError as exc:
        logger.error("finvizfinance not installed: {}", exc)
        return []

    filters = build_finviz_filters(
        max_trailing_pe=max_trailing_pe,
        max_price_to_book=max_price_to_book,
        min_market_cap_usd=min_market_cap_usd,
        min_avg_volume_label=min_avg_volume_label,
    )
    logger.info("Finviz screener filters: {}", filters)
    try:
        overview = Overview()
        overview.set_filter(filters_dict=filters)
        df = overview.screener_view(
            order="Volume",
            limit=max(1, max_rows),
            verbose=0,
            ascend=False,
            sleep_sec=0,
        )
    except Exception as exc:
        logger.warning("Finviz screener failed: {}", exc)
        return []

    rows = parse_finviz_dataframe(df, max_rows=max_rows)
    logger.info("Finviz screener returned {} row(s)", len(rows))
    return rows


__all__ = [
    "FinvizRow",
    "build_finviz_filters",
    "fetch_finviz_screener_rows",
    "parse_finviz_dataframe",
]
