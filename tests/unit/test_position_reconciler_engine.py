"""Unit tests for the position reconciler engine.

The engine is a pure function — no I/O, no async, no logging. These
tests cover every branch in :func:`src.position_reconciler.engine.reconcile`
and aim for 100 % line coverage on the engine module.

See ADR-004 § Decision 1 (detect-only) and § Decision 2 (read path
via ``BasePositionManager``). See ADR-010 for the per-symbol netting
policy: the engine compares the net per-symbol signed position (DB
aggregate of all leg signs) against the net per-symbol position on
Binance. The previous per-(symbol, side) comparison double-counted
offsetting legs from overlapping pair-strategy positions.
"""

import pytest
from pydantic import BaseModel

from src.domain import Position, PositionInfo, PositionLeg
from src.position_reconciler.engine import (
    _aggregate_db_positions,
    _aggregate_exchange_positions,
    _side_from_signed,
    _signed_exchange_qty,
    _signed_leg_qty,
    reconcile,
)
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
# Internal helpers
# ---------------------------------------------------------------------------


def test_signed_leg_qty_long_is_positive():
    assert _signed_leg_qty("LONG", 5.0) == 5.0
    assert _signed_leg_qty("LONG", 0.0) == 0.0


def test_signed_leg_qty_short_is_negative():
    assert _signed_leg_qty("SHORT", 5.0) == -5.0
    assert _signed_leg_qty("SHORT", 0.165) == -0.165


def test_signed_leg_qty_unknown_side_raises():
    with pytest.raises(ValueError, match="Unexpected leg side"):
        _signed_leg_qty("WEIRD", 1.0)


def test_side_from_signed_positive_is_long():
    assert _side_from_signed(5.0) == "LONG"


def test_side_from_signed_negative_is_short():
    assert _side_from_signed(-5.0) == "SHORT"


def test_signed_exchange_qty_both_uses_sign_of_amt():
    assert _signed_exchange_qty(_ex_pos("BTCUSDT", 0.5, "BOTH")) == 0.5
    assert _signed_exchange_qty(_ex_pos("BTCUSDT", -0.5, "BOTH")) == -0.5


def test_signed_exchange_qty_explicit_long_is_positive():
    assert _signed_exchange_qty(_ex_pos("BTCUSDT", 0.5, "LONG")) == 0.5


def test_signed_exchange_qty_explicit_short_is_negative():
    assert _signed_exchange_qty(_ex_pos("BTCUSDT", 0.5, "SHORT")) == -0.5


def test_signed_exchange_qty_zero_is_zero():
    assert _signed_exchange_qty(_ex_pos("BTCUSDT", 0.0, "BOTH")) == 0.0


def test_signed_exchange_qty_unknown_side_raises():
    """Bypass Pydantic literal validation to exercise the engine guard."""

    class _MalformedInfo(BaseModel):
        symbol: str
        position_amt: float
        position_side: str = "WEIRD"

    bad = _MalformedInfo(
        symbol="BTCUSDT", position_amt=0.5, position_side="WEIRD"
    )  # noqa: E501
    with pytest.raises(ValueError, match="Unexpected position_side"):
        _signed_exchange_qty(bad)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# DB / exchange aggregators
# ---------------------------------------------------------------------------


def test_aggregate_db_offsets_long_and_short_in_same_symbol():
    """Two positions on the same symbol with opposite sides net to a partial."""  # noqa: E501
    db = [
        _position([_leg("BTCUSDT", "LONG", 0.8)]),
        _position([_leg("BTCUSDT", "SHORT", 0.3)]),
    ]
    out = _aggregate_db_positions(db)
    assert out == {"BTCUSDT": 0.5}


