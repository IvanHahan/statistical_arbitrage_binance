"""IBKR futures contract mapping (ADR-019 Phase 2).

Runtime scan hits populate exchange/currency per root (ADR-024).
``IBKRClient`` resolves front-month ``Future`` contracts for both
historical data and execution (ContFuture rejects ``endDateTime``).
"""

from __future__ import annotations

from typing import Literal, Tuple

from ib_async import ContFuture, Contract, Future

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
    "SI": ("COMEX", "USD"),
    "HG": ("COMEX", "USD"),
}


_SCAN_ROOT_MAP: dict[str, Tuple[str, str]] = {}


def normalize_symbol(symbol: str) -> str:
    """Strip whitespace and upper-case a logical futures root symbol."""
    return symbol.strip().upper()


def register_root_from_scan(root: str, exchange: str, currency: str) -> None:
    """Register exchange/currency from IBKR scanner hit (ADR-024)."""
    sym = normalize_symbol(root)
    if not sym or not exchange:
        return
    _SCAN_ROOT_MAP[sym] = (exchange.strip(), (currency or "USD").strip())


def clear_scan_root_map_for_tests() -> None:
    """Clear runtime scan map (unit tests only)."""
    _SCAN_ROOT_MAP.clear()


def lookup_exchange_currency(symbol: str) -> Tuple[str, str]:
    """Return ``(exchange, currency)`` for a futures root symbol."""
    root = normalize_symbol(symbol)
    if root in _SCAN_ROOT_MAP:
        return _SCAN_ROOT_MAP[root]
    if root in _DEFAULT_FUTURES_MAP:
        return _DEFAULT_FUTURES_MAP[root]
    raise ValueError(
        f"Unknown IBKR futures symbol {root!r}; "
        f"scanner must register root before use"
    )


def build_contract(
    symbol: str,
    purpose: ContractPurpose = "discovery",
) -> Contract:
    """Build an IBKR ``Contract`` for discovery or execution."""
    root = normalize_symbol(symbol)
    exchange, currency = lookup_exchange_currency(root)
    if purpose == "discovery":
        return ContFuture(symbol=root, exchange=exchange, currency=currency)
    return Future(symbol=root, exchange=exchange, currency=currency)


__all__ = [
    "ContractPurpose",
    "FUTURES_ROOTS",
    "build_contract",
    "clear_scan_root_map_for_tests",
    "lookup_exchange_currency",
    "normalize_symbol",
    "register_root_from_scan",
]

FUTURES_ROOTS: tuple[str, ...] = tuple(_DEFAULT_FUTURES_MAP.keys())
