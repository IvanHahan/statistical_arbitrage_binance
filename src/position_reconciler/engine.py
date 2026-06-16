"""Pure-function engine for the position reconciler.

Compares the open positions recorded in PostgreSQL against the open
positions reported by Binance Futures and produces a
:class:`ReconciliationReport`. This module has **no I/O, no async, no
logging, no metrics, no scheduling** — it is a pure function over its
inputs. The job module (:mod:`src.position_reconciler.job`) is the only
thing that fetches data, updates metrics, and sends alerts.

Netting policy (ADR-010): the comparison is **per-symbol net**, not
per-(symbol, side). Binance has no notion of "pair"; a `LONG_PAIR`
and a `SHORT_PAIR` on overlapping symbols (e.g. TURBO/ETH LONG_PAIR
and TURBO/ILV SHORT_PAIR) are the intended shape of the PairsStrategy
portfolio. On the exchange those legs offset to the net per-symbol
position, and the reconciler compares that net against the
strategy's own net. The previous per-(symbol, side) comparison
double-counted the offsetting legs and produced false-positive
``MISSING_ON_EXCHANGE`` / ``MISMATCH`` discrepancies on every
overlapping pair.
"""

from typing import Dict, Iterable, List

from src.domain import Position, PositionInfo
from src.position_reconciler.models import (
    Discrepancy,
    DiscrepancyType,
    ReconciliationReport,
)


def _signed_leg_qty(side: str, qty: float) -> float:
    """Apply the sign convention: LONG = +, SHORT = -.

    ``PositionLeg.quantity`` is always non-negative; the side carries
    the direction. A leg with ``side="LONG"`` contributes ``+qty`` to
    the symbol's net, a leg with ``side="SHORT"`` contributes ``-qty``.
    """
    if side == "LONG":
        return float(qty)
    if side == "SHORT":
        return -float(qty)
    raise ValueError(f"Unexpected leg side: {side!r}")


def _aggregate_db_positions(
    positions: Iterable[Position],
) -> Dict[str, float]:
    """Collapse DB ``Position.legs`` to ``symbol -> net signed qty``.

    Closed legs (``leg.status == "CLOSED"``) are excluded so that a
    partially-closed position contributes its remaining open legs only.
    The net for a symbol is the algebraic sum of its legs (LONG = +,
    SHORT = -); a fully-offset pair (one LONG and one SHORT of the
    same size) collapses to zero and the symbol is dropped from the
    result, on the rationale that the DB has no opinion on a flat
    symbol. See ADR-010.
    """
    out: Dict[str, float] = {}
    for position in positions:
        for leg in position.legs:
            if leg.status == "CLOSED":
                continue
            signed = _signed_leg_qty(leg.side, leg.quantity)
            out[leg.symbol] = out.get(leg.symbol, 0.0) + signed
    return {symbol: qty for symbol, qty in out.items() if qty != 0.0}


def _signed_exchange_qty(pos: PositionInfo) -> float:
    """Resolve a Binance ``PositionInfo`` to a signed quantity.

    Resolution matches the pre-netting contract:

    - ``position_side == "BOTH"`` → sign of ``position_amt``; qty is
      ``abs(position_amt)``.
    - ``position_side == "LONG"`` → ``+amt`` (always >= 0 on the
      active side per Binance contract).
    - ``position_side == "SHORT"`` → ``-amt`` (sign flipped, since
      the active side is the SHORT leg).

    Flat positions (``position_amt == 0``) are filtered out by the
    caller; the function does not handle them. An out-of-spec
    ``position_side`` is raised as a programmer error.
    """
    amt = float(pos.position_amt)
    if amt == 0.0:
        return 0.0
    if pos.position_side == "BOTH":
        return amt
    if pos.position_side == "LONG":
        return amt
    if pos.position_side == "SHORT":
        return -amt
    raise ValueError(f"Unexpected position_side: {pos.position_side!r}")


def _aggregate_exchange_positions(
    positions: Iterable[PositionInfo],
) -> Dict[str, float]:
    """Collapse Binance ``PositionInfo`` to ``symbol -> net signed qty``.

    Flat positions (``position_amt == 0``) are ignored. A position
    with ``position_side`` outside the Binance spec is treated as
    malformed and raised; defensive against bad payloads.
    """
    out: Dict[str, float] = {}
    for pos in positions:
        signed = _signed_exchange_qty(pos)
        if signed == 0.0:
            continue
        out[pos.symbol] = out.get(pos.symbol, 0.0) + signed
    return out


