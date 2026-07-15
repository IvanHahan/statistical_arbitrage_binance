"""Pure PnL calculation for position legs.

This module holds the leg-PnL math factored out of the position store.
It is a **pure function over its inputs**: no ``self``, no I/O, no async,
no logging. The caller owns when/if the result is persisted (e.g. the
position monitor writes it to the Redis live layer via
:class:`~src.data_operations.positions.PositionCRUD`; the trading
service computes realized PnL on close).

The function mutates the passed :class:`~src.domain.PositionLeg` in
place to keep call sites simple and behaviour-identical to the legacy
in-store implementation; it takes ``commission_rate`` as an explicit
argument so it has no hidden dependencies.
"""

from __future__ import annotations

from typing import Optional

from src.domain import PositionLeg

__all__ = ["calculate_leg_pnl"]


def calculate_leg_pnl(
    leg: PositionLeg,
    *,
    current_price: Optional[float] = None,
    exit_price: Optional[float] = None,
    expected_exit_price: Optional[float] = None,
    commission_rate: float = 0.0005,
) -> None:
    """Compute unrealized / realized / expected PnL for a leg in place.

    Args:
        leg: The position leg to update (mutated in place).
        current_price: Live mark price. When given, ``unrealized_pnl``
            and ``expected_pnl`` are recomputed against it.
        exit_price: Fill price on close. When given, ``realized_pnl``
            and ``exit_price`` are set. When ``None``, ``realized_pnl``
            is reset to ``0.0`` and ``exit_price`` to ``0``.
        expected_exit_price: Strategy's expected exit price. When given,
            ``expected_pnl`` is recomputed against it.
        commission_rate: Round-trip commission fraction applied to the
            entry + exit (or entry + current) notional.

    The LONG/SHORT direction is carried by ``leg.side``; quantity is
    always non-negative.
    """
    multiplier = 1 if leg.side == "LONG" else -1

    if current_price is not None:
        leg.current_price = current_price
        commission = (leg.entry_price + current_price) * leg.quantity * commission_rate
        leg.unrealized_pnl = (
            current_price - leg.entry_price
        ) * leg.quantity * multiplier - commission
        expected_commission = (
            (leg.expected_entry_price + current_price)
            * leg.quantity
            * commission_rate
        )
        leg.expected_pnl = (
            current_price - leg.expected_entry_price
        ) * leg.quantity * multiplier - expected_commission

    if exit_price is not None:
        commission = (leg.entry_price + exit_price) * leg.quantity * commission_rate
        leg.realized_pnl = (
            exit_price - leg.entry_price
        ) * leg.quantity * multiplier - commission
        leg.exit_price = exit_price
    else:
        leg.realized_pnl = 0.0
        leg.exit_price = 0

    if expected_exit_price is not None:
        expected_commission = (
            (leg.expected_entry_price + expected_exit_price)
            * leg.quantity
            * commission_rate
        )
        leg.expected_pnl = (
            expected_exit_price - leg.expected_entry_price
        ) * leg.quantity * multiplier - expected_commission
        leg.expected_exit_price = expected_exit_price
