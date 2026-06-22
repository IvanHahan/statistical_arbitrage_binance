# ADR-015: Dry-run mode (env-var-bound, live data, no orders, no persistence)

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-22 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — |
| **Superseded by** | — |

---

## Context

The operator wants to run the app against **Binance Live** for market data,
account info, and position information, but **never place real orders,
never change leverage / margin, and never persist position state**. The
use case is end-to-end testing of the signal flow — strategy generates
`Signal` → risk manager publishes `FORCE_CLOSE` on SL/TP/timeout → trade
manager processes the signal → position manager syncs the lifecycle —
against real market conditions, without committing capital.

Today the operator has only two execution modes (see
`src/execution/__init__.py:9` `create_execution_engine`):

- `execution_mode="paper"` (`src/execution/paper.py`) — simulates fills
  locally using signal prices with random slippage. No exchange
  connection, no account info, no position information, no live order
  book. Useful for backtesting and unit-test-like behaviour, but the
  fills are at the signal's expected price, not at the live bookTicker
  at execution time. The operator cannot see if the live book would
  have absorbed the order at a sensible price.
- `execution_mode="exchange"` with `dry_run=False` (current default;
  `src/execution/exchange.py`) — places real orders on the exchange
  via `BinanceClient`. Real money, real leverage changes, real
  position persistence to the local DB. The only way to see the live
  order book behaviour end-to-end.

Neither mode covers the "live data, no orders" use case. The operator
who wants to validate the full signal flow against Binance Live before
deploying has to choose between (a) a paper simulation that does not
exercise the live book or (b) a real-live container that places real
orders. There is no safe middle ground.

The fix is a `dry_run: bool` flag on `ExecutionConfig` that binds from
the `EXECUTION__DRY_RUN` env var. The flag is **startup-only** — there
is no runtime mutation path, no Telegram toggle, no dispatcher. The
operator changes the mode by editing the env file and restarting the
container. This mirrors `MODE` (per ADR-011 / ADR-012), which is also
startup-only: the operator's earlier review of the runtime-toggle
proposal concluded that the added dispatcher + Telegram UI surface is
not worth the complexity for a flag the operator flips occasionally.
Container restart is a small cost.

The execution engine is the order-placement boundary; the position
manager is the persistence boundary. The risk manager stays armed. No
runtime mutation; the flag is read once at process start.

This is the "test on live safely" mode the operator asked for.

---

## Decision

### D1 — A single `dry_run: bool` field on `ExecutionConfig`, orthogonal to `execution_mode`, bound from `EXECUTION__DRY_RUN` env var (startup-only, no runtime mutation)

`src/execution/base.py` gains:

```python
class ExecutionConfig(BaseModel):
    execution_mode: Literal["paper", "exchange"] = "exchange"
    dry_run: bool = False
    # ... existing fields ...
```

`dry_run` is a regular field on `ExecutionConfig` with default `False`
(real-live). It binds from the `EXECUTION__DRY_RUN` env var (via the
existing `env_nested_delimiter = "__"` on `Settings`) or from
`execution: {dry_run: true}` in the YAML — same binding mechanism as
the rest of `Settings`.

**The field is startup-only and immutable at runtime.** There is no
`set_dry_run` setter on any component, no `Runner.set_dry_run`
dispatcher, no Telegram UI, no flip-ON guard, no `get_metrics`
exposition. To change dry-run, the operator edits the env file and
restarts the container. This mirrors the `MODE` field (ADR-011 § D2 /
ADR-012): same no-runtime-switch invariant, same env-var binding
mechanism, same one-image-two-env-files deploy model. The earlier
runtime-toggle proposal was rejected because (a) it required a new
`Runner.set_dry_run` dispatcher + a Telegram UI + a flip-ON guard
(surface area that was not justified for a flag the operator flips
occasionally) and (b) the operator's "I would not want to restart the
container every time" concern was overridden by the desire to keep the
dry-run state structurally immutable (no in-process state to forget,
no flip-ON footgun, no `[🧪 DRY]` badge to maintain).

Valid combinations:

| `execution_mode` | `dry_run` | Behaviour                                                |
|------------------|-----------|----------------------------------------------------------|
| `paper`          | `false`   | Self-contained simulation (current `paper` default)     |
| `paper`          | `true`    | Self-contained simulation with `[DRY-RUN]` log markers  |
| `exchange`       | `false`   | Real-live, real orders (current `exchange` default)     |
| `exchange`       | `true`    | **The new "live data, no orders" mode**                 |

The four combinations are the natural product of the two orthogonal
flags. The new mode is `exchange + dry_run=true`: the binance client
talks to the live exchange for market data, account info, and
position information, but the execution engine stubs
`place_order` / `set_leverage` / `set_margin_type` / `_poll_order_status`
and the position manager stubs `position_crud.create` /
`position_crud.update_pnl` / `_store_pnl_in_redis` /
`_cleanup_redis_pnl`.

The alternatives are: a third `execution_mode` value (does not
compose with `paper`; over-engineered for a single new mode), a
sub-flag on `BinanceClient` (spreads the dry-run logic across the
infra layer; the execution engine is the natural order-placement
boundary), a per-component `dry_run` flag on the engine + manager
without config binding (no env-var surface for deploy-time
configuration), a Telegram UI toggle (rejected by the operator in
favour of the simpler env-var-only model), or a new `dry_run` env
var that replaces `MODE` (conflates two orthogonal concerns: which
exchange to talk to vs. whether to place orders). See the
"Alternatives Considered" section for the full rejection analysis.

### D2 — Execution engine is the order-placement boundary; stub when `dry_run=True`

`src/execution/exchange.py` is the order-placement boundary. The
`ExchangeExecutionEngine._execute_leg` method (line 113) checks
`self.config.dry_run` at the top:

```python
async def _execute_leg(self, leg: TradeLeg, idx: int) -> Order:
    if self.config.dry_run:
        return await self._execute_leg_dry_run(leg, idx)
    # ... existing real path unchanged ...
```

`_execute_leg_dry_run` is a new private method that fabricates a
`FILLED` `Order` without touching the exchange:

- `order_id = f"DRYRUN-{uuid.uuid4().hex[:12]}"` — synthetic prefix
  so the operator can grep logs and metrics for dry-run fills.
