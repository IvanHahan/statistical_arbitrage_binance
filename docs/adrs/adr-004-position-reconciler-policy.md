# ADR-004: Position Reconciler Policy — Detect + Alert Only, Read via PositionManager

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-11 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — |
| **Superseded by** | — |

---

## Context

The system tracks open positions in two places: PostgreSQL (source of
truth, written by `PositionManager` on every `OPEN` / `CLOSE` lifecycle
event) and Binance Futures (live exchange state, queried via the REST
API). These two views can drift silently. Concrete failure modes that
already worry us:

- A `CLOSE` order that fills on Binance but fails to reach the DB
  (Redis publish lost, DB write error swallowed, process crash
  between exchange ack and `close_position`).
- A partial fill on a multi-leg order that the execution engine does
  not reconcile back to the per-leg DB row.
- An operator who opens or closes a position manually on the Binance UI
  without telling the bot.
- A strategy bug that strands a leg of a multi-leg pair (e.g. one
  side closed, the other left open).

The rest of the system cannot detect any of these. `PortfolioManager`
aggregates PnL and soaks up the divergence, making it invisible. We
need a scheduled job that compares the two views and tells the
operator when they disagree. This ADR documents two binding decisions
about that job: what it does about the disagreement, and where it
reads the DB state from.

## Decision

### 1. Detect and alert only. No auto-correction.

The reconciler is **read-only** on both sides. It compares the DB
position set against the Binance position set, produces a
`ReconciliationReport`, emits Prometheus metrics, and (at most) sends
a Telegram alert. It does not:

- Write to the DB to "fix" a missing or extra row.
- Place an order to close an orphan position on Binance.
- Mutate the `PositionManager` cache.
- Emit any stream event that another component would react to.

All remediation is an explicit operator action through the existing
`TradeManager.close_position()` path, a manual Binance UI operation, or
a deliberate one-off script. The operator remains in the loop.

### 2. Read positions from `BasePositionManager`, not `PortfolioManager`.

The reconciler's data source on the DB side is
`BasePositionManager.get_all_active_positions()` (i.e.
`HybridPositionManager` → `PositionCRUD` → PostgreSQL). It does **not**
go through `PortfolioManager`, even though `PortfolioManager` exposes
a `get_all_active_positions()` method that would have worked.

The reasons are:

- `PortfolioManager.get_all_active_positions()` ultimately delegates
  to the same `PositionManager` method, but `PortfolioManager` is a
  PnL/stats aggregator that also calls `BinanceClient.account_info()`
  on every invocation. Routing the reconciler through it would double
  the Binance API weight on every reconciliation tick and tightly
  couple the reconciler to a stats surface that is irrelevant to
  reconciliation.
- The reconciler should depend on the **smallest possible** contract
  that gives it DB state. `BasePositionManager` is that contract.
- Keeping the read path direct makes the reconciler's behaviour
  trivially auditable from the code: it touches the DB and the
  exchange, and nothing else.

## Rationale

### Why detect-only

- **Bugs in the reconciler must not lose money.** A reconciler that
  auto-closes an "orphan" it misidentified, or that writes a fake
  `OPEN` row into the DB to match a stale Binance view, can cause
  real financial loss. Detect + alert caps the blast radius at "a
  false alarm in Telegram".
- **The failure mode we are guarding against is silent divergence.**
  Auto-correction without operator review would be exactly the kind
  of silent, automated mutation that produced the divergence in the
  first place. The operator's job is to look at the discrepancy and
  decide — that is the value the reconciler provides.
- **Alert-only is testable and reversible.** Every reconciliation tick
  produces a deterministic report from pure inputs. We can unit-test
  the engine without mocks of side-effecting code. If a discrepancy
  report is wrong, the operator just ignores it; if an
  auto-correction is wrong, we have already moved money.
- **Counter-argument considered:** "an automatic force-close on
  orphans would prevent overnight exposure from manual exchange
  trades." Rejected: we are not in the business of policing manual
  exchange activity from the bot. If the operator wants the bot to
  own all positions, the answer is operational discipline (no manual
  exchange trades), not auto-correction by the reconciler.

### Why direct `BasePositionManager`

- **Separation of concerns.** `PortfolioManager` is for PnL/portfolio
  reporting. `PositionManager` is the source of truth. The
  reconciler is closer to the latter than the former.