def _tolerance_threshold(
    db_qty: float,
    tolerance_pct: float,
    min_step_qty: float,
) -> float:
    """Allowed absolute difference between DB and exchange qty for a match.

    Returns ``max(abs(db_qty) * tolerance_pct, min_step_qty)``. Using
    the absolute floor lets dust quantities (DB and exchange both
    report something below ``min_step_qty``) compare equal.
    """
    return max(abs(db_qty) * tolerance_pct, min_step_qty)


def _side_from_signed(qty: float) -> str:
    """Map a signed qty to ``"LONG"`` or ``"SHORT"``.

    A zero qty is unreachable at discrepancy-construction time
    (the report loop only produces discrepancies for keys present on
    at least one side with non-zero magnitude on at least one side),
    so we don't handle the zero case here.
    """
    return "LONG" if qty > 0 else "SHORT"


def reconcile(
    db_positions: List[Position],
    exchange_positions: List[PositionInfo],
    *,
    tolerance_pct: float = 0.001,
    min_step_qty: float = 0.0,
) -> ReconciliationReport:
    """Compare DB positions against Binance positions per-symbol net.

    For every symbol present on at least one side:

    - **Both sides non-zero** with ``|db - ex| <= max(|db| *
      tolerance_pct, min_step_qty)`` → match.
    - **Both sides non-zero** but the magnitude differs by more than
      the threshold → :class:`DiscrepancyType.MISMATCH`. The
      discrepancy's ``side`` is the sign of ``db_qty``; both
      ``db_qty`` and ``exchange_qty`` are reported as absolute
      magnitudes.
    - **DB only** (non-zero net) → ``MISSING_ON_EXCHANGE``.
    - **Exchange only** (non-zero net) → ``ORPHAN_ON_EXCHANGE``.

    The function is pure: same inputs → same output, no side effects.

    Args:
        db_positions: Positions from
            ``BasePositionManager.get_all_active_positions()``. May be
            empty; ``None`` is treated as an empty list.
        exchange_positions: Positions from
            ``BinanceClient.account_info()["positions"]``. May be empty;
            ``None`` is treated as an empty list. Flat positions
            (``position_amt == 0``) are ignored.
        tolerance_pct: Relative tolerance on qty, applied to the
            absolute DB qty side of the comparison. Default ``0.001``
            (0.1 %).
        min_step_qty: Absolute floor for the tolerance. Useful to
            treat two zero-or-dust quantities as equal even when the
            percentage tolerance would otherwise require an exact
            match. Default ``0.0``.

    Returns:
        A :class:`ReconciliationReport` describing what was checked
        (distinct symbols touched) and any discrepancies found.
    """
    db = _aggregate_db_positions(db_positions or [])
    ex = _aggregate_exchange_positions(exchange_positions or [])

    keys = set(db) | set(ex)
    discrepancies: List[Discrepancy] = []
    for symbol in keys:
        db_qty_signed = db.get(symbol, 0.0)
        ex_qty_signed = ex.get(symbol, 0.0)
        db_abs = abs(db_qty_signed)
        ex_abs = abs(ex_qty_signed)
        if symbol in db and symbol not in ex:
            discrepancies.append(
                Discrepancy(
                    type=DiscrepancyType.MISSING_ON_EXCHANGE,
                    symbol=symbol,
                    side=_side_from_signed(db_qty_signed),
                    db_qty=db_abs,
                    exchange_qty=0.0,
                )
            )
        elif symbol not in db and symbol in ex:
            discrepancies.append(
                Discrepancy(
                    type=DiscrepancyType.ORPHAN_ON_EXCHANGE,
                    symbol=symbol,
                    side=_side_from_signed(ex_qty_signed),
                    db_qty=0.0,
                    exchange_qty=ex_abs,
                )
            )
        else:
            threshold = _tolerance_threshold(
                db_qty_signed, tolerance_pct, min_step_qty
            )
            if abs(db_qty_signed - ex_qty_signed) > threshold:
                discrepancies.append(
                    Discrepancy(
                        type=DiscrepancyType.MISMATCH,
                        symbol=symbol,
                        side=_side_from_signed(db_qty_signed),
                        db_qty=db_abs,
                        exchange_qty=ex_abs,
                    )
                )

    return ReconciliationReport(checked=len(keys), discrepancies=discrepancies)


__all__ = ["reconcile"]
