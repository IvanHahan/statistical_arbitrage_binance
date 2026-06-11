"""Position reconciler: scheduled comparison of DB positions vs. Binance.

Detects and alerts on divergence between the open positions recorded in
PostgreSQL (source of truth, exposed by :class:`BasePositionManager`) and the
open positions reported by Binance Futures. The reconciler is **read-only**
on both sides: it never writes to the DB, never places orders, and never
mutates the :class:`PositionManager` cache. All remediation is an explicit
operator action.

The two binding architectural decisions for this module are recorded in
:doc:`/docs/adrs/adr-004-position-reconciler-policy` and are immutable
per methodology §14.
"""