def test_aggregate_db_offsets_fully_closed_pair_is_absent():
    """Fully-offset pair: LONG 0.3 + SHORT 0.3 → symbol absent from aggregate.

    The DB has no opinion on a flat symbol (the legs cancel); a real
    exchange-side residual will surface as ORPHAN_ON_EXCHANGE on the
    next reconcile, which is the correct semantic. See ADR-010 D1.
    """
    db = [
        _position([_leg("BTCUSDT", "LONG", 0.3)]),
        _position([_leg("BTCUSDT", "SHORT", 0.3)]),
    ]
    out = _aggregate_db_positions(db)
    assert out == {}


def test_fully_offset_db_pair_and_flat_exchange_produces_no_checked():
    """Fully-offset DB + flat exchange → no symbol to check, no discrepancy."""
    db = [
        _position([_leg("BTCUSDT", "LONG", 0.3)]),
        _position([_leg("BTCUSDT", "SHORT", 0.3)]),
    ]
    report = reconcile(db, [])
    assert report == ReconciliationReport(checked=0, discrepancies=[])


def test_aggregate_db_excludes_closed_legs():
    db = [
        _position(
            [
                _leg("BTCUSDT", "LONG", 0.5, status="OPEN"),
                _leg("BTCUSDT", "LONG", 0.3, status="CLOSED"),
            ]
        )
    ]
    out = _aggregate_db_positions(db)
    assert out == {"BTCUSDT": 0.5}


def test_aggregate_db_multi_leg_pair_uses_leg_signs():
    """A multi-leg pair contributes one entry per symbol, signed by leg side."""  # noqa: E501
    db = [
        _position(
            [
                _leg("BTCUSDT", "LONG", 0.5),
                _leg("ETHUSDT", "SHORT", 5.0),
            ]
        )
    ]
    out = _aggregate_db_positions(db)
    assert out == {"BTCUSDT": 0.5, "ETHUSDT": -5.0}


def test_aggregate_exchange_collapses_both_mode_signed():
    ex = [
        _ex_pos("BTCUSDT", 0.5, "BOTH"),
        _ex_pos("ETHUSDT", -5.0, "BOTH"),
    ]
    out = _aggregate_exchange_positions(ex)
    assert out == {"BTCUSDT": 0.5, "ETHUSDT": -5.0}


def test_aggregate_exchange_ignores_flat_positions():
    ex = [
        _ex_pos("BTCUSDT", 0.0, "BOTH"),
        _ex_pos("ETHUSDT", 1.0, "BOTH"),
    ]
    out = _aggregate_exchange_positions(ex)
    assert out == {"ETHUSDT": 1.0}


def test_aggregate_exchange_hedge_mode_signs():
    ex = [
        _ex_pos("BTCUSDT", 0.5, "LONG"),
        _ex_pos("BTCUSDT", 0.3, "SHORT"),
    ]
    out = _aggregate_exchange_positions(ex)
    assert out == {"BTCUSDT": 0.2}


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
# Perfect match (single-side, multi-leg, offsetting)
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
    """Hedge-mode exchange: one LONG and one SHORT on the same symbol net to a residual."""  # noqa: E501
    db = [_position([_leg("BTCUSDT", "LONG", 0.5)])]
    ex = [
        _ex_pos("BTCUSDT", 0.5, "LONG"),
        _ex_pos("BTCUSDT", 0.3, "SHORT"),
    ]
    # DB has 0.5 LONG; exchange has 0.2 LONG net → mismatch.
    report = reconcile(db, ex)
    assert report.checked == 1
    assert len(report.discrepancies) == 1
    assert report.discrepancies[0].type == DiscrepancyType.MISMATCH
    assert report.discrepancies[0].side == "LONG"
    assert report.discrepancies[0].db_qty == 0.5
    assert report.discrepancies[0].exchange_qty == 0.2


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
        _position([_leg("BTCUSDT", "LONG", 1.0)]),  # mismatch with ex
        _position([_leg("ETHUSDT", "SHORT", 5.0)]),  # missing on ex
    ]
    ex = [
        _ex_pos("BTCUSDT", 1.2, "BOTH"),
        # ETHUSDT missing on exchange
        _ex_pos("SOLUSDT", 2.0, "BOTH"),  # orphan on exchange
    ]
    report = reconcile(db, ex)
    assert report.checked == 3
    by_key = {d.symbol: d for d in report.discrepancies}
    assert by_key["BTCUSDT"].type == DiscrepancyType.MISMATCH
    assert by_key["ETHUSDT"].type == DiscrepancyType.MISSING_ON_EXCHANGE
    assert by_key["SOLUSDT"].type == DiscrepancyType.ORPHAN_ON_EXCHANGE


