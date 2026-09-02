"""Front-month futures selection for IBKR historical data and execution."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Sequence

from ib_async import Future


def pick_front_month_contract(contracts: Sequence[Any]) -> Future:
    """Return the nearest active ``FUT`` contract from IB contract details."""
    if not contracts:
        raise ValueError("No contracts to pick from")

    today = datetime.now(timezone.utc).strftime("%Y%m%d")

    def _expiry_key(contract: Any) -> str:
        ltd = getattr(contract, "lastTradeDateOrContractMonth", "") or ""
        return ltd.replace("-", "")[:8]

    futures = [
        c
        for c in contracts
        if (getattr(c, "secType", "") or "").upper() in {"FUT", ""}
    ]
    pool: list[Any] = futures or list(contracts)
    active = [c for c in pool if _expiry_key(c) >= today]
    ranked = sorted(active or pool, key=_expiry_key)
    return ranked[0]


__all__ = ["pick_front_month_contract"]
