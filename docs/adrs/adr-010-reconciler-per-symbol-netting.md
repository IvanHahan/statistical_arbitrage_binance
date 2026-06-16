# ADR-010: Position Reconciler Netting Policy — Compare Per-Symbol Net, Not Per-(Symbol, Side)

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-16 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — (does not supersede ADR-004; the reconciler still detects + alerts only) |
| **Superseded by** | — |

---

## Context

### Symptom

On 2026-06-16 at ~06:11 UTC, the position reconciler (ADR-004) reported
four discrepancies in a single tick:

```
checked: 8
  - [mismatch]           TURBOUSDT SHORT: db=658544  exchange=337826
  - [missing_on_exchange] ILVUSDT  SHORT: db=83.9    exchange=0.0
  - [missing_on_exchange] TURBOUSDT LONG: db=320718  exchange=0.0
  - [mismatch]           ILVUSDT  LONG: db=86.8     exchange=2.9
```

Tracing the math, the four discrepancies collapse to two
fully-self-consistent stories:

- **TURBOUSDT**: DB has 320718 LONG + 658544 SHORT, netting to **337826 SHORT**.
  Exchange: 337826 SHORT. **They match.**
- **ILVUSDT**: DB has 86.8 LONG + 83.9 SHORT, netting to **2.9 LONG**.
  Exchange: 2.9 LONG. **They match.**

The four "discrepancies" are an artefact of the engine's aggregation
key, not a real DB/exchange drift. The PairsStrategy opens
opposite-direction positions on overlapping symbols (e.g. TURBO/ETH
LONG_PAIR and TURBO/ILV SHORT_PAIR) because the per-pair capacity
check at `src/strategies/pair_strategy.py:924` is per-pair, not
per-symbol. On Binance those legs offset to the net per-symbol
position. The current reconciler engine at
`src/position_reconciler/engine.py:30-47` aggregates by
`(symbol, side)` and therefore *double-counts* the offsetting legs —
reporting them as `MISSING_ON_EXCHANGE` / `MISMATCH` against a
zero-quantity on the other side.

This is the second false-positive class observed in production for
the reconciler. The first (closed legs not marked `CLOSED` in the
DB) is documented in TRACKER T-031 § Notes; the netting fix in this
ADR is the other half.

### Forces

- **Binance has no notion of "pair".** It reports one `position_amt`
  per `(symbol, position_side)`, with `position_side ∈ {"BOTH",
  "LONG", "SHORT"}`. It does not know that a +320718 LONG and a
  -320718 SHORT on the same symbol came from the same pair strategy
  decision. The exchange's view is the net per-symbol position.
- **The PairsStrategy opens offsetting legs deliberately.** A
  `LONG_PAIR` and a `SHORT_PAIR` on overlapping symbols is the
  intended shape of an actively-trading portfolio. The strategy
  itself checks per-pair capacity, not per-symbol capacity, and that
  is the right policy at the strategy level.
- **The engine's contract is "DB and exchange agree".** If the
  per-(symbol, side) view surfaces "LONG missing on exchange" and
  "SHORT missing on exchange" for the same symbol at the same time,
  the alert noise drowns out the real cases (an asymmetric partial
  fill on a real close, a strategy bug that stranded one leg, a
  manual exchange operation).
- **Netting loses information.** If position A is TURBO/ETH
  LONG_PAIR and position B is TURBO/ILV SHORT_PAIR, both fully open,
  the net TURBO is small (legs offset). A bug in B that drops one
  leg manifests as a residual that *looks* like a partial A. The
  side-by-side view surfaces the *structure* of "you have LONG and
  SHORT in DB; you have one or the other on the exchange" and treats
  that structure as a discrepancy.

The trade-off is real but the answer is clear: the reconciler is a
sanity check that the **net** state matches, not a structural audit
of the portfolio. The structural audit is the strategy's own
per-pair state. ADR-004 § Decision 1 says "detect + alert only"; the
detect is "DB and exchange disagree", and the exchange only knows
about the net.

## Decision

### D1 — The engine aggregates by `symbol`, not by `(symbol, side)`

`_aggregate_db_positions` in `src/position_reconciler/engine.py` is
rewritten to collapse the position list to a `Dict[str, float]`
mapping each symbol to a **signed net quantity** (LONG = +, SHORT
= −). A position with legs `[(TURBO, LONG, 320718), (TURBO, SHORT,
658544), (ETH, SHORT, 0.165)]` aggregates to `{"TURBO": 337826,
"ETH": -0.165}` (note: −0.165, the net is SHORT on ETH too — wait,
SHORT is negative, so `(ETH, SHORT, 0.165)` contributes -0.165; the
net ETH is 0 - 0.165 = -0.165 if there are no other ETH legs).

`_aggregate_exchange_positions` is also rewritten to return a
`Dict[str, float]` with signed quantities, where the sign is
resolved from the existing `position_side` and `position_amt`
contract (BOTH-mode: sign of `position_amt`; LONG/SHORT-mode: the
side itself).

`reconcile` walks the union of the two keys' symbols and reports
discrepancies at the per-symbol level:

- `MISMATCH`: both DB and exchange have a non-zero net for the
  symbol, and `|db_net − ex_net| > max(|db_net| * tolerance_pct,
  min_step_qty)`.
- `MISSING_ON_EXCHANGE`: DB has a non-zero net for the symbol,
  exchange has zero (or the symbol is exchange-absent).
- `ORPHAN_ON_EXCHANGE`: exchange has a non-zero net for the symbol,
  DB has zero (or the symbol is DB-absent).

### D2 — `Discrepancy.side` is now derived from the sign of the net quantity, not the leg

