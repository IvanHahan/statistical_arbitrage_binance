"""Yahoo ↔ Binance symbol mapping for the agent pipeline (ADR-020)."""

from __future__ import annotations

import re

# Bases that brokers often quote against USD without a separator.
_CRYPTO_BASES = frozenset(
    {
        "BTC",
        "ETH",
        "SOL",
        "XRP",
        "ADA",
        "DOGE",
        "LTC",
        "BCH",
        "DOT",
        "AVAX",
        "LINK",
        "BNB",
        "ATOM",
        "NEAR",
        "APT",
        "ARB",
        "OP",
        "SUI",
        "PEPE",
        "WIF",
        "TON",
        "TRX",
        "MATIC",
        "POL",
    }
)

_CRYPTO_QUOTES = ("USDT", "USDC", "BUSD", "USD")

_YAHOO_CRYPTO = re.compile(
    r"^([A-Za-z0-9]+)-(USDT|USDC|BUSD|USD)$",
    re.IGNORECASE,
)


def binance_to_yahoo(binance_symbol: str) -> str:
    """Map ``SOLUSDT`` / ``BTCUSDC`` → Yahoo ``SOL-USD`` / ``BTC-USD``."""
    raw = binance_symbol.strip().upper()
    for quote in _CRYPTO_QUOTES:
        if raw.endswith(quote) and len(raw) > len(quote):
            base = raw[: -len(quote)]
            if base:
                return f"{base}-USD"
    return raw


def yahoo_to_binance_crypto(
    yahoo_ticker: str,
    *,
    quote: str = "USDT",
) -> str | None:
    """Map Yahoo crypto ``SOL-USD`` → Binance ``SOLUSDT``.

    Returns ``None`` when the ticker is not a recognised crypto pair.
    """
    raw = yahoo_ticker.strip().upper()
    match = _YAHOO_CRYPTO.match(raw)
    if match:
        base = match.group(1)
        return f"{base}{quote.upper()}"
    # Bare base e.g. SOL
    if raw in _CRYPTO_BASES:
        return f"{raw}{quote.upper()}"
    return None


def resolve_binance_symbol(
    yahoo_ticker: str,
    *,
    symbol_map: dict[str, str] | None = None,
    default_quote: str = "USDT",
) -> str | None:
    """Resolve a Yahoo-style ticker to a Binance futures symbol.

    Order: explicit ``symbol_map`` (case-insensitive keys), then crypto
    Yahoo→Binance heuristic. Equities without a map entry return ``None``.
    """
    key = yahoo_ticker.strip().upper()
    if symbol_map:
        for map_key, mapped in symbol_map.items():
            if map_key.strip().upper() == key:
                return mapped.strip().upper()
    return yahoo_to_binance_crypto(key, quote=default_quote)
