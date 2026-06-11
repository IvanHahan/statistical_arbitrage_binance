"""Configuration for the position reconciler.

The reconciler is detect + alert only (see
[ADR-004 § Decision 1](../adrs/adr-004-position-reconciler-policy.md))
and reads positions via ``BasePositionManager`` (see
[ADR-004 § Decision 2](../adrs/adr-004-position-reconciler-policy.md)).
This module only holds the tunable parameters; the policy itself lives
in the ADR.
"""

from pydantic import BaseModel, Field


class PositionReconcilerConfig(BaseModel):
    """Configuration for ``PositionReconcilerJob`` and its scheduler.

    Attributes:
        enabled: Master switch. ``False`` short-circuits scheduling and
            manual triggers (useful for local dev with no exchange
            credentials).
        interval_sec: How often the scheduler fires the job. Default
            300 s (5 min) per DESIGN § 13.5.3.
        quantity_tolerance_pct: Relative tolerance on quantity
            comparison, as a fraction. Default 0.001 = 0.1 %. The
            absolute tolerance is ``max(db * quantity_tolerance_pct,
            min_step_qty)``.
        alert_cooldown_sec: Suppress a duplicate alert for the same
            ``(type, symbol, side)`` signature within this window.
            Default 300 s (5 min) — matches the tick interval so a
            persistent discrepancy alerts at most once per tick.
    """

    enabled: bool = Field(default=True)
    interval_sec: int = Field(default=300, ge=1)
    quantity_tolerance_pct: float = Field(default=0.001, ge=0.0, lt=1.0)
    alert_cooldown_sec: int = Field(default=300, ge=0)