`Discrepancy.side: str` is preserved (no schema break) but the value
is the side of the **net** quantity, not a single leg. `db_qty` and
`exchange_qty` are absolute values (always ≥ 0); the side is
`"LONG"` if `db_net > 0` (or `ex_net > 0` for orphan) and `"SHORT"`
otherwise. A 0-vs-0 comparison never produces a discrepancy, so the
`"FLAT"` case is unreachable in the report.

The alert format at `src/position_reconciler/job.py:286` becomes:

```
  - [mismatch] TURBOUSDT SHORT: db=337826 exchange=337826
```

— a single line per symbol, direction in the `SIDE` token, magnitudes
unsigned.

### D3 — `ReconciliationReport.checked` is the number of distinct symbols touched

Was "distinct `(symbol, side)` keys", now "distinct `symbol` keys".
This is a strict reduction in `checked` for any portfolio with
overlapping symbols (which is most portfolios). The reduction is
correct: a per-symbol comparison touches one symbol.

### D4 — The dedup key in `_last_alert_ts` keeps the `(type, symbol, side)` shape

A discrepancy that flips sign between ticks (e.g. a partial close
turns a net LONG into a net SHORT) gets a different `(symbol, side)`
key and therefore re-alerts. This is the desired behaviour: a sign
flip is a real change in the residual. The cooldown is per
`(type, symbol, side)`; a sign flip starts a fresh cooldown for the
new sign.

## Consequences

### Positive

- The four discrepancies from the 2026-06-16 incident collapse to
  zero. The operator stops getting spammed every 5 minutes.
- Real drift surfaces cleanly. A genuine partial-fill asymmetry on a
  multi-leg close (one leg filled, the other rolled back) shows up
  as a single per-symbol discrepancy with a clear magnitude — not
  as two `MISSING_ON_EXCHANGE` lines and a `MISMATCH` line that
  share a diff.
- The engine becomes structurally simpler: one dict per side, one
  walk of the union, no per-side key expansion. The docstring at
  `src/position_reconciler/engine.py:30-39` shrinks correspondingly.
- The Pydantic models in `src/position_reconciler/models.py` are
  unchanged in shape (`Discrepancy.side: str`, `db_qty: float`,
  `exchange_qty: float`). The semantics of `side` and the sign of
  the qty fields change; the alert format at the job layer is the
  only operator-visible change.

### Negative

- **Netting loses per-position structure.** A bug that strands one
  leg of a pair surfaces as a per-symbol residual, indistinguishable
  from a bug in a different position on the same symbol. The
  mitigation is that the strategy's own per-pair state
  (`PairsStrategy._pairs`) is the authoritative structural view; the
  reconciler is the exchange-side sanity check. ADR-004 § Decision 1
  already commits to "detect + alert only", and the detect is
  intentionally shallow.
- **Sign flips re-alert.** A position partially closing can flip
  the net side (LONG → SHORT) and produce a new alert on the new
  sign. This is correct behaviour, not a regression; the old
  behaviour would have produced both `MISSING_ON_EXCHANGE LONG` and
  `MISSING_ON_EXCHANGE SHORT` for the same residual, which was
  worse.
- **The dedup key changes shape** from `(type, symbol, side)` —
  which used to mean "per-(symbol, side) alert" — to
  `(type, symbol, net_side)` — which now means "per-symbol,
  per-net-direction alert". The cooldown at
  `PositionReconcilerConfig.alert_cooldown_sec` still applies, but
  the unit of cooldown is now per-symbol-per-direction, not
  per-(symbol, side). For the operator this is a wash: a sustained
  drift still re-alerts when the cooldown expires; transient drift
  still gets one alert.

### Operational

- The change is small (~30 LOC in the engine; ~5 LOC in the job
  alert formatter; ~80 LOC in the test file). No config change.
- The `PositionReconcilerConfig` schema is unchanged.
- Existing alerts in flight (the `_last_alert_ts` cache) are keyed
  by `(type, symbol, side)`. After the deploy, the first tick will
  alert freshly under the new (net-side) keys; the cooldown window
  will reset. This is a one-time noise bump on deploy, not a
  regression.

## Alternatives Considered

### A — Side-by-side comparison (status quo)

Rejected. Produces the four false-positive discrepancies the operator
saw; produces two false-positive lines for any asymmetric partial
fill on a multi-leg close; produces an alert for every offsetting
pair the strategy opens, drowning the real drift cases in noise.

### B — Optional `net_by_symbol: bool` config, default `True`

Considered. The case for it: a future multi-strategy portfolio with
independent per-symbol exposures (e.g. a trend strategy that runs
alongside the pair strategy) might want side-by-side for the trend
positions while netting for the pair positions. The case against:
the trend strategy would still need its own reconciler pass, or a
config that switches behaviour per-tick (which is worse than
status quo because the operator can't tell which mode a given alert
came from). Deferred to a future audit if the multi-strategy use
case materialises.

### C — Netting at the position-manager read path instead of the engine

Rejected. The position manager is the state, not the policy. Pushing
the netting decision into the position manager would change what
`get_all_active_positions` returns, which would surprise every
caller (PnL calculation, Telegram status, risk manager, etc.). The
engine is the right place: it is the boundary that interprets the
state for a specific question ("do DB and exchange agree?").

### D — A separate "structural audit" job that surfaces the
side-by-side view alongside the netting view

Out of scope. The PairsStrategy already owns the per-pair structural
view (`PairsStrategy._pairs`); a per-symbol structural view is
trivially derivable from the strategy's own state. A future
diagnostic dashboard could render the structural view from the
strategy; the reconciler's job stays simple.
