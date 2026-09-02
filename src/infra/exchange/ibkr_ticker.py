"""Shared IBKR ticker → price helpers (streaming + snapshot)."""

from __future__ import annotations

import math
from datetime import date, datetime, timezone
from typing import Any, Optional


def _positive_float(value: Any) -> float:
    try:
        parsed = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(parsed) or math.isinf(parsed):
        return 0.0
    return parsed if parsed > 0 else 0.0


def ib_ticker_timestamp_ms(ticker: Any) -> int:
    """Best-effort epoch ms from an ``ib_async`` Ticker."""
    ts = getattr(ticker, "time", None)
    if ts is None:
        return 0
    if isinstance(ts, datetime):
        dt = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    if isinstance(ts, date):
        dt = datetime.combine(ts, datetime.min.time(), tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    ts_fn = getattr(ts, "timestamp", None)
    if callable(ts_fn):
        return int(ts_fn() * 1000)
    return 0


def ib_ticker_price(ticker: Any) -> float:
    """Mid/last price from IB ticker; delayed feeds often omit bid/ask."""
    bid = _positive_float(getattr(ticker, "bid", 0))
    ask = _positive_float(getattr(ticker, "ask", 0))
    if bid and ask:
        return (bid + ask) / 2
    if bid:
        return bid
    if ask:
        return ask

    last = _positive_float(getattr(ticker, "last", 0))
    if last:
        return last

    close = _positive_float(getattr(ticker, "close", 0))
    if close:
        return close

    mp_fn = getattr(ticker, "marketPrice", None)
    if callable(mp_fn):
        try:
            mp = _positive_float(mp_fn())
            if mp:
                return mp
        except Exception:
            pass
    return 0.0


def ib_ticker_quote(ticker: Any) -> Optional[tuple[float, float, float, float, float]]:
    """Return (price, bid, ask, bid_size, ask_size) or ``None`` if no price."""
    bid = _positive_float(getattr(ticker, "bid", 0))
    ask = _positive_float(getattr(ticker, "ask", 0))
    bid_sz = _positive_float(getattr(ticker, "bidSize", 0))
    ask_sz = _positive_float(getattr(ticker, "askSize", 0))
    price = ib_ticker_price(ticker)
    if price <= 0:
        return None
    if bid <= 0 and ask <= 0:
        bid = ask = price
    return price, bid, ask, bid_sz, ask_sz


__all__ = ["ib_ticker_price", "ib_ticker_quote", "ib_ticker_timestamp_ms"]
