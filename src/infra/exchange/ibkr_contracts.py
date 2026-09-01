"""IBKR futures contract mapping (ADR-019 Phase 2).

Discovery uses continuous contracts; execution uses tradable front-month
futures resolved via ``qualifyContractsAsync``.
"""

from __future__ import annotations

from typing import Literal, Tuple

from ib_async import ContFuture, Contract, Future

ContractPurpose = Literal["discovery", "execution"]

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


def normalize_symbol(symbol: str) -> str:
    """Strip whitespace and upper-case a logical futures root symbol."""
    return symbol.strip().upper()


def lookup_exchange_currency(symbol: str) -> Tuple[str, str]:
    """Return ``(exchange, currency)`` for a futures root symbol."""
    root = normalize_symbol(symbol)
    if root not in _DEFAULT_FUTURES_MAP:
        raise ValueError(
            f"Unknown IBKR futures symbol {root!r}; "
            f"add to ibkr_contracts or config"
        )
    return _DEFAULT_FUTURES_MAP[root]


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
    "lookup_exchange_currency",
    "normalize_symbol",
]

FUTURES_ROOTS: tuple[str, ...] = tuple(_DEFAULT_FUTURES_MAP.keys())
