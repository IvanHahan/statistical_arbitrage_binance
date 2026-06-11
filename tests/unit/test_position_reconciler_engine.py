"""Unit tests for the position reconciler engine.

The engine is a pure function — no I/O, no async, no logging. These
tests cover every branch in :func:`src.position_reconciler.engine.reconcile`
and aim for 100 % line coverage on the engine module.

See ADR-004 § Decision 1 (detect-only) and § Decision 2 (read path
via ``BasePositionManager``).
"""

import pytest
from pydantic import BaseModel

from src.domain import Position, PositionInfo, PositionLeg
from src.position_reconciler.engine import reconcile
from src.position_reconciler.models import (
    Discrepancy,
    DiscrepancyType,
    ReconciliationReport,
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


def _leg(symbol: str, side: str, qty: float, status: str = "OPEN") -> PositionLeg:
    return PositionLeg(
        symbol=symbol,
        side=side,
        status=status,
        entry_price=100.0,
        expected_entry_price=100.0,
        quantity=qty,
    )


def _position(legs: list) -> Position:
    return Position(strategy_type="test", status="OPEN", legs=legs)


def _ex_pos(symbol: str, amt: float, side: str = "BOTH") -> PositionInfo:
    return PositionInfo(
        symbol=symbol,
        break_even_price=100.0,
        entry_price=100.0,
        is_auto_add_margin=False,
        isolated_margin=0.0,
        isolated_wallet=0.0,
        leverage=1,
        liquidation_price=0.0,
        margin_type="crossed",
        mark_price=100.0,
        position_amt=amt,
        position_side=side,
        un_realized_profit=0.0,
        update_time=0,
    )


# ---------------------------------------------------------------------------
# Empty inputs
# ---------------------------------------------------------------------------


def test_empty_db_and_exchange_returns_empty_report():
    report = reconcile([], [])
    assert report == ReconciliationReport(checked=0, discrepancies=[])
    assert report.checked == 0
    assert report.discrepancies == []


def test_none_inputs_treated_as_empty():
    report = reconcile(None, None)
    assert report == ReconciliationReport(checked=0, discrepancies=[])


def test_empty_db_with_exchange_positions_flags_all_orphans():
    ex = [_ex_pos("BTCUSDT", 0.5, "BOTH"), _ex_pos("ETHUSDT", 1.0, "BOTH")]
    report = reconcile([], ex)
    assert report.checked == 2
    types = {d.type for d in report.discrepancies}
    assert types == {DiscrepancyType.ORPHAN_ON_EXCHANGE}
    by_sym = {d.symbol: d for d in report.discrepancies}
    assert by_sym["BTCUSDT"].side == "LONG"
    assert by_sym["BTCUSDT"].exchange_qty == 0.5
    assert by_sym["BTCUSDT"].db_qty == 0.0
    assert by_sym["ETHUSDT"].exchange_qty == 1.0


def test_empty_exchange_with_db_positions_flags_all_missing():
    db = [_position([_leg("BTCUSDT", "LONG", 0.5)])]
    report = reconcile(db, [])
    assert report.checked == 1
    assert len(report.discrepancies) == 1
    d = report.discrepancies[0]
    assert d.type == DiscrepancyType.MISSING_ON_EXCHANGE
    assert d.symbol == "BTCUSDT"
    assert d.side == "LONG"
    assert d.db_qty == 0.5
    assert d.exchange_qty == 0.0


# ---------------------------------------------------------------------------
# Perfect match
# ---------------------------------------------------------------------------


def test_perfect_match_single_leg():
    db = [_position([_leg("BTCUSDT", "LONG", 0.5)])]
    ex = [_ex_pos("BTCUSDT", 0.5, "BOTH")]
    report = reconcile(db, ex)
    assert report == ReconciliationReport(checked=1, discrepancies=[])


def test_perfect_match_multi_leg_pair():
    db = [
        _position(
            [
                _leg("BTCUSDT", "LONG", 0.5),
                _leg("ETHUSDT", "SHORT", 5.0),
            ]
        )
    ]
    ex = [
        _ex_pos("BTCUSDT", 0.5, "BOTH"),
        _ex_pos("ETHUSDT", -5.0, "BOTH"),
    ]
    report = reconcile(db, ex)
    assert report == ReconciliationReport(checked=2, discrepancies=[])


def test_perfect_match_explicit_long_and_short_position_sides():
    """Hedge-mode-flavoured input: one LONG and one SHORT on the same symbol."""
    db = [
        _position(
            [
                _leg("BTCUSDT", "LONG", 0.5),
                _leg("BTCUSDT", "SHORT", 0.3),
            ]
        )
    ]
    ex = [
        _ex_pos("BTCUSDT", 0.5, "LONG"),
        _ex_pos("BTCUSDT", 0.3, "SHORT"),
    ]
    report = reconcile(db, ex)
    assert report == ReconciliationReport(checked=2, discrepancies=[])


def test_multi_leg_pair_collapsed_via_aggregation():
    """Two DB positions on the same (symbol, side) sum into one comparison."""
    db = [
        _position([_leg("BTCUSDT", "LONG", 0.3)]),
        _position([_leg("BTCUSDT", "LONG", 0.2)]),
    ]
    ex = [_ex_pos("BTCUSDT", 0.5, "BOTH")]
    report = reconcile(db, ex)
    assert report == ReconciliationReport(checked=1, discrepancies=[])


def test_closed_db_legs_excluded_from_aggregation():
    """A partially-closed leg should not be counted in the DB total."""
    db = [
        _position(
            [
                _leg("BTCUSDT", "LONG", 0.5, status="OPEN"),
                _leg("BTCUSDT", "LONG", 0.3, status="CLOSED"),
            ]
        )
    ]
    ex = [_ex_pos("BTCUSDT", 0.5, "BOTH")]
    report = reconcile(db, ex)
    assert report == ReconciliationReport(checked=1, discrepancies=[])


# ---------------------------------------------------------------------------
# Mismatch (both sides present, qty differs by more than tolerance)
# ---------------------------------------------------------------------------


def test_qty_mismatch_above_tolerance_flagged():
    db = [_position([_leg("BTCUSDT", "LONG", 1.0)])]
    ex = [_ex_pos("BTCUSDT", 1.2, "BOTH")]
    report = reconcile(db, ex, tolerance_pct=0.001, min_step_qty=0.0)
    assert report.checked == 1
    assert len(report.discrepancies) == 1
    d = report.discrepancies[0]
    assert d.type == DiscrepancyType.MISMATCH
    assert d.symbol == "BTCUSDT"
    assert d.side == "LONG"
    assert d.db_qty == 1.0
    assert d.exchange_qty == 1.2


def test_qty_within_tolerance_not_flagged():
    db = [_position([_leg("BTCUSDT", "LONG", 1.0)])]
    # 0.05% off — within 0.1% default tolerance.
    ex = [_ex_pos("BTCUSDT", 1.0005, "BOTH")]
    report = reconcile(db, ex)
    assert report == ReconciliationReport(checked=1, discrepancies=[])


def test_qty_within_min_step_floor_not_flagged():
    """Even when % tolerance is 0, min_step_qty floor allows dust equality."""
    db = [_position([_leg("BTCUSDT", "LONG", 0.0001)])]
    ex = [_ex_pos("BTCUSDT", 0.0001, "BOTH")]
    report = reconcile(db, ex, tolerance_pct=0.0, min_step_qty=0.001)
    assert report == ReconciliationReport(checked=1, discrepancies=[])


def test_qty_above_min_step_floor_flagged_even_with_zero_pct_tolerance():
    db = [_position([_leg("BTCUSDT", "LONG", 0.5)])]
    ex = [_ex_pos("BTCUSDT", 0.5005, "BOTH")]
    report = reconcile(db, ex, tolerance_pct=0.0, min_step_qty=0.0001)
    assert len(report.discrepancies) == 1
    assert report.discrepancies[0].type == DiscrepancyType.MISMATCH


def test_negative_exchange_amt_resolves_to_short_side():
    """Binance BOTH-mode SHORT: position_amt is negative."""
    db = [_position([_leg("ETHUSDT", "SHORT", 5.0)])]
    ex = [_ex_pos("ETHUSDT", -5.0, "BOTH")]
    report = reconcile(db, ex)
    assert report == ReconciliationReport(checked=1, discrepancies=[])


def test_explicit_short_position_side_matches_negative_qty_check():
    db = [_position([_leg("ETHUSDT", "SHORT", 5.0)])]
    # SHORT hedge-mode: position_amt is non-negative, side is "SHORT".
    ex = [_ex_pos("ETHUSDT", 5.0, "SHORT")]
    report = reconcile(db, ex)
    assert report == ReconciliationReport(checked=1, discrepancies=[])


# ---------------------------------------------------------------------------
# Flat exchange positions are ignored
# ---------------------------------------------------------------------------


def test_flat_exchange_positions_ignored():
    db = [_position([_leg("BTCUSDT", "LONG", 0.5)])]
    ex = [
        _ex_pos("BTCUSDT", 0.0, "BOTH"),  # flat — ignored
        _ex_pos("ETHUSDT", 0.0, "BOTH"),  # flat — ignored
    ]
    report = reconcile(db, ex)
    # Only BTCUSDT should appear, and only on the DB side → missing.
    assert report.checked == 1
    assert report.discrepancies[0].type == DiscrepancyType.MISSING_ON_EXCHANGE


# ---------------------------------------------------------------------------
# Mixed scenarios
# ---------------------------------------------------------------------------


def test_mixed_discrepancies_in_single_run():
    db = [
        _position([_leg("BTCUSDT", "LONG", 1.0)]),       # mismatch with ex
        _position([_leg("ETHUSDT", "SHORT", 5.0)]),      # missing on ex
    ]
    ex = [
        _ex_pos("BTCUSDT", 1.2, "BOTH"),
        # ETHUSDT missing on exchange
        _ex_pos("SOLUSDT", 2.0, "BOTH"),  # orphan on exchange
    ]
    report = reconcile(db, ex)
    assert report.checked == 3
    by_key = {(d.symbol, d.side): d for d in report.discrepancies}
    assert by_key[("BTCUSDT", "LONG")].type == DiscrepancyType.MISMATCH
    assert by_key[("ETHUSDT", "SHORT")].type == DiscrepancyType.MISSING_ON_EXCHANGE
    assert by_key[("SOLUSDT", "LONG")].type == DiscrepancyType.ORPHAN_ON_EXCHANGE


def test_report_checked_counts_union_of_keys():
    """`checked` is the number of distinct (symbol, side) keys touched."""
    db = [_position([_leg("BTCUSDT", "LONG", 1.0)])]
    ex = [
        _ex_pos("BTCUSDT", 1.0, "BOTH"),
        _ex_pos("ETHUSDT", 5.0, "BOTH"),
    ]
    report = reconcile(db, ex)
    assert report.checked == 2


# ---------------------------------------------------------------------------
# Defensive: exchange position_side value outside the spec is ignored
# ---------------------------------------------------------------------------


def test_unknown_exchange_position_side_raises():
    """Engine should raise on a malformed `position_side` value rather than swallow it.

    The defensive guard in the engine treats an out-of-spec value as a
    programmer error (raised), not as a silent data issue.
    """

    class _MalformedInfo(BaseModel):
        symbol: str
        position_amt: float
        position_side: str = "WEIRD"

    bad = _MalformedInfo(symbol="BTCUSDT", position_amt=0.5, position_side="WEIRD")
    with pytest.raises(ValueError, match="Unexpected position_side"):
        reconcile([], [bad])


# ---------------------------------------------------------------------------
# Discrepancy / Report model sanity
# ---------------------------------------------------------------------------


def test_discrepancy_model_serialises_with_enum_string_value():
    d = Discrepancy(
        type=DiscrepancyType.MISMATCH,
        symbol="BTCUSDT",
        side="LONG",
        db_qty=1.0,
        exchange_qty=1.2,
    )
    dumped = d.model_dump()
    assert dumped["type"] == "mismatch"


def test_reconciliation_report_default_values():
    """ReconciliationReport() with no args should be a valid empty report."""
    r = ReconciliationReport()
    assert r.checked == 0
    assert r.discrepancies == []
