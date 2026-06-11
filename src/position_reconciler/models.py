"""Pydantic models for the position reconciler engine.

The engine is a pure function (see :mod:`src.position_reconciler.engine`)
that takes already-fetched DB and Binance state and returns a
:class:`ReconciliationReport`. This module holds the data shapes; the
engine holds the comparison logic. No I/O, no async, no logging.
"""

from enum import Enum
from typing import List

from pydantic import BaseModel, Field

from src.domain import Position


class DiscrepancyType(str, Enum):
    """Kinds of divergence between the DB and Binance position sets.

    - ``MISMATCH``: both sides report a position for the same
      ``(symbol, side)`` but the quantities differ by more than the
      configured tolerance.
    - ``MISSING_ON_EXCHANGE``: the DB has a position but Binance reports
      none (zero ``position_amt``) for the same ``(symbol, side)``.
    - ``ORPHAN_ON_EXCHANGE``: Binance reports a position but the DB has
      no position for that ``(symbol, side)``.
    """

    MISMATCH = "mismatch"
    MISSING_ON_EXCHANGE = "missing_on_exchange"
    ORPHAN_ON_EXCHANGE = "orphan_on_exchange"


class Discrepancy(BaseModel):
    """A single divergence between the DB and Binance position sets."""

    type: DiscrepancyType
    symbol: str
    side: str
    db_qty: float
    exchange_qty: float


class ReconciliationReport(BaseModel):
    """Result of comparing DB positions against Binance positions.

    ``checked`` is the number of distinct ``(symbol, side)`` keys that
    existed on at least one side. ``discrepancies`` is the list of
    divergences found; an empty list means the two views agree (within
    the configured tolerance).
    """

    checked: int = 0
    discrepancies: List[Discrepancy] = Field(default_factory=list)


__all__ = [
    "Discrepancy",
    "DiscrepancyType",
    "ReconciliationReport",
    "Position",
]