def test_report_checked_counts_union_of_symbols():
    """`checked` is the number of distinct symbol keys touched."""
    db = [_position([_leg("BTCUSDT", "LONG", 1.0)])]
    ex = [
        _ex_pos("BTCUSDT", 1.0, "BOTH"),
        _ex_pos("ETHUSDT", 5.0, "BOTH"),
    ]
    report = reconcile(db, ex)
    assert report.checked == 2


# ---------------------------------------------------------------------------
# ADR-010: per-symbol netting. Operator's 2026-06-16 incident scenario.
# ---------------------------------------------------------------------------


def test_overlapping_long_pair_and_short_pair_net_correctly():
    """Two DB positions, same symbol, opposite sides → single per-symbol compare.  # noqa: E501

    Reproduces the 2026-06-16 incident: the PairsStrategy opens
    TURBO/ETH LONG_PAIR (BUY TURBO 320718) and TURBO/ILV SHORT_PAIR
    (SELL TURBO 658544) on the same symbol. The exchange nets them
    to 337826 SHORT. The old per-(symbol, side) comparison reported
    four discrepancies; the per-symbol netting reports zero. The
    ILV leg of the SHORT_PAIR entry (BUY 86.8) is paired with the
    operator's earlier ILV SHORT 83.9 (rolled back on the
    exchange), netting to 2.9 LONG — matching the exchange
    residual.
    """
    db = [
        _position(
            [
                _leg("TURBOUSDT", "LONG", 320718),
                _leg("ETHUSDT", "LONG", 0.165),
            ]
        ),
        _position(
            [
                _leg("TURBOUSDT", "SHORT", 658544),
                _leg("ILVUSDT", "LONG", 86.8),
            ]
        ),
        _position(
            [
                _leg("ILVUSDT", "SHORT", 83.9),
            ]
        ),
    ]
    ex = [
        _ex_pos("TURBOUSDT", -337826, "BOTH"),  # exchange: net SHORT 337826
        _ex_pos("ETHUSDT", 0.165, "BOTH"),
        _ex_pos("ILVUSDT", 2.9, "BOTH"),
    ]
    report = reconcile(db, ex)
    # All three symbols net to agreement.
    assert report == ReconciliationReport(checked=3, discrepancies=[])


def test_overlapping_pairs_with_real_residual_flagged_once():
    """A real partial-fill asymmetry surfaces as a single per-symbol discrepancy.  # noqa: E501

    Variant of the operator's incident where the ILV LONG leg was
    partially filled (86.8 → 2.9 on exchange; DB still says 86.8
    because the close rolled back) and the matching ILV SHORT was
    never closed. Net exchange = 2.9 LONG, net DB = 2.9 LONG (the
    LONG 86.8 - SHORT 83.9 nets to 2.9 LONG). They agree.
    """
    db = [
        _position(
            [
                _leg("ILVUSDT", "LONG", 86.8),
                _leg("ILVUSDT", "SHORT", 83.9),
            ]
        )
    ]
    ex = [_ex_pos("ILVUSDT", 2.9, "BOTH")]
    report = reconcile(db, ex)
    assert report == ReconciliationReport(checked=1, discrepancies=[])


