"""Pure-function engine for the position reconciler.

Compares the open positions recorded in PostgreSQL against the open
positions reported by Binance Futures and produces a
:class:`ReconciliationReport`. This module has **no I/O, no async, no
logging, no metrics, no scheduling** — it is a pure function over its
inputs. The job module (:mod:`src.position_reconciler.job`) is the only
thing that fetches data, updates metrics, and sends alerts.

Granularity is per-leg net quantity, not per-row. A multi-leg pair that
bought BTC and sold ETH shows up as a single
``(BTCUSDT, LONG) -> qty_buy - qty_sell`` and ``(ETHUSDT, SHORT) -> qty_sell``
on both sides. This collapses dust and lets the comparison tolerate a
position that has been partially closed one leg at a time.
"""

from typing import Iterable, List, Tuple

from src.domain import Position, PositionInfo
from src.position_reconciler.models import (
    Discrepancy,
    DiscrepancyType,
    ReconciliationReport,
)


_AGGREGATE_KEY = Tuple[str, str]


def _aggregate_db_positions(
    positions: Iterable[Position],
) -> dict:
    """Collapse DB ``Position.legs`` to ``(symbol, side) -> net qty``.

    ``leg.quantity`` is always non-negative; the side is in
    ``leg.side ∈ {"LONG", "SHORT"}``. Sum of ``quantity`` per key.
    Closed legs (``leg.status == "CLOSED"``) are excluded so that a
    partially-closed position collapses cleanly.
    """
    out: dict = {}
    for position in positions:
        for leg in position.legs:
            if leg.status == "CLOSED":
                continue
            key: _AGGREGATE_KEY = (leg.symbol, leg.side)
            out[key] = out.get(key, 0.0) + float(leg.quantity)
    return out


def _aggregate_exchange_positions(
    positions: Iterable[PositionInfo],
) -> dict:
    """Collapse Binance ``PositionInfo`` to ``(symbol, side) -> net qty``.

    Resolution of ``position_amt`` against ``position_side``:

    - ``position_side == "BOTH"`` → a single leg whose side is the sign
      of ``position_amt`` (positive = LONG, negative = SHORT). Quantity
      is ``abs(position_amt)``.
    - ``position_side == "LONG"`` → one LONG leg; ``position_amt`` is
      always ``>= 0`` for the active side.
    - ``position_side == "SHORT"`` → one SHORT leg; ``position_amt`` is
      always ``>= 0`` for the active side.

    Flat positions (``position_amt == 0``) are skipped. A
    ``position_side`` value outside the three spec values is treated as
    malformed and silently ignored (defensive; should never appear in
    well-formed Binance payloads).
    """
    out: dict = {}
    for pos in positions:
        amt = float(pos.position_amt)
        if amt == 0.0:
            continue
        if pos.position_side == "BOTH":
            side = "LONG" if amt > 0 else "SHORT"
            qty = abs(amt)
        elif pos.position_side == "LONG":
            side = "LONG"
            qty = amt
        elif pos.position_side == "SHORT":
            side = "SHORT"
            qty = amt
        else:
            raise ValueError(
                f"Unexpected position_side: {pos.position_side!r}"
            )
        key: _AGGREGATE_KEY = (pos.symbol, side)
        out[key] = out.get(key, 0.0) + qty
    return out


def _tolerance_threshold(
    db_qty: float,
    tolerance_pct: float,
    min_step_qty: float,
) -> float:
    """Allowed absolute difference between DB and exchange qty for a match.

    Returns ``max(db_qty * tolerance_pct, min_step_qty)``. Using the
    absolute floor lets dust quantities (DB and exchange both report
    something below ``min_step_qty``) compare equal.
    """
    return max(abs(db_qty) * tolerance_pct, min_step_qty)


def reconcile(
    db_positions: List[Position],
    exchange_positions: List[PositionInfo],
    *,
    tolerance_pct: float = 0.001,
    min_step_qty: float = 0.0,
) -> ReconciliationReport:
    """Compare DB positions against Binance positions.

    For every ``(symbol, side)`` key present on at least one side:

    - **Both sides present** with quantities within
      ``max(db * tolerance_pct, min_step_qty)`` of each other → match.
    - **Both sides present** but quantities differ by more than the
      threshold → :class:`DiscrepancyType.MISMATCH`.
    - **DB only** → :class:`DiscrepancyType.MISSING_ON_EXCHANGE`.
    - **Exchange only** → :class:`DiscrepancyType.ORPHAN_ON_EXCHANGE`.

    The function is pure: same inputs → same output, no side effects.

    Args:
        db_positions: Positions from
            ``BasePositionManager.get_all_active_positions()``. May be
            empty; ``None`` is treated as an empty list.
        exchange_positions: Positions from
            ``BinanceClient.account_info()["positions"]``. May be empty;
            ``None`` is treated as an empty list. Flat positions
            (``position_amt == 0``) are ignored.
        tolerance_pct: Relative tolerance on qty, applied to the DB qty
            side of the comparison. Default ``0.001`` (0.1 %).
        min_step_qty: Absolute floor for the tolerance. Useful to treat
            two zero-or-dust quantities as equal even when the
            percentage tolerance would otherwise require an exact match.
            Default ``0.0``.

    Returns:
        A :class:`ReconciliationReport` describing what was checked and
        any discrepancies found.
    """
    db = _aggregate_db_positions(db_positions or [])
    ex = _aggregate_exchange_positions(exchange_positions or [])

    keys = set(db) | set(ex)
    discrepancies: List[Discrepancy] = []
    for key in keys:
        symbol, side = key
        db_qty = db.get(key, 0.0)
        ex_qty = ex.get(key, 0.0)
        if key in db and key not in ex:
            discrepancies.append(
                Discrepancy(
                    type=DiscrepancyType.MISSING_ON_EXCHANGE,
                    symbol=symbol,
                    side=side,
                    db_qty=db_qty,
                    exchange_qty=0.0,
                )
            )
        elif key not in db and key in ex:
            discrepancies.append(
                Discrepancy(
                    type=DiscrepancyType.ORPHAN_ON_EXCHANGE,
                    symbol=symbol,
                    side=side,
                    db_qty=0.0,
                    exchange_qty=ex_qty,
                )
            )
        else:
            threshold = _tolerance_threshold(db_qty, tolerance_pct, min_step_qty)
            if abs(db_qty - ex_qty) > threshold:
                discrepancies.append(
                    Discrepancy(
                        type=DiscrepancyType.MISMATCH,
                        symbol=symbol,
                        side=side,
                        db_qty=db_qty,
                        exchange_qty=ex_qty,
                    )
                )

    return ReconciliationReport(checked=len(keys), discrepancies=discrepancies)


__all__ = ["reconcile"]
