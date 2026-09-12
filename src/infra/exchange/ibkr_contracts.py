"""IBKR futures contract mapping (ADR-019 Phase 2).

Runtime scan hits populate exchange/currency per root (ADR-024).
``IBKRClient`` resolves front-month ``Future`` contracts for both
historical data and execution (ContFuture rejects ``endDateTime``).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal, Tuple

import yaml
from ib_async import ContFuture, Contract, Future, Stock

ContractPurpose = Literal["discovery", "execution"]

# Bootstrap map for unit tests and pre-scan contract build only (ADR-024).
_DEFAULT_FUTURES_MAP: dict[str, Tuple[str, str]] = {
    "ES": ("CME", "USD"),
    "NQ": ("CME", "USD"),
    "RTY": ("CME", "USD"),
    "YM": ("CBOT", "USD"),
    "CL": ("NYMEX", "USD"),
    "GC": ("COMEX", "USD"),
    "NG": ("NYMEX", "USD"),
    "ZB": ("CBOT", "USD"),
    "ZN": ("CBOT", "USD"),
    "ZF": ("CBOT", "USD"),
    "ZT": ("CBOT", "USD"),
    "TN": ("CBOT", "USD"),
    "UB": ("CBOT", "USD"),
    "SI": ("COMEX", "USD"),
    "HG": ("COMEX", "USD"),
}


_SCAN_ROOT_MAP: dict[str, Tuple[str, str]] = {}
_STK_SYMBOL_MAP: dict[str, Tuple[str, str]] = {}


def normalize_symbol(symbol: str) -> str:
    """Strip whitespace and upper-case a logical futures root symbol."""
    return symbol.strip().upper()


def normalize_ibkr_stock_symbol(symbol: str) -> str:
    """Map Finviz-style share-class tickers to IBKR SMART STK form.

    Finviz uses ``BRK-B``; IBKR typically wants ``BRK B`` (space).
    Dots are normalized the same way (``BRK.B`` → ``BRK B``).
    """
    sym = symbol.strip().upper().replace("_", "-")
    if "-" in sym:
        base, _, cls = sym.partition("-")
        if base and cls:
            return f"{base} {cls}"
    if "." in sym and not sym.endswith("."):
        # Prefer space form for class shares; leave plain tickers alone.
        base, _, cls = sym.partition(".")
        if base and cls and len(cls) <= 3 and cls.isalpha():
            return f"{base} {cls}"
    return sym


def ibkr_stock_symbol_variants(symbol: str) -> list[str]:
    """Ordered unique IBKR STK symbol spellings to try for qualify."""
    raw = symbol.strip().upper()
    primary = normalize_ibkr_stock_symbol(raw)
    variants: list[str] = []
    for cand in (
        primary,
        raw.replace("-", " ").replace(".", " "),
        raw.replace("-", "."),
        raw,
    ):
        c = " ".join(cand.split())  # collapse whitespace
        if c and c not in variants:
            variants.append(c)
    return variants


def register_root_from_scan(root: str, exchange: str, currency: str) -> None:
    """Register exchange/currency from IBKR futures scanner hit (ADR-024)."""
    sym = normalize_symbol(root)
    if not sym or not exchange:
        return
    _SCAN_ROOT_MAP[sym] = (exchange.strip(), (currency or "USD").strip())


def register_stock_from_scan(symbol: str, exchange: str, currency: str) -> None:
    """Register a US stock from IBKR STK scanner (ADR-026)."""
    sym = normalize_symbol(symbol)
    if not sym:
        return
    ex = (exchange or "SMART").strip() or "SMART"
    _STK_SYMBOL_MAP[sym] = (ex, (currency or "USD").strip())


def is_registered_stock(symbol: str) -> bool:
    """True when *symbol* was registered as STK (ADR-026)."""
    return normalize_symbol(symbol) in _STK_SYMBOL_MAP


def clear_scan_root_map_for_tests() -> None:
    """Clear runtime scan map (unit tests only)."""
    _SCAN_ROOT_MAP.clear()
    _STK_SYMBOL_MAP.clear()
    _catalog_futures_map.cache_clear()


_CATALOG_PATH = (
    Path(__file__).resolve().parents[3] / "config" / "ibkr_futures_catalog.yaml"
)


@lru_cache(maxsize=1)
def _catalog_futures_map() -> dict[str, Tuple[str, str]]:
    """YAML catalog roots for lookup when the in-memory scan map is cold."""
    if not _CATALOG_PATH.is_file():
        return {}
    data = yaml.safe_load(_CATALOG_PATH.read_text()) or {}
    out: dict[str, Tuple[str, str]] = {}
    for item in data.get("roots") or []:
        if isinstance(item, str):
            sym = normalize_symbol(item)
            exchange, currency = "CME", "USD"
        elif isinstance(item, dict):
            sym = normalize_symbol(str(item.get("symbol", "")))
            exchange = str(item.get("exchange", "CME"))
            currency = str(item.get("currency", "USD"))
        else:
            continue
        if sym:
            out[sym] = (exchange, currency)
    return out


def bootstrap_ibkr_root_map() -> int:
    """Register catalog roots so contract lookup works before the scanner runs."""
    count = 0
    for root, (exchange, currency) in _catalog_futures_map().items():
        if root not in _SCAN_ROOT_MAP:
            register_root_from_scan(root, exchange, currency)
            count += 1
    for root, pair in _DEFAULT_FUTURES_MAP.items():
        if root not in _SCAN_ROOT_MAP:
            register_root_from_scan(root, pair[0], pair[1])
            count += 1
    return count


def lookup_exchange_currency(symbol: str) -> Tuple[str, str]:
    """Return ``(exchange, currency)`` for a futures root symbol."""
    root = normalize_symbol(symbol)
    if root in _SCAN_ROOT_MAP:
        return _SCAN_ROOT_MAP[root]
    if root in _DEFAULT_FUTURES_MAP:
        return _DEFAULT_FUTURES_MAP[root]
    catalog = _catalog_futures_map()
    if root in catalog:
        return catalog[root]
    raise ValueError(
        f"Unknown IBKR futures symbol {root!r}; "
        f"scanner must register root before use"
    )


def lookup_stock_exchange_currency(symbol: str) -> Tuple[str, str]:
    """Return ``(exchange, currency)`` for a registered STK symbol."""
    sym = normalize_symbol(symbol)
    if sym in _STK_SYMBOL_MAP:
        return _STK_SYMBOL_MAP[sym]
    # Default SMART routing for US equities when not yet scanned.
    return ("SMART", "USD")


def build_stock_contract(symbol: str) -> Contract:
    """Build an IBKR ``Stock`` contract (ADR-026 / ADR-027)."""
    sym = normalize_ibkr_stock_symbol(symbol)
    exchange, currency = lookup_stock_exchange_currency(sym)
    primary = exchange if exchange.upper() not in ("SMART", "") else ""
    if primary:
        return Stock(
            symbol=sym,
            exchange="SMART",
            primaryExchange=primary,
            currency=currency,
        )
    return Stock(symbol=sym, exchange="SMART", currency=currency)


def build_contract(
    symbol: str,
    purpose: ContractPurpose = "discovery",
) -> Contract:
    """Build an IBKR futures ``Contract`` for discovery or execution."""
    root = normalize_symbol(symbol)
    exchange, currency = lookup_exchange_currency(root)
    if purpose == "discovery":
        return ContFuture(symbol=root, exchange=exchange, currency=currency)
    return Future(symbol=root, exchange=exchange, currency=currency)


__all__ = [
    "ContractPurpose",
    "FUTURES_ROOTS",
    "bootstrap_ibkr_root_map",
    "build_contract",
    "build_stock_contract",
    "clear_scan_root_map_for_tests",
    "ibkr_stock_symbol_variants",
    "is_registered_stock",
    "lookup_exchange_currency",
    "lookup_stock_exchange_currency",
    "normalize_ibkr_stock_symbol",
    "normalize_symbol",
    "register_root_from_scan",
    "register_stock_from_scan",
]

FUTURES_ROOTS: tuple[str, ...] = tuple(_DEFAULT_FUTURES_MAP.keys())