- **API weight.** `BinanceClient.account_info()` is weight 5. A
  reconciliation tick that goes through `PortfolioManager` would burn
  5 weight units per check on data the reconciler does not need.
- **Coupling.** If `PortfolioManager` later grows caching, retries,
  or PnL refresh logic, the reconciler would inherit all of it. The
  contract we want is "give me the current DB position set"; that is
  exactly what `BasePositionManager.get_all_active_positions()`
  promises.

## Scope

In scope of this ADR:

- The detect-only policy for the reconciler.
- The direct `BasePositionManager` injection for the reconciler job.
- The detect-only policy is also the default for any future
  position-state check (e.g. margin usage, isolated wallet balance).
  Any change to auto-correct on the reconciler requires a new ADR
  that supersedes this one.

Out of scope of this ADR (future ADRs may cover):

- Auto-correction of detected discrepancies (explicitly rejected
  here; needs a new ADR with much stronger evidence of reliability
  before being reconsidered).
- Hedge-mode support.
- Per-symbol `LOT_SIZE.step_size` lookup.
- Skip-recently-closed filter to avoid race-with-close false
  positives.

## Alternatives Considered

| Approach | Why Not Chosen |
|---|---|
| **Auto-correct from Binance as source of truth** | Closes "orphans" that may be intentional manual exchange positions. Also makes the reconciler responsible for financial decisions. If the reconciler is wrong, money is lost before the operator can intervene. |
| **Auto-correct from DB as source of truth** | Even worse: would place orders on Binance to "match" DB state, turning the reconciler into an execution engine. |
| **Detect + alert via a single Telegram message per run, with no cooldown** | Telegram spam during sustained divergence (e.g. an extended Binance outage). Mitigation: cooldown per `(type, symbol, side)` signature. |
| **Read positions via `PortfolioManager`** | Doubles the Binance API weight per tick; couples reconciler to a stats aggregator; obscures the read path. |
| **Read positions directly from `PositionCRUD` (bypass the manager entirely)** | Bypasses the in-memory cache and the `BasePositionManager` contract. Less idiomatic and harder to test (would have to mock the CRUD class instead of the manager). |
| **Reconciliation on every Binance user-data WebSocket event** | Real-time but high coupling to WS event ordering, partial fills, and transient state. The 5-minute tick is a much simpler SLO. |

## Consequences

### Positive

- The reconciler is a pure-function engine + a thin I/O shell. It is
  trivially testable and auditable.
- A bug in the reconciler is contained — the worst it can do is
  send a false Telegram alert or emit a wrong metric.
- The reconciler does not affect the trade hot path. It cannot race
  with `OPEN` / `CLOSE` signal processing in a way that loses money.
- The 5-minute cadence keeps API weight budgeted (one
  `futures_account` call per tick, weight 5).

### Negative / Risks

- **Operator must act on alerts.** The system is useless if the
  operator ignores a Telegram alert at 3am. Mitigation: alerts are
  deduplicated by signature and contain a clear `(symbol, side, type,
  db_qty, exchange_qty)` payload, so the operator can decide quickly.
- **Transient false positives during in-flight closes.** A `CLOSE`
  signal mid-execution may leave a brief residual `position_amt` on
  Binance that does not match the DB. The 0.1% quantity tolerance +
  step-size floor should swallow these; if not, a
  "skip recently-closed positions" filter will be added as a
  follow-up (see HANDOFF.md Risks).
- **Testnet dust on first deploy.** The default tolerance is
  generous but not infinite. If a testnet account has many tiny
  leftover positions from other tools, the first run may flag them.
  Mitigation: `position_reconciler.enabled: false` in the dev
  config, or relax the tolerance.
- **Detect-only is a deliberate dead end for some operators.** If a
  user wants the bot to "self-heal" the position set, this ADR
  blocks that path. They must accept the detect-only contract or
  write a new ADR to supersede it.

## References

- `src/position_reconciler/` (TRACKER T-018) — implementation target
- `src/position_manager/hybrid.py` — source of truth on the DB side
- `src/portfolio_manager.py` — what we deliberately bypass
- `src/infra/exchange/binance_client.py` — `account_info()` and
  `get_position_info()` contracts
- `docs/DESIGN.md` § 13.5 Position Reconciler — implementation spec
- `docs/TRACKER.md` T-018 — task breakdown
- `docs/HANDOFF.md` — Risks & Unknowns entries for the deploy
  caveats above