- `status = "FILLED"`, `filled_qty = order.qty` (post-calibration),
  `commission = order.qty * fill_price * 0.0004` (matches the paper
  engine's commission model).
- `avg_price = leg.price` (the signal's expected price), or a
  `bookTicker` pull via `self.client.fetch_order_book(symbol=leg.symbol,
  limit=1)` for fill realism — the operator gets the live best-bid /
  best-ask at execution time, with `leg.price` as a fallback if the
  call fails. This is the "more realistic than paper" property: a
  dry-run fill at the live bookTicker matches what the real engine
  would have gotten on a marketable order.
- `latency_ms = random.randint(1, 50)` (matches the paper engine's
  latency model).

Loud `logger.info(f"[DRY-RUN] Would have placed {leg.side} {order.qty}
{leg.symbol} @ {avg_price}")` on every stubbed fill, plus a
`dry_run_simulated_orders{side=leg.side, symbol=leg.symbol}`
Prometheus counter increment (gated on `dry_run=True` only; live mode
never increments). The counter is exposed via the existing `/metrics`
endpoint (no endpoint change).

A loud startup banner is logged once at `__init__` time so the
operator sees the dry-run state immediately in the container logs:

```python
if self.config.dry_run:
    logger.warning(
        "DRY-RUN MODE IS ACTIVE (EXECUTION__DRY_RUN=true). "
        "Orders will be simulated, not placed. "
        "Positions will be in memory only. "
        "To disable, set EXECUTION__DRY_RUN=false and restart."
    )
```

`ExchangeExecutionEngine._rollback` (line 180) short-circuits on
`dry_run=True`: no real orders to reverse, just a `logger.warning("…
[DRY-RUN] Rollback is a no-op …")` so the operator sees the rollback
attempt in the logs.

`PaperExecutionEngine` is **unaffected** by the flag. The dry-run
markers come from the engine-level check, not the paper-specific
path; a paper container with `dry_run=True` just adds `[DRY-RUN]`
log markers to the simulated fills. The pre-flight grep
`rg "dry_run" src/execution/paper.py` returns 0 matches; the
regression is pinned by `tests/unit/test_exchange_dry_run.py::test_paper_engine_unaffected`.

**No `set_dry_run` setter on the engine.** With the env-var-only
model, the value is fixed at construction time (it is read from
`self.config.dry_run`, which is bound from the env at startup). The
engine has no `set_dry_run` method. Mutating the field at runtime
would require editing the config object directly, which the
static-guard test pins as forbidden.

### D3 — Position manager is the persistence boundary; shadow mode when `dry_run=True`

`src/position_manager/hybrid.py` is the persistence boundary. The
`HybridPositionManager.__init__` (line 26) gains a new
`dry_run: bool = False` kwarg, stored as `self.dry_run`. The runner
threads the value from `config.execution.dry_run` through
`init_position_manager(..., dry_run=...)` at construction time.

In `create_position` (line 162) the dry-run short-circuit is at the
top of the persistence section (after the in-memory `Position` is
built, before the `position = await self.position_crud.create(...)`
call):

```python
async def create_position(
    self, signal: Signal, execution_result: ExecutionResult,
) -> Optional[Position]:
    position = self._create_position_from_signal(signal, execution_result)
    if corrupt_legs(position):
        return None  # unchanged: defensive entry_price=0 guard
    for leg in position.legs:
        self._calculate_leg_pnl(leg, current_price=leg.entry_price)
    position.total_unrealized_pnl = sum(...)
    position.total_expected_pnl = sum(...)
    if self.dry_run:
        logger.info(
            f"[DRY-RUN] create_position would have persisted "
            f"position {position.id} to DB"
        )
    else:
        position = await self.position_crud.create(...)
    self._positions_cache[position.id] = position  # always cache
    if not self.dry_run:
        await self._store_pnl_in_redis(position)
    return position
```

The `positions:opened` event still publishes downstream in
`trade_manager.py::sync_position`; the strategy's
`PairCloseListener` chain reacts as if a real position opened. This
preserves the end-to-end signal flow: the strategy sees the
would-have-opened lifecycle, the risk manager reads the shadow
position from `self._positions_cache` and computes PnL against the
live bookTicker, the FORCE_CLOSE flow runs through the stub
execution engine and the stub position manager. The operator sees
the full would-have-been flow in Grafana (via the
`dry_run_simulated_orders` counter + the in-memory position logs).

`close_position` (line 251) has a symmetric short-circuit: skip
`position_crud.update_pnl` + `position_crud.close_position` +
`_cleanup_redis_pnl`, return the closed in-memory `Position`, let
`trade_manager.py::sync_position` publish `positions:closed` as
normal.

`_store_pnl_in_redis` (line 57) and `_cleanup_redis_pnl` (line 140)
short-circuit at the top with `if self.dry_run: return` — no Redis
writes during dry-run.

`update_active_positions_by_symbol` is **unchanged** (read-only
w.r.t. DB / Redis; the dry-run flag is irrelevant). The risk
manager's tick handler still updates the in-memory PnL on every
bookTicker update, the shadow position's unrealized PnL tracks the
live book, and the FORCE_CLOSE PnL is computed against the real
bookTicker (not a signal-time price). The "would-have-fired"
SL/TP/timeout logs are real numbers against real prices.

`InMemoryPositionManager` (`src/position_manager/in_memory.py`) gets
the same `dry_run: bool = False` constructor arg for API parity. The
in-memory manager is already mostly shadow (no DB / Redis writes),
so the constructor arg is purely a symmetry point — the runner
threads the same value to both managers.

`init_position_manager` (in `src/position_manager/__init__.py`)
threads the new kwarg through.

**No `set_dry_run` setter on the manager.** Same reason as D2: the
value is fixed at construction time. Mutating the field at runtime
would require editing `self.dry_run` directly, which the static-guard
test pins as forbidden.

### D4 — `PositionReconcilerJob` skips alert publishing on `dry_run=True`; reads the flag once at construction

`src/position_reconciler/job.py` shares the same persistence-boundary
concern: in dry-run, the exchange-vs-local-DB diff is always empty
(the local DB has no real positions, and the dry-run stub never
opens real positions on the exchange), so the alerts would be
false-positive noise. The reconciler's `__init__` gains a new
`dry_run: bool = False` kwarg, stored as `self.dry_run`. The runner
threads the value from `config.execution.dry_run` at construction
time.

The reconciler reads `self.dry_run` at the top of the
alert-publishing section and short-circuits when True:

```python
if self.dry_run:
    logger.debug(
        "PositionReconcilerJob: dry-run mode; "
        "skipping alert publishing."
    )
    return
```

The `account_info` + `futures_position_information` calls are still
made (for metrics visibility — the operator wants to see the
exchange-side snapshot in `/metrics` even during dry-run), but the
diff-vs-DB check is skipped (or runs and produces an empty diff
that is silently dropped). The reconciler's periodic cadence is
unchanged.

**No `set_dry_run` setter on the reconciler.** Same reason as D2 +
D3: the value is fixed at construction time. Mutating the field at
runtime would require editing `self.dry_run` directly, which the
static-guard test pins as forbidden.

### D5 — Dry-run is startup-only; no runtime mutation; no Telegram UI; container restart to change

The earlier D4 (in the pre-pivot draft) proposed a `Runner.set_dry_run`
dispatcher + a flip-ON guard + a Telegram UI. The pivot to
env-var-only (per the operator's request: "I want dry run to be
configured via env var, no need for toggle in telegram") drops all
of that. The new D5 is the no-runtime-mutation rule.

The new field is structurally immutable at runtime:

- **No `set_dry_run` method on any component** — the engine, the
  position manager, the in-memory position manager, and the position
  reconciler all read the value at construction time and never
  expose a setter.
- **No `Runner.set_dry_run` dispatcher** — the runner is not a
  mutation site; the operator cannot trigger an in-process flip.
- **No flip-ON guard** — the guard was needed only because the
  dispatcher could flip the flag at runtime while real positions
  were open in the DB. With no dispatcher, the guard is moot: the
  operator who wants to enter dry-run mid-trade must close all
  open positions and restart the container (or run dry-run in a
  separate `app-testnet` container with `EXECUTION__DRY_RUN=true`
  and no real positions).
- **No Telegram UI** — no `🧪 Dry-Run` row in the main keyboard, no
  `🧪 DRY` header badge, no submenu, no two-tap confirm flow, no
  `/dry_run on|off|status` slash command, no `handle_dry_run` slash
  handler, no `_handle_dry_run_toggle_callback` /
  `_handle_dry_run_confirm_callback` / `_handle_dry_run_cancel_callback`
  handlers, no `get_dry_run_keyboard` /
  `get_dry_run_confirm_keyboard` builders, no `BTN_DRY_RUN` constant.
  The keyboard module is unchanged.
- **No `Runner.get_metrics` change for dry-run** — the method
  (if it exists) does not gain a `dry_run` field. The
  `dry_run_simulated_orders` Prometheus counter is the only
  operator-visible surface (besides the startup banner + the
  per-fill `[DRY-RUN]` log line + the env file itself).
- **No status display line for dry-run** — the
  `handle_status_*_button` functions in `src/telegram_bot/handlers.py`
  are unchanged.

The benefits of the simpler design:

- No new dispatcher, no new Telegram UI surface, no new state
  mutation path, no flip-ON footgun, no `[🧪 DRY]` badge to
  maintain. The startup-only invariant is structural: with no
  setter anywhere, no one can mutate the field at runtime.
- The `MODE` env var pattern (ADR-011 § D2 / ADR-012) is
  preserved unchanged: `dry_run` is a sibling of `MODE` in the
  one-image-two-env-files model. The operator edits one env file
  per container and restarts.
- The new `dry_run_simulated_orders` Prometheus counter +
  the startup banner + the per-fill `[DRY-RUN]` log line are
  the operator's visibility surface. The counter shows in
  Grafana how many "would-have-been-placed" orders were processed
  during the dry-run window; the startup banner is loud in the
  container logs; the per-fill log line is grep-able.

The cost:

- The operator who wants to flip dry-run must restart the
  container. The earlier runtime-toggle proposal aimed to avoid
  this; the operator's pivot decided the restart cost is
  acceptable because (a) dry-run is not a frequently-changed
  flag (the operator uses it to test new code paths before going
  live) and (b) the simpler structural model (no setter, no
  dispatcher, no Telegram UI) is worth more than the runtime
  convenience. The trade-off is documented in HANDOFF §
  Risks & Unknowns.

The static-guard test
`tests/unit/test_runner_no_runtime_dry_run.py` (new) pins the
no-runtime-mutation invariant: the test greps `src/` for
`engine.config.dry_run =` / `manager.dry_run =` /
`runner.config.execution.dry_run =` patterns and for any
`set_dry_run(` method definitions or calls, and asserts zero
matches outside the config definition. The test mirrors
`tests/unit/test_runner_no_switch_mode.py` from ADR-011 / ADR-012.

---

## Consequences

**Pros:**

- The operator can run the full signal flow (strategy → risk
  manager → trade manager → position lifecycle) against Binance
  Live's market data, account info, and position information
  without committing capital. The "I want to test the wiring on
  live before I trust it with money" use case is covered.
- The dry-run fill is at the live bookTicker at execution time
  (with `leg.price` as a fallback if the call fails), so the
  operator sees the same price the real engine would have gotten
  on a marketable order. The fill realism is better than paper
  (which uses signal prices with random slippage).
- The risk manager stays armed: the operator sees the
  "would-have-fired" SL/TP/timeout logs against real bookTicker
  PnL, so the operator can validate the risk logic end-to-end
  before committing capital. Silencing the risk manager would
  hide regressions in the SL/TP/timeout logic.
- The shadow position manager keeps the lifecycle events
  publishing, so the `PairCloseListener` chain in `PairsStrategy`
  works as if real positions were opening. The operator sees the
  full would-have-been lifecycle in the strategy's in-memory
  position cache.
- The env-var-only model composes cleanly with the existing
  `MODE` env var: same one-image-two-env-files deploy model
  (per ADR-012), same `Settings.env_nested_delimiter` binding
  mechanism, same startup-only invariant. The operator edits
  `EXECUTION__DRY_RUN=true` in `.env.testnet` or `.env.live` and
  restarts the container. No new dispatcher, no new Telegram
  UI, no new runtime state.
- The orthogonal `dry_run: bool` flag composes with the existing
  `execution_mode` enum: paper + dry-run is a self-contained
  simulation with `[DRY-RUN]` markers (a "rehearsal" mode for the
  operator who wants the audit trail even in paper), exchange +
  no-dry-run is the current real-live default (regression), and
  exchange + dry-run is the new mode.
- The startup banner is loud in the container logs, so the
  operator sees the dry-run state immediately on container
  start. The per-fill `[DRY-RUN]` log line is grep-able. The
  `dry_run_simulated_orders` Prometheus counter shows in
  Grafana. The combination of the three surfaces gives the
  operator the same confidence the earlier `[🧪 DRY]` badge
  provided, without the Telegram UI surface.
- No DB migration, no new column, no new Redis stream, no new
  env var (reuses `EXECUTION__DRY_RUN`), no new module under
  `src/`, no new `set_dry_run` setter anywhere. The change is
  contained: a new field on `ExecutionConfig`, a short-circuit
  in the execution engine, a short-circuit in the position
  manager, a short-circuit in the position reconciler, a startup
  banner in the engine, and a new Prometheus counter.

**Cons:**

- The new `dry_run` field is a startup-only env-var-bound flag.
  The operator who wants to flip dry-run must restart the
  container. The earlier runtime-toggle proposal aimed to avoid
  this; the operator's pivot decided the restart cost is
  acceptable (dry-run is not a frequently-changed flag). The
  trade-off is documented in HANDOFF § Risks & Unknowns.
- The flip-ON guard from the earlier D4 is gone. The operator
  who restarts a container with `EXECUTION__DRY_RUN=true` while
  real positions are open in the DB will see the
  `positions:closed` events fire normally for the in-memory
  shadow positions but will not have any in-process
  protection. The mitigation: the operator who wants to test
  dry-run logic while positions are open can use a separate
  testnet container (`app-testnet` with `EXECUTION__DRY_RUN=true`
  and no real positions). The startup banner is loud enough
  that the operator will see the warning in the container logs
  before any order would have been placed.
- The shadow position manager's in-memory cache grows with the
  number of dry-run opens. Mitigation: cap at the strategy's
  `max_positions` (already a config field) and drop the oldest
  shadow position on overflow. The cost: ~1 shadow position per
  `max_positions` worth of memory (a few KB); the trade-off is
  acceptable for a per-container shadow state.
- The `PositionReconcilerJob` still calls `account_info` and
  `futures_position_information` even in dry-run (for metrics
  visibility). This consumes Binance API weight (5 weight for
  `futures_account` + 5 for `futures_position_information` per
  call) even when the alerts are dropped. Mitigation: the
  reconciler's `interval_sec` is already configurable; the
  operator who wants to save API weight can pause the job via
  `Runner.pause_strategy("reconciler")` (out of scope for
  T-039).
- The `dry_run` field is not visible in the Telegram status
  display. The operator who wants to confirm the current dry-run
  state from a Telegram client must check the env file or the
  container logs. Mitigation: the `/metrics` endpoint exposes
  the `dry_run_simulated_orders` counter, which is non-zero
  only in dry-run; the operator can verify via Grafana. The
  trade-off is acceptable for an env-var-bound field (the
  operator edits the env file and restarts; the env file is the
  source of truth).

---

## Alternatives Considered

**A1 — A third `execution_mode` value (`Literal["paper", "exchange",
"dry_run"]`) + a new `DryRunExecutionEngine` class.** Rejected: the
three modes don't compose (what is "paper + dry-run"? — it's a
self-contained simulation, but that's already `paper`); adding a
new execution-engine class duplicates the `BaseExecutionEngine`
hierarchy for a single new mode; the existing `Literal["paper",
"exchange"]` callers would need to be updated. The orthogonal
`dry_run: bool` flag is the simpler model.

**A2 — A `dry_run` flag on every `BinanceClient` method
(`place_order` / `set_leverage` / `set_margin_type` /
`fetch_order`).** Rejected: spreads the dry-run logic across the
infra layer; the execution engine is the natural
order-placement boundary; the position manager is the natural
persistence boundary; concentrating the short-circuits in two
existing classes is the smaller, more testable change.

**A3 — Gate the strategy, not the execution engine (i.e. have
`PairsStrategy` check `dry_run` and skip publishing signals).**
Rejected: the dry-run mode is a property of the *execution*, not
the *strategy*. The strategy generates signals based on the
market data (the dry-run *uses* the live bookTicker); the
execution engine decides whether to act on them. Gating at the
strategy would mean the risk manager never sees a FORCE_CLOSE
flow against real bookTicker PnL, which loses the "would-have-fired"
alert surface the operator wants.

**A4 — Skip the position manager stub and just gate at the
execution engine.** Rejected: the strategies never see the
lifecycle events, the `PairCloseListener` chain breaks, the
operator loses end-to-end visibility. The shadow mode is the
smaller, more testable change that preserves the lifecycle.

**A5 — Silently let the risk manager work in dry-run but not
publish `FORCE_CLOSE` signals.** Rejected: the operator wants
to see the "would-have-fired" SL/TP/timeout logs; silencing
the risk manager would hide regressions in the SL/TP/timeout
logic.

**A6 — Silently let the `PositionReconcilerJob` work in dry-run
and publish false-positive alerts.** Rejected: the diff is
always empty during dry-run (the local DB has no real positions,
and the exchange has no real positions from the dry-run stub),
so the alerts would be noise. The reconciler skips alert
publishing on `dry_run=True` (D4) but still calls `account_info`
+ `futures_position_information` for metrics visibility.

**A7 — Runtime toggle via Telegram (the pre-pivot proposal:
`Runner.set_dry_run` dispatcher + flip-ON guard + Telegram UI +
`/dry_run on|off|status` slash command + `🧪 Dry-Run` button +
`🧪 DRY` header badge + two-tap confirm flow).** Rejected by
the operator in favour of the simpler env-var-only model
(D5): the dispatcher + flip-ON guard + Telegram UI surface is
not justified for a flag the operator flips occasionally; the
operator decided the container-restart cost is acceptable
because dry-run is not a frequently-changed flag, and the
structurally-immutable design (no setter, no dispatcher, no
Telegram UI) is worth more than the runtime convenience. The
env-var-only model mirrors the `MODE` env var pattern (ADR-011
§ D2 / ADR-012) and reuses the same one-image-two-env-files
deploy surface. The static-guard test
`tests/unit/test_runner_no_runtime_dry_run.py` pins the
no-runtime-mutation invariant (mirrors
`tests/unit/test_runner_no_switch_mode.py` from ADR-011 /
ADR-012).

**A8 — Make `dry_run` a new env var that replaces `MODE` (e.g.
`MODE=dry_run`).** Rejected: conflates two orthogonal concerns
(which exchange to talk to vs. whether to place orders) and
breaks the one-image-two-env-files model from ADR-012. The
`dry_run` flag is orthogonal to `execution_mode` and binds from
`EXECUTION__DRY_RUN` independently of `MODE`.

**A9 — Persist `dry_run` to the DB so it survives process
restarts.** Rejected (out of scope): the field is
env-var-bound and is the source of truth; the operator edits
the env file to change it. DB-persistence would add a second
source of truth and is not needed (the env file is the
deploy-time configuration).

**A10 — Add per-strategy dry-run (a `dry_run` field on individual
strategies, or a per-strategy flag in the strategies keyboard).**
Rejected (out of scope per the operator's review): doubles the
dispatcher surface, breaks the "global flag" symmetry with the
`MODE` env var; the operator asked for a single global toggle.
Per-strategy would need a new ADR that supersedes ADR-015 D1.

---

## Compliance

- **AGENTS.md anti-pattern block** gains 2 new rules: (a) "Don't
  try to mutate `dry_run` at runtime from any caller (the
  Telegram bot, the strategies, the position manager, the
  position reconciler, the runner). The field is
  env-var-bound and immutable at runtime per ADR-015 D1 + D5;
  the only way to change dry-run is to edit the env file and
  restart the container. Re-introducing runtime mutation
  requires a new ADR that supersedes ADR-015 D1 + D5." (b)
  "Per-strategy dry-run (a `dry_run` field on individual
  strategies, or a per-strategy flag in the strategies
  keyboard). The `dry_run` flag is global by design per
  ADR-015 D1 — it composes with the `MODE` env var (a single
  global) and binds from `EXECUTION__DRY_RUN`. Per-strategy
  dry-run would need a new ADR that supersedes ADR-015 D1."
- **ADR-008 D2** preserved: no new scheduled work in T-039; the
  `Scheduler.pause_job` / `Scheduler.resume_job` are unchanged.
- **ADR-009 D1/D2/D3** preserved: `PairDiscoveryJob` is not
  modified; the strategy remains the sole writer to
  `discovered_pairs`; the bot is a pure publisher (for pair
  invalidation).
- **ADR-011 § D2 + ADR-012** preserved: no runtime `MODE` switch.
  `MODE` is still startup-only; the new `dry_run` flag is also
  startup-only and binds from `EXECUTION__DRY_RUN`. The same
  no-runtime-switch invariant applies. The static-guard test
  `tests/unit/test_runner_no_runtime_dry_run.py` mirrors
  `tests/unit/test_runner_no_switch_mode.py` (both pin the
  no-runtime-mutation invariant for their respective fields).
- **ADR-013 D3** preserved: the Telegram bot is a pure publisher
  for pair invalidation. The new dry-run field has no Telegram
  UI surface (D5).
- **ADR-014 D1/D3** preserved: the runner is the single dispatcher
  for runtime state changes (the `pause_level` dispatcher). The
  new `dry_run` field is not a runtime-state-change field; it is
  an env-var-bound startup-only field. The two are independent
  design surfaces.
- **No new runtime mutation path** for `dry_run`: the field on
  `ExecutionConfig` is bound from `EXECUTION__DRY_RUN` at startup
  and is read by the engine, the position manager, the in-memory
  position manager, and the position reconciler. None of these
  components expose a `set_dry_run` setter. The runner does not
  expose a `Runner.set_dry_run` dispatcher. The Telegram bot
  does not expose a `🧪 Dry-Run` button or a `/dry_run` slash
  command. The static-guard test
  `tests/unit/test_runner_no_runtime_dry_run.py` pins the
  invariant.
- **AGENTS.md repo layout**: the changes touch existing files
  (`src/execution/base.py` + `src/execution/exchange.py` +
  `src/position_manager/hybrid.py` + `src/position_manager/in_memory.py` +
  `src/position_manager/__init__.py` + `src/position_reconciler/job.py` +
  `src/runner.py` + `src/monitoring/metrics.py`); no new modules
  under `src/`. The new Prometheus counter
  `dry_run_simulated_orders` is added to the existing
  `src/monitoring/metrics.py`. The new tests live in 4 new files
  under `tests/unit/`. The new env-var line is added to
  `.env.testnet.template` + `.env.live.template`.

---

## References

- `src/execution/base.py` — `ExecutionConfig` (the new
  `dry_run` field; binds from `EXECUTION__DRY_RUN`).
- `src/execution/exchange.py` — `ExchangeExecutionEngine._execute_leg`
  + `_rollback` short-circuits (D2); the new `_execute_leg_dry_run`
  helper; the startup banner.
- `src/execution/paper.py` — unaffected; the pre-flight grep
  `rg "dry_run" src/execution/paper.py` returns 0 matches.
- `src/position_manager/hybrid.py` — `create_position` +
  `close_position` + `_store_pnl_in_redis` + `_cleanup_redis_pnl`
  short-circuits (D3); the new `dry_run` constructor arg.
- `src/position_manager/in_memory.py` — symmetric constructor
  arg for API parity.
- `src/position_manager/__init__.py` — `init_position_manager`
  threads the new `dry_run` kwarg through.
- `src/position_reconciler/job.py` — the skip-alerts-when-dry-run
  guard (D4); the new `dry_run` constructor arg.
- `src/runner.py` — `Runner._setup` threads the `dry_run` value
  to `init_position_manager` + `PositionReconcilerJob` at
  construction time. No `set_dry_run` dispatcher.
- `src/monitoring/metrics.py` — the new
  `dry_run_simulated_orders{side,symbol}` Prometheus counter.
- `.env.testnet.template` + `.env.live.template` — the new
  `EXECUTION__DRY_RUN=false` line + the comment block citing
  ADR-015 D1.
- `docs/adrs/adr-008-unified-scheduler.md` — Scheduler
  pause/resume (D2; no new scheduled work in T-039).
- `docs/adrs/adr-009-pair-discovery-decoupling.md` — Job is
  read-only; strategy is the sole writer to `discovered_pairs`
  (D1/D2/D3 preserved by T-039).
- `docs/adrs/adr-011-one-image-per-mode.md` — no runtime mode
  switch; `MODE` is still startup-only. The new `dry_run` flag
  is also startup-only and binds from `EXECUTION__DRY_RUN`. The
  same invariant applies (no runtime mutation, container restart
  to change).
- `docs/adrs/adr-012-one-image-two-env-files.md` — one image,
  two env files; the `dry_run` flag binds from
  `EXECUTION__DRY_RUN` in each per-mode env file. The
  per-mode env files can carry different `dry_run` values
  (e.g. `.env.testnet` with `EXECUTION__DRY_RUN=true` for safe
  local testing + `.env.live` with `EXECUTION__DRY_RUN=false`
  for real-live trading).
- `docs/adrs/adr-013-manual-pair-invalidation.md` — bot is a pure
  publisher; the new dry-run field has no Telegram UI surface
  (D5).
- `docs/adrs/adr-014-pause-levels.md` — runner-dispatcher
  precedent for runtime state changes (the `pause_level`
  dispatcher). The new `dry_run` field is not a runtime-state-change
  field; it is env-var-bound and immutable at runtime. The two
  are independent design surfaces.
- `docs/design.md` § 13.7 (new subsection) — documents the new
  `dry_run` flag, the execution-engine + position-manager +
  position-reconciler short-circuits, the no-runtime-mutation
  invariant, the startup banner + the per-fill log line + the
  Prometheus counter visibility surface, and the test strategy.
- `docs/scope.md` § "In Scope" — gains a "Dry-run mode for safe
  live testing" bullet.
- `docs/TRACKER.md` — new T-039 task entry (6 sub-tasks T-039a-f).
- `docs/HANDOFF.md` — T-039 in Active Task; decisions in Decisions
  Made; sub-task ledger in Changes Since Last Session.