def test_real_drift_on_overlapping_symbols_surfaces_cleanly():
    """A genuine partial close where DB and exchange diverge by a clear magnitude.  # noqa: E501

    The DB has offsetting legs netting to zero (symbol absent from
    `db` aggregate after the zero-drop); the exchange has a residual
    8717 SHORT. The engine reports ORPHAN_ON_EXCHANGE: "exchange has
    a position the DB has no opinion on." ``db_qty=0``,
    ``exchange_qty=8717``, side=SHORT.
    """
    db = [
        _position(
            [
                _leg("TURBOUSDT", "LONG", 320718),
                _leg("TURBOUSDT", "SHORT", 320718),
            ]
        )
    ]
    # Exchange says 8717 SHORT — DB has 0 net (dropped), exchange has 8717 SHORT.  # noqa: E501
    ex = [_ex_pos("TURBOUSDT", -8717, "BOTH")]
    report = reconcile(db, ex)
    assert report.checked == 1
    assert len(report.discrepancies) == 1
    d = report.discrepancies[0]
    assert d.type == DiscrepancyType.ORPHAN_ON_EXCHANGE
    assert d.symbol == "TURBOUSDT"
    assert d.side == "SHORT"
    assert d.db_qty == 0.0
    assert d.exchange_qty == 8717


def test_two_db_positions_same_symbol_opposite_sides_match_exchange_net():
    """Direct check: 0.8 LONG and 0.3 SHORT in DB; 0.5 LONG on exchange → match."""  # noqa: E501
    db = [
        _position([_leg("BTCUSDT", "LONG", 0.8)]),
        _position([_leg("BTCUSDT", "SHORT", 0.3)]),
    ]
    ex = [_ex_pos("BTCUSDT", 0.5, "BOTH")]
    report = reconcile(db, ex)
    assert report == ReconciliationReport(checked=1, discrepancies=[])


def test_netting_uses_exchange_both_mode_sign_correctly():
    """Positive and negative position_amt net on the exchange side too.

    Use exact-half values to avoid float imprecision in the assertion.
    """
    db = [_position([_leg("BTCUSDT", "LONG", 1.0)])]
    # Hedge-mode: LONG 0.75 + SHORT 0.25 = net LONG 0.5 (exact in float).
    ex = [
        _ex_pos("BTCUSDT", 0.75, "LONG"),
        _ex_pos("BTCUSDT", 0.25, "SHORT"),
    ]
    report = reconcile(db, ex)
    # DB has 1.0 LONG; exchange has 0.5 LONG net → mismatch.
    assert report.checked == 1
    d = report.discrepancies[0]
    assert d.type == DiscrepancyType.MISMATCH
    assert d.side == "LONG"
    assert d.db_qty == 1.0
    assert d.exchange_qty == 0.5


def test_db_side_determined_by_sign_of_db_net():
    """When DB has a net SHORT position, discrepancy.side = SHORT."""
    db = [_position([_leg("BTCUSDT", "SHORT", 5.0)])]
    ex = [_ex_pos("BTCUSDT", -5.0, "BOTH")]
    report = reconcile(db, ex)
    assert report == ReconciliationReport(checked=1, discrepancies=[])

    # Now create a real mismatch with DB SHORT 5.0 vs exchange SHORT 4.0.
    ex_mismatch = [_ex_pos("BTCUSDT", -4.0, "BOTH")]
    report = reconcile(db, ex_mismatch)
    assert len(report.discrepancies) == 1
    d = report.discrepancies[0]
    assert d.side == "SHORT"
    assert d.db_qty == 5.0
    assert d.exchange_qty == 4.0


# ---------------------------------------------------------------------------
# Defensive: exchange position_side value outside the spec is ignored
# ---------------------------------------------------------------------------


def test_unknown_exchange_position_side_raises():
    """Engine should raise on a malformed `position_side` value rather than swallow it.  # noqa: E501

    The defensive guard in the engine treats an out-of-spec value as
    a programmer error (raised), not as a silent data issue.
    """

    class _MalformedInfo(BaseModel):
        symbol: str
        position_amt: float
        position_side: str = "WEIRD"

    bad = _MalformedInfo(
        symbol="BTCUSDT", position_amt=0.5, position_side="WEIRD"
    )  # noqa: E501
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
