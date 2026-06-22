# todo.md

**Session Date:** 2026-06-22 (T-039 planning slice; this session; in-session pivot from Telegram-toggle to env-var-only)
**Time Budget:** T-039a planning slice (TRACKER + todo.md + ADR-015 + SCOPE + DESIGN + AGENTS + env templates only; no code; T-038 already merged to `main` at `6638f92`; the `feature/t-039-dry-run` branch is cut from `main` at `6638f92`).
**Session Goal:** T-039a (planning slice; this session). **T-039a shipped**: new TRACKER T-039 entry (env-var-only design; 6 sub-tasks T-039a-f; ~22 new unit tests across 4 new test files) + this `docs/todo.md` granular per-step plan + ADR-015 at `docs/adrs/adr-015-dry-run.md` (~600 LOC; 5 binding decisions D1-D5 + ≥10 alternatives considered + compliance + references). T-039 — [feature] Dry-run mode (env-var-bound, live data, no orders, no persistence) (ADR-015). New `dry_run: bool = False` field on `ExecutionConfig` (binds from `EXECUTION__DRY_RUN` env var or `execution: {dry_run: true}` in the YAML; **startup-only, no runtime mutation**). Composes with `execution_mode`: `exchange + dry_run=true` is the new "live data, no orders" mode; `exchange + dry_run=false` is the current real-live default; `paper + dry_run=true` is a self-contained simulation with `[DRY-RUN]` log markers; `paper + dry_run=false` is the current `paper` default. The execution engine is the order-placement boundary; the position manager is the persistence boundary; the risk manager stays armed. **No `Runner.set_dry_run` dispatcher; no `set_dry_run` setter on any component; no Telegram UI; no flip-ON guard** — the no-runtime-mutation invariant is structural and is pinned by `tests/unit/test_runner_no_runtime_dry_run.py` (mirrors `tests/unit/test_runner_no_switch_mode.py` from ADR-011 / ADR-012). The operator changes the mode by editing the env file and restarting the container (mirrors the `MODE` startup-only pattern from ADR-011 § D2 / ADR-012). The operator's visibility surface is the loud startup banner logged at engine `__init__` + the per-fill `[DRY-RUN]` log line + the `dry_run_simulated_orders{side,symbol}` Prometheus counter (exposed via `/metrics`; non-zero only in dry-run). **No DB migration; no new column; no new Redis stream; no new env var (reuses `EXECUTION__DRY_RUN`); no new module under `src/`**; **no per-strategy dry-run** (global only). Branch: `feature/t-039-dry-run` cut from `main` at `6638f92` (T-038 already merged). 6 sub-tasks T-039a-f; ~22 new unit tests planned across 4 new test files. **Design pivoted in-session**: the original D4 + D5 proposal was a runtime Telegram toggle (mirrors the T-038 pause-level dispatcher pattern) — `Runner.set_dry_run` dispatcher + flip-ON guard + `🧪 Dry-Run` row + `🧪 DRY` header badge + `/dry_run` slash command + ~55 new unit tests across 6 new test files; the operator's in-session review pivoted to the simpler env-var-only model.

---

## Active Tasks for This Session

### T-039 — [feature] Dry-run mode (env-var-bound, live data, no orders, no persistence) (ADR-015)

**From tracker.md:** full spec is in `docs/TRACKER.md` T-039 entry; ADR-015 binds the architectural decision (orthogonal `dry_run: bool` on `ExecutionConfig`; binds from `EXECUTION__DRY_RUN` env var; **startup-only, no runtime mutation**; execution engine = order-placement boundary; position manager = persistence boundary; `PositionReconcilerJob` skip-alerts-when-dry-run guard; no `Runner.set_dry_run` dispatcher; no `set_dry_run` setter on any component; no Telegram UI; no flip-ON guard; the no-runtime-mutation invariant is structural and is pinned by `tests/unit/test_runner_no_runtime_dry_run.py`). T-039a is the planning slice (this session: TRACKER + todo.md + ADR-015 + SCOPE + DESIGN + AGENTS + env templates; no code; the `feature/t-039-dry-run` branch is already cut from `main` at `6638f92`). T-039b/c/d/e/f are the code slices (5 total — was 7; dropped T-039d runner dispatcher + T-039f Telegram UI).

**Sub-task order (per ≤1-day-slice rule):**

#### T-039a (S1) — Planning + ADR-015 + docs + tracker + AGENTS.md + env templates

**Status: 🔵 in progress this session (planning slice; this TRACKER + todo.md + ADR-015 + SCOPE + DESIGN + AGENTS + env templates entry is the first deliverable).** Docs-only. No code changes in T-039a. The slice delivers the binding ADR + the operator-facing docs (SCOPE / DESIGN / TRACKER / HANDOFF / AGENTS) + the branch cut + the env-template update.

**Order within T-039a (each step is a small commit; T-039a is one cohesive docs commit):**

1. **Write ADR-015 at `docs/adrs/adr-015-dry-run.md`** (~600 LOC).
   - Frontmatter: `**Status:** Accepted (binding; methodology §14)`, `**Date:** 2026-06-22`, `**Deciders:** Dev + Operator (operator requested the env-var-only model in-session, pivoting from the original runtime-toggle proposal)`, `**Supersedes:** none`, `**Superseded by:** none`.
   - **Context:** the operator wants to run the app against **Binance Live** for market data, account info, and position information, but **never place real orders, never change leverage / margin, and never persist position state**. Today the only options are (a) `execution_mode=paper` (no real market data; fills are simulated at `leg.price` with random slippage) and (b) `execution_mode=exchange` with `dry_run=false` (real orders, real money). The operator needs a third option: live data, no orders, no persistence. The operator's review of the original runtime-toggle proposal (Telegram UI) pivoted to the simpler env-var-only model: "I want dry run to be configured via env var, no need for toggle in telegram." The env-var-only model mirrors the `MODE` env-var pattern from ADR-011 § D2 / ADR-012: startup-only field, no runtime mutation, no Telegram UI, no flip-ON guard. The container-restart cost is acceptable because dry-run is not a frequently-changed flag.
   - **Decision D1: Orthogonal `dry_run: bool = False` on `ExecutionConfig`, bound from `EXECUTION__DRY_RUN` env var (startup-only, no runtime mutation).** The new field is orthogonal to the existing `execution_mode: Literal["paper", "exchange"]` enum; it binds from `EXECUTION__DRY_RUN` env var or `execution: {dry_run: true}` in the YAML. Valid combinations: `paper + dry_run=false` (self-contained simulation, current `paper`), `paper + dry_run=true` (self-contained simulation with `[DRY-RUN]` log markers — rare; lets the operator mark a paper container as "this is a rehearsal"), `exchange + dry_run=false` (real-live, real orders, current default), `exchange + dry_run=true` (the new "live data, no orders" mode). The one-new-field approach composes with the existing `execution_mode` enum and avoids introducing a third execution-engine class. **The field is structurally immutable at runtime**: no `set_dry_run` setter on any component, no `Runner.set_dry_run` dispatcher, no Telegram UI, no flip-ON guard. The runner threads the value to `init_position_manager(..., dry_run=...)` and to `PositionReconcilerJob.__init__(..., dry_run=...)` at construction time. To change dry-run, the operator edits the env file and restarts the container.
   - **Decision D2: Execution engine is the order-placement boundary; stub `place_order` / `set_leverage` / `set_margin_type` / `_poll_order_status` when `dry_run=True`.** `src/execution/exchange.py:113` `_execute_leg` checks `self.config.dry_run` at the top; if True: skip `_ensure_leverage_and_margin` (no leverage change), skip `self.client.place_order(order)` (no real order), skip `_poll_order_status` (no polling), and fabricate an `Order` with `order_id="DRYRUN-<uuid>"`, `status="FILLED"`, `filled_qty=order.qty`, `avg_price=leg.price` (or a `bookTicker` pull from `self.client.fetch_order_book(symbol, limit=1)` for fill realism — default is bookTicker with a fallback to `leg.price` if the call fails). `src/execution/exchange.py:180` `_rollback` short-circuits on `dry_run=True` (no real orders to reverse). **No `set_dry_run` setter on the engine** (the value is read once at construction time from `self.config.dry_run` and is never mutated). Loud `logger.warning("DRY-RUN MODE IS ACTIVE (EXECUTION__DRY_RUN=true)...")` startup banner at engine `__init__` time so the operator sees the dry-run state immediately in the container logs.
   - **Decision D3: Position manager is the persistence boundary; build the `Position` in memory + publish `positions:opened` / `positions:closed` events normally, but skip DB / Redis writes when `dry_run=True`.** `src/position_manager/hybrid.py:162` `create_position(...)` builds the `Position` in memory but skips `self.position_crud.create(...)` (no DB write) and `self._store_pnl_in_redis(...)` (no Redis write); the `positions:opened` event still publishes (the `PairCloseListener` chain in PairsStrategy reacts as if a real position opened). `src/position_manager/hybrid.py:251` `close_position(...)` skips `self.position_crud.update_pnl(...)`, `self.position_crud.close_position(...)`, and `self._cleanup_redis_pnl(...)`; the `positions:closed` event still publishes. `update_active_positions_by_symbol(...)` is unchanged (read-only w.r.t. DB / Redis). `InMemoryPositionManager` gets the same `dry_run: bool = False` constructor arg for API parity. `init_position_manager` threads the new kwarg through. **No `set_dry_run` setter on the manager** (the value is read once at construction time and is never mutated).
   - **Decision D4: `PositionReconcilerJob` skip-alerts-when-dry-run guard.** The reconciler's `__init__` gains `dry_run: bool = False`; the runner threads the value from `config.execution.dry_run` at construction time. The reconciler short-circuits alert publishing when `dry_run=True`; the `account_info` + `futures_position_information` calls are still made (for metrics visibility); the reconciler's periodic cadence is unchanged. **No `set_dry_run` setter on the reconciler** (the value is read once at construction time and is never mutated).
   - **Decision D5: No runtime mutation; no Telegram UI; the no-runtime-mutation invariant is structural.** The `dry_run` field is structurally immutable at runtime: no `set_dry_run` method on any component, no `Runner.set_dry_run` dispatcher, no flip-ON guard, no Telegram UI (no `🧪 Dry-Run` row in the main keyboard, no `🧪 DRY` header badge, no submenu, no two-tap confirm flow, no `/dry_run on|off|status` slash command, no `BTN_DRY_RUN` constant), no `Runner.get_metrics` change for dry-run. The operator's visibility surface is: (a) the loud startup banner logged at engine `__init__` (visible in `docker logs` immediately on container start); (b) the per-fill `[DRY-RUN]` log line (grep-able); (c) the `dry_run_simulated_orders` Prometheus counter (visible in Grafana via `/metrics`; non-zero only in dry-run); (d) the env file itself (the source of truth for the deploy-time configuration). The static-guard test `tests/unit/test_runner_no_runtime_dry_run.py` (new) pins the no-runtime-mutation invariant: the test greps `src/` for `engine.config.dry_run =` / `manager.dry_run =` / `runner.config.execution.dry_run =` patterns and for any `set_dry_run(` method definitions or calls, and asserts zero matches outside the config definition. The test mirrors `tests/unit/test_runner_no_switch_mode.py` from ADR-011 / ADR-012. The container restart is a small cost; the structurally-immutable design is worth more than the runtime convenience.
   - **Alternatives considered (≥10):** (1) Runtime toggle via Telegram (`Runner.set_dry_run` dispatcher + flip-ON guard + Telegram UI + `/dry_run` slash command + `🧪 Dry-Run` button + `🧪 DRY` header badge + two-tap confirm flow) — **rejected** by the operator in favour of the simpler env-var-only model (D5); the runtime toggle required a new dispatcher + a Telegram UI + a flip-ON guard (surface area not justified for a flag the operator flips occasionally); the operator decided the container-restart cost is acceptable. (2) Add a third `execution_mode: Literal["paper", "exchange", "dry_run"]` value + a new `DryRunExecutionEngine` class — rejected; over-engineered, doesn't compose with `paper`, breaks the existing `Literal["paper", "exchange"]` callers. (3) Reach into `BinanceClient` to add a `dry_run` flag on every method (`place_order` / `set_leverage` / `set_margin_type` / `fetch_order`) — rejected; spreads the dry-run logic across the infra layer; the execution engine is the natural order-placement boundary. (4) Skip the position manager stub and just gate at the execution engine — rejected; strategies never see the lifecycle events, the `PairCloseListener` chain breaks, the operator loses end-to-end visibility. (5) Silently let the risk manager work in dry-run but not publish `FORCE_CLOSE` signals — rejected; the operator wants to see the "would-have-fired" SL/TP/timeout log lines; silencing the risk manager hides regressions in the SL/TP/timeout logic. (6) Silently let the `PositionReconcilerJob` work in dry-run and publish false-positive alerts (the exchange has real positions from before the flip, the local DB has nothing) — rejected; the diff is meaningless in dry-run, the alerts would be noise. (7) Make `dry_run` a new env var that replaces `MODE` (e.g. `MODE=dry_run`) — rejected; conflates two orthogonal concerns (which exchange to talk to vs. whether to place orders) and breaks the one-image-two-env-files model from ADR-012. (8) Persist `dry_run` to the DB so it survives process restarts — rejected (out of scope); the env file is the source of truth; DB-persistence would add a second source of truth and is not needed. (9) Per-component `dry_run` flag on the engine + manager without config binding — rejected; no env-var surface for deploy-time configuration. (10) Per-strategy dry-run (a `dry_run` field on each strategy) — rejected (out of scope per the operator's review); doubles the dispatcher surface, breaks the "global flag" symmetry with the `MODE` env var, the operator asked for a single global toggle; per-strategy would need a new ADR.
   - **Consequences:** +1 new field on `ExecutionConfig` (binds from `EXECUTION__DRY_RUN`; no breaking change). +1 new constructor arg on `HybridPositionManager` and `InMemoryPositionManager` (no breaking change — both default to `False`). +1 new constructor arg on `PositionReconcilerJob` (no breaking change — defaults to `False`). +1 new loud startup banner in the engine. **No** `Runner.set_dry_run` dispatcher. **No** `set_dry_run` setter on any component. **No** `Runner.get_metrics` change for dry-run. **No** Telegram UI. **No** new `BTN_DRY_RUN` constant. +1 new Prometheus counter (`dry_run_simulated_orders`). **No DB migration; no new column; no new Redis stream; no new module under `src/`.**
   - **Compliance:** respects ADR-008 D2 (no new scheduled work in T-039; no new job). Respects ADR-009 D1/D2/D3 (no reach-in into strategies; the job remains read-only; the strategy remains the sole writer to `discovered_pairs`). Respects ADR-011 § D2 + ADR-012 (no runtime `MODE` switch — `MODE` is still startup-only; the new `dry_run` flag is also startup-only, mirrors the `MODE` env-var pattern). Respects ADR-013 D3 (no direct DB mutation from the bot; the new `dry_run` field has no Telegram UI surface). Respects ADR-014 D1/D3 (the runner is the single dispatcher for runtime state changes like `pause_level`; the new `dry_run` field is not a runtime-state-change field, it is env-var-bound and immutable at runtime; per-strategy dry-run is out of scope). Respects AGENTS.md anti-patterns block (2 new rules added in T-039a; no runtime mutation of `dry_run` from any caller; `dry_run` is global-only — per-strategy would need a new ADR).
   - **References:** `src/execution/base.py` (`ExecutionConfig` + the new `dry_run` field + env binding), `src/execution/exchange.py` (`ExchangeExecutionEngine` + `_execute_leg` + `_rollback` + the new `_execute_leg_dry_run` helper + the new startup banner), `src/execution/paper.py` (the no-op path for paper mode), `src/position_manager/hybrid.py` (`HybridPositionManager` + `create_position` + `close_position` + `_store_pnl_in_redis` + `_cleanup_redis_pnl` + the new `dry_run` constructor arg), `src/position_manager/in_memory.py` (symmetric constructor arg), `src/position_manager/__init__.py` (`init_position_manager` threads the new kwarg), `src/position_reconciler/job.py` (`PositionReconcilerJob` + the new `dry_run` constructor arg + the skip-alerts-when-dry-run guard), `src/runner.py` (Runner + `_setup` threads `dry_run` to `init_position_manager` + `PositionReconcilerJob` at construction; **no** `set_dry_run` dispatcher), `src/monitoring/metrics.py` (the new `dry_run_simulated_orders` Prometheus counter), `docs/adrs/adr-011-one-image-per-mode.md` (the no-runtime-switch precedent — `MODE` is startup-only), `docs/adrs/adr-012-one-image-two-env-files.md` (the no-runtime-`MODE`-switch invariant + the one-image-two-env-files model), `docs/adrs/adr-014-pause-levels.md` (the runner-dispatcher precedent for T-038 — independent of T-039; the new `dry_run` field is not a runtime-state-change field), `docs/scope.md` (the new dry-run bullet), `docs/design.md` (the new § 13.7 + Decision Log row), `AGENTS.md` (the 2 new anti-pattern rules), `.env.testnet.template` + `.env.live.template` (the new `EXECUTION__DRY_RUN=false` line + comment block).

2. **Update `docs/SCOPE.md` § "In Scope" (new dry-run bullet).**
   - Add the new bullet after the multi-level pause bullet (line 58): "- **Dry-run mode for safe live testing (T-039; see ADR-015):** A global `dry_run: bool = False` flag on `ExecutionConfig` (binds from `EXECUTION__DRY_RUN` env var or `execution: {dry_run: true}` in the YAML; **startup-only, no runtime mutation** per ADR-015 D1 + D5) that lets the operator run the app against **Binance Live** for market data, account info, and position information, but **never places real orders, never changes leverage / margin, and never persists position state**. The operator changes the mode by editing the env file and restarting the container (mirrors the `MODE` startup-only pattern from ADR-011 § D2 / ADR-012). Composes with the existing `execution_mode` enum: `exchange + dry_run=true` is the new "live data, no orders" mode; `exchange + dry_run=false` is the current real-live default; `paper + dry_run=true` is a self-contained simulation with `[DRY-RUN]` log markers; `paper + dry_run=false` is the current `paper` default. The execution engine is the order-placement boundary (`_execute_leg` / `_rollback` short-circuit on `dry_run=true`; fabricate a `FILLED` `Order` with `order_id="DRYRUN-<uuid>"` + `avg_price` from `leg.price` or a `bookTicker` pull; loud startup banner at engine `__init__`); the position manager is the persistence boundary (`create_position` / `close_position` / `_store_pnl_in_redis` / `_cleanup_redis_pnl` short-circuit on `dry_run=true`; build the `Position` in memory; publish `positions:opened` / `positions:closed` events normally). The risk manager stays armed in all states (SL/TP/timeout log lines still fire — the operator sees the "would-have-fired" log lines in the container logs). `PositionReconcilerJob` skips alert publishing on `dry_run=true`. **No `Runner.set_dry_run` dispatcher; no `set_dry_run` setter on any component; no Telegram UI; no flip-ON guard** — the no-runtime-mutation invariant is structural and is pinned by `tests/unit/test_runner_no_runtime_dry_run.py` (mirrors `tests/unit/test_runner_no_switch_mode.py` from ADR-011 / ADR-012). The operator's visibility surface is the loud startup banner + the per-fill `[DRY-RUN]` log line + the `dry_run_simulated_orders{side,symbol}` Prometheus counter (exposed via `/metrics`; non-zero only in dry-run). New `dry_run_simulated_orders{side,symbol}` Prometheus counter. No DB migration; no new column; no new Redis stream; no new module under `src/`; no per-strategy dry-run (a global flag, matches the `MODE` env-var pattern; per-strategy would need a new ADR)."
   - Bump SCOPE version to 1.3 + the Last-updated date to 2026-06-22.

3. **Update `docs/DESIGN.md` § 0 Decision Log (ADR-015 row) + new § 13.7 (Dry-run mode subsection) + Changelog bumped to 2.11.**
   - § 0 Decision Log: add a new row for ADR-015: `| ADR-015 | Dry-run mode (env-var-bound, live data, no orders, no persistence) | Accepted (binding) | 2026-06-22 | T-039 |`.
   - New § 13.7 (~120 LOC): title `### 13.7 Dry-run mode (T-039; binding, see ADR-015)`; sub-sections: (1) The `dry_run: bool` flag on `ExecutionConfig` (D1); (2) Execution engine short-circuits (D2); (3) Position manager shadow mode (D3); (4) `PositionReconcilerJob` skip-alerts-when-dry-run guard (D4); (5) No runtime mutation; no Telegram UI (D5); (6) Test strategy (the 4 new test files + the new Prometheus counter + the new AGENTS.md anti-pattern rules). Cross-reference ADR-015 for the full spec.
   - Changelog: add row `| 2026-06-22 | 2.11 | Added § 0 Decision Log entry for ADR-015 (dry-run mode). § 13.7 (new subsection) documents the `dry_run` flag on `ExecutionConfig`, the execution-engine + position-manager + position-reconciler short-circuits, the no-runtime-mutation invariant, the startup banner + the per-fill log line + the Prometheus counter visibility surface, and the test strategy. `feature/t-039-dry-run` branch (T-039; cut from `main` at `6638f92`). | Dev |`.

4. **Update `AGENTS.md` anti-pattern block (2 new rules).**
   - New rule (a): `Mutating \`dry_run\` at runtime from any caller (e.g. the Telegram bot, the strategies, the position manager, the position reconciler, the runner). The field is env-var-bound and immutable at runtime per [ADR-015](docs/adrs/adr-015-dry-run.md) D1 + D5; the only way to change dry-run is to edit the env file and restart the container. Re-introducing runtime mutation requires a new ADR that supersedes ADR-015 D1 + D5.`
   - New rule (b): `Per-strategy dry-run (a \`dry_run\` field on individual strategies, or a per-strategy flag in the strategies keyboard). The \`dry_run\` flag is global by design per [ADR-015](docs/adrs/adr-015-dry-run.md) D1 — it composes with the \`MODE\` env var (a single global) and binds from \`EXECUTION__DRY_RUN\`. Per-strategy dry-run would need a new ADR that supersedes ADR-015 D1.`
   - The rules are symmetric with the existing T-038 `crud.invalidate_pair`-from-bot and `strategy.pause_level`-reach-in rules, but reframed: rule (a) is now "no runtime mutation of `dry_run`" (was "no reach-in to `engine.config.dry_run` from non-runner callers") and rule (b) is unchanged ("per-strategy dry-run is out of scope").

5. **The `feature/t-039-dry-run` branch is already cut from `main` at `6638f92`** (cut earlier in this session, after T-038 landed).
   - T-039a lands as the first commit on the branch (docs + AGENTS + SCOPE + DESIGN + env-template update).

6. **Update `.env.testnet.template` + `.env.live.template` (new `EXECUTION__DRY_RUN=false` line).**
   - Add the line at the end of each env template (after the Telegram creds): `EXECUTION__DRY_RUN=false` with a comment block citing ADR-015 D1: `# Execution — dry-run mode. False = real orders (default). True = live data, no orders, no persistence. Startup-only; the operator changes the mode by editing this env file and restarting the container. See ADR-015. The field binds from the existing Settings.env_nested_delimiter = "__" mechanism; no Telegram toggle (Telegram was considered and rejected in favour of the simpler env-var-only model).`
   - The line is in both env templates (the operator can flip it in either container independently).

7. **`docs/HANDOFF.md` refresh per §4 schema.**
   - T-039 in Active Task row (this session's work).
   - ADR-015 decisions D1-D5 in Decisions Made.
   - T-039a sub-task ledger in Changes Since Last Session.
   - Status Summary gains T-039 row (⚪ Not started → 🔵 Planning slice in progress on `feature/t-039-dry-run`).
   - Next Steps reprioritised: T-039b-f code slices → T-027 / T-031 / T-032 PR pushes (still blocked on `gh` API access).
   - Risks & Unknowns gains T-039 design pivot (Telegram-toggle → env-var-only) + fill realism + shadow position cap + reconciler API weight entries.

8. **`docs/TRACKER.md` final pre-flight (this step is a sub-step of T-039a, not T-039f).**
   - `rg "T-039" docs/TRACKER.md` → matches the new T-039 entry + the new changelog row.
   - `rg "T-039" docs/todo.md` → matches the new T-039 active-task section.
   - `rg "ADR-015" docs/` → matches the new TRACKER entry + the new todo.md section + the new DESIGN § 0 + new § 13.7 + the new SCOPE bullet + the new AGENTS.md anti-pattern block.
   - `make test-unit && make type-check && make lint` all green (no code changes in T-039a, so the baseline is unchanged: 858/858 pass; 267 mypy errors; 0 new F/W in touched files).

9. **`make lint && make type-check && make test-unit` all green** (T-039a close).
   - T-039a is docs-only; the touched files are `docs/adrs/adr-015-dry-run.md` (new, ~600 LOC) + `docs/SCOPE.md` (1 new bullet + version bump) + `docs/DESIGN.md` (1 new § 0 row + 1 new § 13.7 subsection + 1 new Changelog row + version bump) + `docs/TRACKER.md` (the new T-039 entry + the new changelog row + the version bump) + `docs/todo.md` (this section + the version bump) + `docs/HANDOFF.md` (per §4 schema) + `AGENTS.md` (2 new anti-pattern rules) + `.env.testnet.template` (1 new line + comment) + `.env.live.template` (1 new line + comment). No code changes; no test changes. `make test-unit` should be 858/858 (no change); `make type-check` should be 267 errors (no change); `make lint` should be 0 new F/W in touched files.
   - **This is one cohesive docs commit on the `feature/t-039-dry-run` branch; the operator must confirm the commit before it lands per AGENTS.md "Always confirm with the user before committing, pushing, deleting a branch, force-pushing, or tagging a release".**

**Acceptance (T-039a):**
- ADR-015 written at `docs/adrs/adr-015-dry-run.md` (~600 LOC, 5 binding decisions D1-D5, ≥10 alternatives considered, compliance + references).
- TRACKER T-039 entry added with sub-tasks T-039a-f.
- SCOPE § "In Scope" gains the dry-run bullet; SCOPE version bumped to 1.3.
- DESIGN § 0 Decision Log gains ADR-015 row; new § 13.7 (Dry-run mode subsection); Changelog bumped to 2.11.
- AGENTS.md anti-pattern block gains the 2 new rules (no runtime mutation of `dry_run`; per-strategy dry-run is out of scope).
- `.env.testnet.template` + `.env.live.template` gain the `EXECUTION__DRY_RUN=false` line + the comment block citing ADR-015 D1.
- HANDOFF refreshed per §4: T-039 in Active Task; D1-D5 in Decisions Made; T-039a sub-task ledger in Changes Since Last Session; Status Summary gains T-039 row; Next Steps reprioritised; Risks & Unknowns gains T-039 entries.
- TRACKER + todo.md versions bumped (1.43 + 3.1).
- Branch: `feature/t-039-dry-run` already cut from `main` at `6638f92` (T-038 already merged).
- `make lint && make type-check && make test-unit` all green (baseline unchanged; T-039a is docs-only).
- Pre-flight greps: `rg "dry_run" docs/` returns matches only in the new TRACKER + todo.md + ADR-015 + SCOPE + DESIGN + AGENTS entries; `rg "EXECUTION__DRY_RUN" .` returns matches only in `.env.testnet.template` + `.env.live.template` (the operator-facing surface); `rg "T-039" docs/` returns matches in TRACKER + todo.md + HANDOFF only.

#### T-039b (S2) — `ExecutionConfig.dry_run` + `ExchangeExecutionEngine` short-circuits + startup banner + Prometheus counter

**Behaviour-preserving refactor + new short-circuits + new startup banner + new counter.** The T-039b slice is the first code slice on the `feature/t-039-dry-run` branch. No new env vars (reuses `EXECUTION__DRY_RUN`); no new module under `src/`; no new DB column; no new Redis stream. **No `set_dry_run` setter on the engine** (the value is read once at construction time from `self.config.dry_run` and is never mutated).

**Order within T-039b (one cohesive code commit; per the ≤1-day-slice rule, this is one commit; pre-flight + HANDOFF refresh are in T-039f):**

1. **`src/execution/base.py` — new `dry_run: bool = False` field on `ExecutionConfig`.**
   - Add the field after `execution_mode` (line 31): `dry_run: bool = False` with a docstring line `dry_run: Dry-run mode flag. When True, the execution engine stubs order placement and the position manager stubs persistence. Composes with execution_mode. Binds from EXECUTION__DRY_RUN env var or execution: {dry_run: true} in the YAML. Startup-only; the operator changes the mode by editing the env file and restarting the container. See ADR-015 D1 + D5.`
   - Bind from `EXECUTION__DRY_RUN` (the existing `env_nested_delimiter = "__"` on `Settings` automatically maps `execution.dry_run` → `EXECUTION__DRY_RUN`).
   - Default `False` preserves the current real-live default (no breaking change).
   - Update the class docstring (lines 14-29) to add the new field to the Attributes list.

2. **`src/execution/exchange.py` — `_execute_leg` short-circuit + `_rollback` short-circuit + startup banner.**
   - `ExchangeExecutionEngine.__init__` (line 27): no change (the new field is on the config, not the engine).
   - `ExchangeExecutionEngine.__init__` (line 27): add a loud startup banner at the end of the constructor when `self.config.dry_run` is True:
     ```python
     if self.config.dry_run:
         logger.warning(
             "DRY-RUN MODE IS ACTIVE (EXECUTION__DRY_RUN=true). "
             "Orders will be simulated, not placed. "
             "Positions will be in memory only. "
             "To disable, set EXECUTION__DRY_RUN=false and restart."
         )
     ```
   - `ExchangeExecutionEngine._execute_leg` (line 113): insert a guard at the top of the method body, before the `start_time = time.time()` call: `if self.config.dry_run: return await self._execute_leg_dry_run(leg, idx, start_time=time.time())`. The `_execute_leg_dry_run` helper is a new private method (see step 3).
   - `ExchangeExecutionEngine._execute_leg_dry_run` (new private method): fabricate an `Order` with `order_id=f"DRYRUN-{uuid.uuid4().hex[:12]}"`, `status="FILLED"`, `filled_qty=order.qty` (post-calibration), `avg_price=leg.price` (or a `bookTicker` pull from `self.client.fetch_order_book(symbol=leg.symbol, limit=1)` for fill realism — see Risks & Unknowns for the bookTicker-vs-`leg.price` trade-off), `commission=order.qty * avg_price * 0.0004` (matches the paper engine's commission model), `latency_ms=random.randint(1, 50)` (matches the paper engine's latency model), `metadata={"dry_run": True}`. Emit `logger.info(f"[DRY-RUN] Would have placed {leg.side} {order.qty} {leg.symbol} @ {avg_price}")` + increment `dry_run_simulated_orders{side=leg.side, symbol=leg.symbol}.inc()`. Return the fabricated `Order`.
   - `ExchangeExecutionEngine._rollback` (line 180): insert a guard at the top: `if self.config.dry_run: logger.warning("Execution {execution_id}: [DRY-RUN] Rollback is a no-op (no real orders were placed)."); return`. No `client.place_order` calls; no `client.fetch_order` calls; just a warning log.
   - **No `set_dry_run` setter on the engine.** The value is read once at construction time from `self.config.dry_run` and is never mutated. (Original D2 had a `set_dry_run` setter; it was removed in the env-var-only pivot per D5.)

3. **`src/monitoring/metrics.py` — new `dry_run_simulated_orders` Prometheus counter.**
   - Add the counter alongside the existing risk-manager counter: `dry_run_simulated_orders = Counter("dry_run_simulated_orders", "Dry-run simulated orders (would-have-been-placed)", labelnames=["side", "symbol"])`. Gated on `dry_run=True` only; live mode never increments. Exposed via the existing `/metrics` endpoint (no endpoint change).

4. **`src/execution/paper.py` — no change.**
   - The `PaperExecutionEngine` is unaffected by the new flag (the flag is a no-op for paper; the stub markers come from the engine-level check, not the paper-specific path). The pre-flight grep `rg "dry_run" src/execution/paper.py` returns 0 matches.

5. **`src/execution/__init__.py` — no change.**
   - The `create_execution_engine` factory reads `config.execution_mode` and returns the right engine; the new field is read by the engine itself, not by the factory.

6. **`src/utils/config.py` — no change.**
   - The new field binds from `EXECUTION__DRY_RUN` via the existing `env_nested_delimiter = "__"` mechanism on `Settings`. The pydantic-settings binding is automatic; no code change.

7. **`tests/unit/test_exchange_dry_run.py` (new, ~10 tests).**
   - `TestExecutionConfigDryRun::test_dry_run_default_is_false` (the new field defaults to False).
   - `TestExecutionConfigDryRun::test_dry_run_env_var_binds_from_EXECUTION__DRY_RUN` (parametrized: `EXECUTION__DRY_RUN=true` → `True`; `EXECUTION__DRY_RUN=false` → `False`; unset → `False`).
   - `TestExecutionConfigDryRun::test_dry_run_yaml_binding` (parametrized: `execution: {dry_run: true}` in YAML → `True`).
   - `TestExchangeExecutionEngineDryRun::test_execute_leg_short_circuits_on_dry_run_true` (the stub is called; no `client.place_order` / `set_leverage` / `set_margin_type` / `_poll_order_status` calls; the returned `Order` has `order_id="DRYRUN-..."` + `status="FILLED"` + `filled_qty=order.qty` + `avg_price=leg.price` or the bookTicker pull).
   - `TestExchangeExecutionEngineDryRun::test_execute_leg_runs_real_path_on_dry_run_false` (regression; the real path is unchanged).
   - `TestExchangeExecutionEngineDryRun::test_rollback_short_circuits_on_dry_run_true` (no `client.place_order` calls; warning log emitted).
   - `TestExchangeExecutionEngineDryRun::test_rollback_runs_real_path_on_dry_run_false` (regression; the real path is unchanged).
   - `TestExchangeExecutionEngineDryRun::test_startup_banner_logged_when_dry_run_true` (the loud `logger.warning("DRY-RUN MODE IS ACTIVE...")` is emitted at engine `__init__` time when `dry_run=True`).
   - `TestExchangeExecutionEngineDryRun::test_startup_banner_absent_when_dry_run_false` (regression; the banner is NOT emitted when `dry_run=False`).
   - `TestExchangeExecutionEngineDryRun::test_prometheus_counter_increments_on_stubbed_fill` (the counter is incremented on each stubbed fill; silent on real fills).
   - `TestExchangeExecutionEngineDryRun::test_dry_run_log_marker_emitted` (the `[DRY-RUN]` log line is emitted on each stubbed fill).
   - `TestExchangeExecutionEngineDryRun::test_paper_engine_unaffected` (the paper engine is unaffected by the flag; the pre-flight grep `rg "dry_run" src/execution/paper.py` returns 0 matches).
   - **No `set_dry_run` tests** (D5; the engine has no `set_dry_run` method).

8. **Pre-flight (T-039b).**
   - `rg "dry_run" src/execution/` → matches only `src/execution/base.py` (the new field) + `src/execution/exchange.py` (the new `_execute_leg_dry_run` helper + the new short-circuit + the new startup banner); no matches in `src/execution/paper.py`.
   - `rg "place_order" src/execution/exchange.py` → matches only inside `_execute_leg`'s real path (after the `dry_run` guard) + inside `_rollback`'s real path (after the `dry_run` guard).
   - `rg "set_dry_run" src/` → 0 matches (D5; no `set_dry_run` method exists anywhere).
   - `make lint && make type-check && make test-unit` all green; `make test-unit` baseline 858 → +~10 = **~868 pass**; `make type-check` 267 → ≤267 errors (0 new errors expected; the new field + the new helper + the new banner don't add new types).
   - The static-guard test `tests/unit/test_exchange_dry_run.py::test_paper_engine_unaffected` pins the regression.

#### T-039c (S3) — `HybridPositionManager` + `InMemoryPositionManager` `dry_run` constructor arg + create/close/persistence short-circuits

**Behaviour-preserving refactor + new short-circuits.** The T-039c slice is the second code slice on the `feature/t-039-dry-run` branch. No new env vars; no new module under `src/`; no DB migration. **No `set_dry_run` setter on the manager** (the value is read once at construction time and is never mutated). The runner is the only caller of the new constructor kwarg.

**Order within T-039c (one cohesive code commit):**

1. **`src/position_manager/hybrid.py` — `dry_run: bool = False` constructor arg + create/close/persistence short-circuits.**
   - `HybridPositionManager.__init__` (line 26): add `dry_run: bool = False` as the 6th kwarg (after `pnl_ttl_seconds`); store as `self.dry_run = dry_run`; log the new field in the constructor log line (if any).
   - `HybridPositionManager.create_position` (line 162): insert a guard at the top of the persistence section (after the in-memory `Position` is built, before the `position = await self.position_crud.create(...)` call): `if self.dry_run: logger.info(f"[DRY-RUN] create_position would have persisted position {position.id} to DB")` + `return position` (skip the DB write + the Redis write; still return the in-memory `Position` + still publish the `positions:opened` event downstream in `trade_manager.py`).
   - `HybridPositionManager.close_position` (line 251): insert a guard at the top of the persistence section (after the in-memory close + the PnL calculation, before the `await self.position_crud.update_pnl(...)` call): `if self.dry_run: logger.info(f"[DRY-RUN] close_position would have persisted position {position_id} close to DB")` + `return position` (skip the DB writes + the Redis cleanup; still return the closed in-memory `Position` + still publish the `positions:closed` event downstream in `trade_manager.py`).
   - `HybridPositionManager._store_pnl_in_redis` (line 57) and `_cleanup_redis_pnl` (line 140): insert a guard at the top: `if self.dry_run: return` (no Redis writes during dry-run).
   - `HybridPositionManager.update_active_positions_by_symbol` (line 345 in `base.py`): no change (read-only w.r.t. DB / Redis; the dry-run flag is irrelevant).
   - **No `set_dry_run` setter on the manager** (D5; the value is read once at construction time and is never mutated).

2. **`src/position_manager/in_memory.py` — symmetric constructor arg (API parity).**
   - `InMemoryPositionManager.__init__`: add `dry_run: bool = False` as a kwarg; store as `self.dry_run = dry_run`.
   - **No `set_dry_run` setter on the in-memory manager** (D5; same reason as the hybrid manager).
   - The in-memory manager is already mostly shadow (no DB / Redis writes); the constructor arg is for API parity so callers don't have to know which manager they're talking to.

3. **`src/position_manager/__init__.py` — thread the new kwarg through `init_position_manager`.**
   - `init_position_manager(config: PositionManagerConfig, db_pool: DatabasePool, redis_client: RedisClient, dry_run: bool = False)` (new kwarg). Pass `dry_run=dry_run` to `HybridPositionManager(...)` or `InMemoryPositionManager(...)` based on `config.mode`.

4. **`src/position_manager/base.py` — no change.**
   - The base class is abstract; the short-circuits live in the concrete `HybridPositionManager` + `InMemoryPositionManager` subclasses.

5. **`tests/unit/test_hybrid_position_manager_dry_run.py` (new, ~8 tests).**
   - `TestHybridPositionManagerDryRun::test_dry_run_default_is_false` (the new constructor arg defaults to False).
   - `TestHybridPositionManagerDryRun::test_create_position_skips_db_write_on_dry_run_true` (the `position_crud.create` is not called; the in-memory `Position` is still returned; the `positions:opened` event still publishes).
   - `TestHybridPositionManagerDryRun::test_create_position_runs_real_path_on_dry_run_false` (regression; the DB write is unchanged).
   - `TestHybridPositionManagerDryRun::test_create_position_still_returns_in_memory_position_on_dry_run_true` (the `Position` object is built normally; the caller gets it back).
   - `TestHybridPositionManagerDryRun::test_close_position_skips_db_writes_on_dry_run_true` (the `position_crud.update_pnl` + `position_crud.close_position` are not called; the `_cleanup_redis_pnl` is not called; the closed in-memory `Position` is still returned; the `positions:closed` event still publishes).
   - `TestHybridPositionManagerDryRun::test_close_position_runs_real_path_on_dry_run_false` (regression; the DB writes are unchanged).
   - `TestHybridPositionManagerDryRun::test_store_pnl_in_redis_skipped_on_dry_run_true` (the Redis PnL write is skipped during dry-run; the TTL is not set; the `position:pnl:{id}` key is not written).
   - `TestHybridPositionManagerDryRun::test_cleanup_redis_pnl_skipped_on_dry_run_true` (the Redis PnL cleanup is skipped during dry-run; the `position:pnl:{id}` key is not deleted).
   - `TestHybridPositionManagerDryRun::test_update_active_positions_by_symbol_unchanged_in_dry_run` (read-only path; regression; the DB read is unchanged).
   - **No `set_dry_run` tests** (D5; the manager has no `set_dry_run` method).

6. **Pre-flight (T-039c).**
   - `rg "dry_run" src/position_manager/` → matches only in `hybrid.py` (the new constructor arg + the new short-circuits) + `in_memory.py` (the symmetric constructor arg) + `__init__.py` (the threaded kwarg); no matches in `base.py`.
   - `rg "position_crud\.create\|position_crud\.update_pnl\|position_crud\.close_position" src/position_manager/hybrid.py` → matches only inside the `if not self.dry_run:` blocks (the short-circuited paths).
   - `make lint && make type-check && make test-unit` all green; `make test-unit` baseline 858 → +~10 (T-039b) → +~8 (T-039c) = **~876 pass**; `make type-check` 267 → ≤268 errors.

#### T-039d (S4) — `PositionReconcilerJob` skip-alerts-when-dry-run guard + Runner threads `dry_run` to the engine / position manager / reconciler at construction

**One-method change + Runner wiring + 3 new tests.** The T-039d slice is the third code slice on the `feature/t-039-dry-run` branch. The reconciler's periodic cadence is unchanged; the `account_info` + `futures_position_information` calls are still made (for metrics visibility); only the alert publishing is gated. **No `set_dry_run` setter on the reconciler** (D5; the value is read once at construction time and is never mutated).

**Order within T-039d (one cohesive code commit):**

1. **`src/position_reconciler/job.py` — `dry_run` constructor arg + skip-alerts-when-dry-run guard.**
   - The reconciler's `__init__` gains `dry_run: bool = False` as a kwarg; store as `self.dry_run = dry_run`.
   - Insert the guard at the top of the alert-publishing section: `if self.dry_run: logger.debug("PositionReconcilerJob: dry-run mode; skipping alert publishing."); return`. The diff-vs-DB check still runs (it produces an empty diff during dry-run); the alerts are silently dropped.
   - **No `set_dry_run` setter on the reconciler** (D5; the value is read once at construction time and is never mutated).

2. **`src/position_reconciler/config.py` — no change.**
   - The new flag is a constructor kwarg on the job, not a config field; matches the `HybridPositionManager` pattern (the `dry_run` is a runtime state read at construction time, not a config field).

3. **`src/runner.py` — pass the `dry_run` flag to the position manager + the reconciler at construction.**
   - `Runner._setup` (line 186): the `init_position_manager` call gains the new `dry_run` kwarg: `self.position_manager = init_position_manager(self.config.position_manager, db_pool=self.db, redis_client=self.redis, dry_run=self.config.execution.dry_run)`.
   - `Runner._setup` (line 304): the `position_reconciler_job` construction gains the new kwarg: `dry_run=self.config.execution.dry_run`.
   - The execution engine is built in `_setup` (line 221) and reads `self.config.execution.dry_run` from its own config (no change in the construction site).
   - **No `Runner.set_dry_run` dispatcher** (D5; the runner is not a mutation site).

4. **`tests/unit/test_position_reconciler_job_dry_run.py` (new, ~3 tests).**
   - `TestPositionReconcilerJobDryRun::test_no_alert_published_when_dry_run_true` (the alert is not published when the flag is on; the `account_info` + `futures_position_information` calls are still made).
   - `TestPositionReconcilerJobDryRun::test_alert_published_when_dry_run_false` (regression; the alert is published as before).
   - `TestPositionReconcilerJobDryRun::test_account_info_still_called_in_dry_run` (the API call is still made for metrics visibility).
   - **No `set_dry_run` tests** (D5; the reconciler has no `set_dry_run` method).

5. **Pre-flight (T-039d).**
   - `rg "dry_run" src/position_reconciler/` → matches only the new constructor arg + the new guard; no matches outside the job module.
   - `rg "set_dry_run" src/` → 0 matches (D5; no `set_dry_run` method exists anywhere).
   - `make lint && make type-check && make test-unit` all green; `make test-unit` baseline 858 → +~10 (T-039b) + ~8 (T-039c) + ~3 (T-039d) = **~879 pass**; `make type-check` 267 → ≤268 errors (1 line shift expected in `runner.py` because of the new `dry_run` reads at `_setup`; 0 new error types).

#### T-039e (S5) — Static-guard test + coverage check

**Static-guard test + coverage verification.** The T-039e slice pins the no-runtime-mutation invariant and verifies coverage on the touched lines. No new code beyond the static-guard test.

**Order within T-039e (one cohesive commit; the static-guard test is small, the coverage check is verification only):**

1. **`tests/unit/test_runner_no_runtime_dry_run.py` (new, 1 static-guard test).**
   - Mirrors `tests/unit/test_runner_no_switch_mode.py`. Asserts:
     - `rg "engine\.config\.dry_run\s*=" src/` → 0 matches (no reach-in to the engine config outside the engine itself).
     - `rg "manager\.dry_run\s*=" src/` → 0 matches (no reach-in to the manager field outside the manager itself).
     - `rg "runner\.config\.execution\.dry_run\s*=" src/` → 0 matches (no reach-in to the runner config outside the runner's own setup).
     - `rg "set_dry_run\(" src/` → 0 matches (no `set_dry_run` method exists anywhere in `src/`).
     - The static-guard test runs as part of `make test-unit` and fails if a future contributor re-introduces a runtime-mutation path.

2. **Coverage check (T-039e verification).**
   - `make test-cov` (HTML + terminal coverage) shows ≥80% on the touched lines (`src/execution/exchange.py` + `src/position_manager/hybrid.py` + `src/position_manager/in_memory.py` + `src/position_manager/__init__.py` + `src/position_reconciler/job.py` + `src/runner.py` + `src/monitoring/metrics.py`).

3. **Pre-flight (T-039e).**
   - `rg "set_dry_run" src/` → 0 matches (D5; the no-runtime-mutation invariant is structural).
   - `rg "engine\.config\.dry_run" src/` → 0 matches outside `src/execution/exchange.py`.
   - `rg "manager\.dry_run" src/` → 0 matches outside `src/position_manager/hybrid.py` + `src/position_manager/in_memory.py`.
   - `make test-cov` shows ≥80% on the touched lines.

#### T-039f (S6) — Final pre-flight + HANDOFF refresh

**Pre-flight greps + final validation + HANDOFF refresh.** The T-039f slice is the final close-out slice.

**Order within T-039f (one cohesive commit; per the ≤1-day-slice rule, this is one commit):**

1. **Pre-flight greps per `docs/todo.md` (T-039a granular plan).**
   - `rg "engine\.config\.dry_run\s*=" src/` → 0 matches (no reach-in outside the engine itself).
   - `rg "manager\.dry_run\s*=" src/` → 0 matches (no reach-in outside the manager itself).
   - `rg "runner\.config\.execution\.dry_run\s*=" src/` → 0 matches (no reach-in outside the runner's own setup).
   - `rg "set_dry_run\(" src/` → 0 matches (no `set_dry_run` method exists; the field is read-only at runtime).
   - `rg "EXECUTION__DRY_RUN" src/ tests/` → matches only in `config.py` (the env binding) + the new test files + the `.env.testnet.template` / `.env.live.template` (the operator-facing surface).
   - `rg "dry_run" src/execution/paper.py` → 0 matches (the paper engine is unaffected; the flag is a no-op for paper).
   - `rg "BTN_DRY_RUN" src/` → 0 matches (no Telegram UI; the keyboard module is unchanged).
   - `rg "handle_dry_run" src/` → 0 matches (no Telegram slash command).
   - The static-guard test `tests/unit/test_runner_no_runtime_dry_run.py` passes.

2. **Final validation.**
   - `make test-unit && make type-check && make lint` all green.
   - `make test-unit` baseline 858 → +~22 = **~880 pass** (T-039b +10 / T-039c +8 / T-039d +3 / T-039e +1 static-guard).
   - `make type-check` 267 → ≤268 errors (1 line shift expected in `runner.py` because of the new `dry_run` reads at `_setup`; 0 new error types).
   - `make lint` 0 new F/W in touched files; pre-existing E501s tolerated per AGENTS.md.
   - Relevant integration tests still pass (no touched code is in the integration-gated set per AGENTS.md Commands).

3. **HANDOFF refresh per §4 schema.**
   - T-039 in Active Task (T-039a ✅ docs-only; T-039b-f ✅ code slices).
   - ADR-015 decisions D1-D5 in Decisions Made.
   - Sub-task ledger in Changes Since Last Session (T-039a through T-039f).
   - Status Summary gains T-039 row (✅ 100% after T-039f lands; 🔵 Code-complete on branch before that).
   - Next Steps reprioritised: T-027 / T-031 / T-032 PR pushes (still blocked on `gh` API access) → operator actions (set `EXECUTION__DRY_RUN=true` in `.env.testnet` or `.env.live` to test the new mode; or restart the container to toggle).

4. **PR-ready commit message (for the eventual PR push).**
   - `feat(execution): dry-run mode (T-039 / ADR-015) — env-var-bound, no runtime mutation, no Telegram UI`
   - Body: 3-paragraph summary of D1-D5 + the test plan + the operator actions.

**Acceptance (full criteria; from TRACKER.md T-039):**
- ADR-015 written at `docs/adrs/adr-015-dry-run.md` (~600 LOC, 5 binding decisions D1-D5, ≥10 alternatives considered, compliance + references).
- TRACKER T-039 entry added with sub-tasks T-039a-f.
- SCOPE § "In Scope" gains the dry-run bullet; SCOPE version bumped to 1.3.
- DESIGN § 0 + new § 13.7 + Changelog bumped to 2.11.
- AGENTS.md anti-pattern block gains the 2 new rules (no runtime mutation of `dry_run` from any caller; per-strategy dry-run is out of scope).
- `.env.testnet.template` + `.env.live.template` gain the `EXECUTION__DRY_RUN=false` line + the comment block citing ADR-015 D1.
- `ExecutionConfig.dry_run: bool = False` binds from `EXECUTION__DRY_RUN` via the existing `Settings.env_nested_delimiter = "__"` mechanism.
- `ExchangeExecutionEngine._execute_leg` + `_rollback` short-circuit on `dry_run=True`; no `place_order` / `set_leverage` / `set_margin_type` / `_poll_order_status` calls in the stub path.
- Loud `logger.warning("DRY-RUN MODE IS ACTIVE...")` startup banner is logged at engine `__init__` time when `dry_run=True`.
- `HybridPositionManager(..., dry_run)` + `InMemoryPositionManager(..., dry_run)` constructor args; `create_position` / `close_position` / `_store_pnl_in_redis` / `_cleanup_redis_pnl` short-circuit on `dry_run=True`; in-memory `Position` is still returned + `positions:opened` / `positions:closed` events still publish.
- `init_position_manager` threads the new `dry_run` kwarg through.
- `PositionReconcilerJob(..., dry_run)` constructor arg; skip-alerts-when-dry-run guard; `account_info` + `futures_position_information` calls are still made (for metrics visibility).
- `Runner._setup` reads `self.config.execution.dry_run` once and passes it to `init_position_manager(..., dry_run=...)` and to `PositionReconcilerJob(..., dry_run=...)` at construction time.
- **No `set_dry_run` setter on any component** (the engine, the position manager, the in-memory position manager, the position reconciler); **no `Runner.set_dry_run` dispatcher**; **no Telegram UI** (no `🧪 Dry-Run` row, no `🧪 DRY` badge, no submenu, no `/dry_run` slash command, no `BTN_DRY_RUN` constant); **no flip-ON guard**; **no `Runner.get_metrics` change for dry-run**.
- New `dry_run_simulated_orders{side,symbol}` Prometheus counter (gated on `dry_run=True` only; live mode never increments).
- New `tests/unit/test_runner_no_runtime_dry_run.py` static-guard test (mirrors `test_runner_no_switch_mode.py`); pins the no-runtime-mutation invariant.
- `make test-unit` baseline 858 → +~22 = **~880 pass**; `make type-check` 267 → ≤268 errors (0 new error types); `make lint` 0 new F/W in touched files.
- Pre-flight greps clean.
- HANDOFF refreshed per §4.

#### Risks & open questions (T-039)

- **Fill realism in dry-run (bookTicker pull vs. `leg.price`)**: the `avg_price` field on the fabricated `Order` can come from either (a) `leg.price` (the signal's expected price) — simpler, no extra REST call, but the dry-run fill may not match the live bookTicker at execution time; or (b) `self.client.fetch_order_book(symbol=leg.symbol, limit=1)` (one extra REST call per leg in dry-run) — more realistic, matches the live book at execution time, but adds API weight. The default is (b) bookTicker with a fallback to (a) `leg.price` if the call fails. Trade-off documented in the Risks & Unknowns section of HANDOFF.
- **Shadow positions in memory grow without bound (no cap)**: if the operator leaves dry-run ON for hours and the strategy opens 100 positions, the `_positions_cache` in `HybridPositionManager` grows to 100 entries. Mitigation: cap at `max_positions` (already a config field) and drop the oldest shadow position on overflow. Or accept the growth (it's still much smaller than real DB state). Default: no cap (accept the growth); a future ADR can add the cap if needed. Trade-off documented in the Risks & Unknowns section of HANDOFF.
- **`PositionReconcilerJob` semantics in dry-run (skip alerts only vs. short-circuit entirely)**: the reconciler calls `account_info` + `futures_position_information` against the live exchange. In dry-run those return the operator's real positions (the ones opened before the flip) and the local DB has no positions. The diff is always empty during dry-run, so the alerts would always be false-positive. The choice: (a) skip alert publishing only — keep the API calls for metrics visibility; or (b) short-circuit the entire job — save the API weight. Default: (a) skip alerts only; the API calls are kept for metrics visibility (the operator wants to see the exchange-side snapshot in `/metrics`). Trade-off documented in the Risks & Unknowns section of HANDOFF.
- **The container restart cost to flip dry-run** (T-039 ADR-015 D5 + Consequences): this is the main trade-off of the env-var-only model. The original D4 + D5 proposal (Telegram runtime toggle) aimed to avoid the restart; the operator's review ("I want dry run to be configured via env var, no need for toggle in telegram") decided the restart cost is acceptable because dry-run is not a frequently-changed flag. The trade-off: the operator must restart the container to flip dry-run; the benefit is the structurally-immutable design (no setter, no dispatcher, no Telegram UI) which is worth more than the runtime convenience. No production-impact risk.

### T-034 — [refactor] One image, two env files (ADR-012; supersedes ADR-011 § D1 only)

**From tracker.md:** full spec is in `docs/TRACKER.md` T-034 entry; ADR-012 binds the architectural decision (one image, two env files; supersedes ADR-011 § D1 only — the two-image model — but preserves ADR-011 § D2-D8: no runtime switch, single-set creds, Telegram UI cleanup, anti-pattern rule). T-034a is the planning slice (done in 2026-06-20). T-034b/c are code-complete on `refactor/t-034-one-image-per-mode`. T-034d (this session) is the deploy-visible half.

**Sub-task order (per ≤1-day-slice rule):**

#### T-034b (S2) — Config + Settings simplification (next session)

This is a **behaviour-preserving refactor of the config model**. The runtime `Runner.switch_mode` still works during this slice because the runner reads the static `Mode` constant rather than a runtime flag. The breaking change (deleting `Runner.switch_mode` etc.) is in T-034c.

**Order within T-034b (each step is a small commit, no PR-worthy change yet):**

1. **`Settings.mode: Literal["testnet", "live"]` field + `MODE` env binding.**
   - `src/utils/config.py`: add `mode: str = Field(default="testnet", description="...")` on `Settings` (top-level, not nested) so it binds from the `MODE` env var. Default `"testnet"` per ADR-011 D1 (safe local default; build-time, not runtime).
   - Tests: `tests/unit/test_settings.py::test_mode_env_var_binds_from_MODE` (or extend the existing settings test file). Cases: `MODE` unset → `"testnet"`; `MODE=testnet` → `"testnet"`; `MODE=live` → `"live"`; `MODE=staging` → `ValueError` at `Settings.__init__` (defensive — accepted values are `"testnet"` / `"live"`).

2. **`BinanceClientConfig` collapses to a single `api_key` / `api_secret` field.**
   - `src/infra/exchange/binance_client.py`: replace `testnet_api_key` / `testnet_api_secret` / `live_api_key` / `live_api_secret` (4 fields) with `api_key` / `api_secret` (2 fields). The `testnet: bool` flag is gone. Bind from `BINANCE_API_KEY` / `BINANCE_API_SECRET` (clean break; the prior T-019e `BINANCE_TESTNET_API_KEY` / `BINANCE_LIVE_API_KEY` names are no longer recognised).
   - `BinanceClientConfig` gains a new `ws_url: str` property that returns `wss://testnet.binancefuture.com/ws/...` or `wss://fstream.binance.com/ws/...` based on `Settings.mode` (the config is constructed with `mode=` from `Settings`). Actually, simpler: `BinanceClientConfig` takes a `mode: str` arg in its constructor (default `"testnet"`); the URL derivation is local to the config. The runner passes `config.binance.mode` when building the config.
   - Update `BinanceClient.__init__` to drop the `testnet: bool` kwarg; the WS URL builder reads `self.config.mode`.
   - Update `BinanceWebSocketClient.__init__` similarly.
   - Tests: `tests/unit/test_binance_config.py` — rewrite the per-mode env-binding tests; the new tests assert `api_key` binds from `BINANCE_API_KEY` only, and `ws_url` resolves correctly for `mode="testnet"` and `mode="live"`. The prior `testnet_api_key` / `live_api_key` env binding tests are deleted. **Coverage target:** ≥80% on the new fields.
   - Pre-flight: `rg "testnet_api_key|live_api_key" src/ tests/` returns 0 matches after this step (the four fields are gone).

3. **`DatabaseConfig` collapses to single direct `host` / `port` fields.**
   - `src/infra/db.py`: remove `testnet_host` / `testnet_port` / `testnet_db_name` / `live_host` / `live_port` / `live_db_name` (6 fields) and the `testnet: bool` flag. Promote `testnet_host` / `testnet_port` (or `live_host` / `live_port`, picked by `MODE`) to direct `host` / `port` fields bound from `DATABASE_HOST` / `DATABASE_PORT`. The `name` and `url` `@property` views stay.
   - The `mode: str = "testnet"` arg is added to `DatabaseConfig.__init__` (or the config is constructed from `Settings` which already has `mode`).
   - Update all callers (`src/runner.py::_build_core_resources`, scripts, tests) to pass the new single host/port.
   - Tests: `tests/unit/infra/test_db_config.py` (new, ~50 LOC) — assert that `DatabaseConfig(host="x", port=5432, mode="testnet")` and `DatabaseConfig(host="y", port=5433, mode="live")` produce the expected `url`. The prior per-mode env-binding tests are deleted.
   - Pre-flight: `rg "testnet_host|live_host|testnet_port|live_port" src/ tests/` returns 0 matches after this step.

4. **`RedisConfig` collapses to single direct `host` / `port` fields.**
   - `src/infra/redis_client.py`: same shape as DatabaseConfig. Remove `testnet_host` / `testnet_port` / `live_host` / `live_port` (4 fields) and the `testnet: bool` flag. Promote to direct `host` / `port` fields bound from `REDIS_HOST` / `REDIS_PORT`. The `url` `@property` view stays.
   - Tests: `tests/unit/infra/test_redis_config.py` (new, ~30 LOC) — same shape as the db test.
   - Pre-flight: `rg "testnet_host|live_host" src/infra/redis_client.py` returns 0 matches.

5. **`TelegramConfig` gains `testnet_*` + `live_*` parallel sets + `mode` + `active()`.**
   - `src/utils/config.py`: replace the 4 single fields (`bot_token`, `api_id`, `api_hash`, `chat_id`) with 8 fields: `testnet_bot_token`, `testnet_api_id`, `testnet_api_hash`, `testnet_chat_id`, `live_bot_token`, `live_api_id`, `live_api_hash`, `live_chat_id`. Add `mode: str = "testnet"` (binds from `MODE`). Add a small `ActiveTelegramCreds` model (4-tuple of `bot_token` / `api_id` / `api_hash` / `chat_id`). Add `TelegramConfig.active() -> ActiveTelegramCreds` that returns the active set based on `self.mode`.
   - The env-var binding is the existing `env_prefix = "TELEGRAM_"`, so the new fields bind from `TELEGRAM_TESTNET_BOT_TOKEN`, `TELEGRAM_LIVE_BOT_TOKEN`, etc.
   - Tests: `tests/unit/test_telegram_config.py` (new, ~80 LOC) — assert that `TelegramConfig(mode="testnet").active()` returns the testnet tuple, `TelegramConfig(mode="live").active()` returns the live tuple; assert env-var binding for the new fields.
   - Update `tests/integration/conftest.py::testnet_binance_futures_client` (which uses `BinanceRestClientConfig` with both `testnet_*` and `live_*` mirror sets) to collapse to the new single set.

6. **`TelegramBot` reads `config.active()`.**
   - `src/telegram_bot/bot.py::TelegramBot.__init__`: replace `config.bot_token` / `config.api_id` / `config.api_hash` with the 4-tuple from `config.active()`. Pass the active values to `pyrogram.Client(...)`. Use `active.chat_id` in `on_position_update` + `on_telegram_notification` (replace `self.config.chat_id`).
   - Tests: `tests/unit/test_telegram_bot_consumer.py` — the bot construction tests now pass a `TelegramConfig(mode="testnet")` and assert the testnet creds are read; add a sibling test that asserts the live creds are read when `mode="live"`.

7. **Env-var template rewrite.**
   - `.env.template`: drop the per-mode double env vars (`BINANCE_TESTNET_API_KEY` + `BINANCE_LIVE_API_KEY`; `DATABASE__TESTNET_HOST` + `DATABASE__LIVE_HOST`; `REDIS__TESTNET_HOST` + `REDIS__LIVE_HOST`; the old single `TELEGRAM_BOT_TOKEN` etc.). Add `MODE=testnet` (default). Add a comment block at the top: "T-034: per-mode env vars removed; use `MODE=testnet` or `MODE=live` to select the active set. See `docs/adrs/adr-011-one-image-per-mode.md`."
   - `.env.staging.tmpl` + `.env.production.tmpl`: same rewrite.
   - `tests/conftest.py::test_env` dict: drop the per-mode double env vars; add `MODE=testnet`; the testnet creds are the only set (the live creds are gone from the test fixture — the test environment is always testnet).

8. **Runner plumbing reads the static `Settings.mode`.**
   - `src/runner.py`: `Runner.__init__` reads `self.mode = Mode.from_settings(config)` — wait, `Mode` is going away in T-034c. For T-034b, the runner reads the static `Settings.mode` (no `Mode` enum value mutation; the `Mode` enum still exists as a read-only value for now). Concretely: `self.mode: str = config.mode` (just a string). The `switch_mode` body still works because it flips the `testnet: bool` flags on the configs; after T-034b those flags are gone, so `switch_mode` is non-functional until T-034c deletes it. **The T-034b code path must NOT call `switch_mode` (it would crash).** The T-034a planning is explicit: T-034b is a behaviour-preserving refactor of the *config model*; `switch_mode` still compiles and still passes its unit tests if the configs were kept compatible. The cleanest path: in T-034b, the configs gain a no-op shim `testnet: bool` field that defaults to `True` and is ignored — `Runner.switch_mode` is preserved in shape but does nothing useful (the configs' `host` / `port` are already direct; the flag flip has no effect). `switch_mode` is then deleted in T-034c.
   - This is the only "ugly" step in T-034b. Alternative: delete `switch_mode` now and accept the loss of the testnet/live unit test coverage until T-034c adds the new no-switch-mode tests. The plan default is the shim (preserves the T-034a claim that T-034b is behaviour-preserving). The implementation slice can choose the clean path if the shim is too awkward.
   - Tests: `tests/unit/test_runner_switch_mode.py` — the file is preserved through T-034b (it still compiles because the configs' `testnet: bool` shim exists) and deleted in T-034c. The T-034b tests verify that `Runner.switch_mode` is a no-op (the flag flips on the shim, but the `host` / `port` are already direct and don't read the flag).

9. **Validation + docs (T-034b close).**
   - `make lint && make type-check && make test-unit` all green.
   - Coverage ≥80% on changed lines (per AGENTS.md / SCOPE SLO).
   - `rg "testnet_api_key|live_api_key|testnet_host|live_host|testnet_port|live_port|testnet_db_name|live_db_name" src/` returns 0 matches.
   - `rg "BINANCE_TESTNET_API_KEY|BINANCE_LIVE_API_KEY|DATABASE__TESTNET_HOST|DATABASE__LIVE_HOST|REDIS__TESTNET_HOST|REDIS__LIVE_HOST" src/ tests/ .env*` returns 0 matches (env templates are rewritten).
   - `rg "settings.binance.testnet|settings.database.testnet|settings.redis.testnet" src/ tests/` returns 0 matches (the per-config `testnet: bool` flags are gone).
   - HANDOFF refresh per §4 schema (T-034b Active Task row, Decisions Made additions, Status Summary row, Next Steps re-prioritised for T-034c).
   - Pre-flight: `rg "Mode\.from_testnet|Mode\.TESTNET|Mode\.LIVE" src/ tests/` still returns matches (the `Mode` enum is still in place; T-034c deletes it).

**Acceptance (full criteria; from TRACKER.md T-034b):**
- `BinanceClientConfig` has a single `api_key` / `api_secret` field bound from `BINANCE_API_KEY` / `BINANCE_API_SECRET`. The 4 prior fields (`testnet_api_key` / `testnet_api_secret` / `live_api_key` / `live_api_secret`) are deleted.
- `DatabaseConfig` has direct `host` / `port` / `name` fields bound from `DATABASE_HOST` / `DATABASE_PORT` / `DATABASE_NAME`. The 6 prior per-mode fields and the `testnet: bool` flag are deleted.
- `RedisConfig` has direct `host` / `port` fields bound from `REDIS_HOST` / `REDIS_PORT`. The 4 prior per-mode fields and the `testnet: bool` flag are deleted.
- `TelegramConfig` carries 8 fields (`testnet_bot_token`, `testnet_api_id`, `testnet_api_hash`, `testnet_chat_id`, `live_bot_token`, `live_api_id`, `live_api_hash`, `live_chat_id`) + a `mode: str = "testnet"` field + an `active()` helper.
- `TelegramBot.__init__` reads `config.active()` and passes the result to `pyrogram.Client(...)` + `send_message(chat_id=...)`.
- `Settings.mode: str = "testnet"` binds from `MODE` env var.
- Env-var templates (`.env.template`, `.env.staging.tmpl`, `.env.production.tmpl`) rewritten: per-mode double env vars gone, `MODE=testnet` (or `live`) is the switch.
- `tests/conftest.py` + `tests/integration/conftest.py` env dicts updated; new tests for `TelegramConfig.active()` + `DatabaseConfig` + `RedisConfig` env binding; `tests/unit/test_binance_config.py` rewritten for the single-set model.
- `make lint && make type-check && make test-unit && make test-integration` all green.
- Coverage ≥80% on changed lines.
- Pre-flight greps: `rg "testnet_api_key|live_api_key|testnet_host|live_host|testnet_port|live_port" src/ tests/` returns 0; `rg "BINANCE_TESTNET_API_KEY|BINANCE_LIVE_API_KEY" .` returns 0 (env templates rewritten); `rg "settings.binance.testnet|settings.database.testnet|settings.redis.testnet" src/ tests/` returns 0.

#### T-034c (S3) — Runner + Telegram UI simplification (next+1 session)

The actual breaking change. Order within T-034c:

1. Delete `class Mode(Enum)` from `src/runner.py`.
2. Delete `class RunnerBusy(Exception)` from `src/runner.py`.
3. Delete `Runner._mode_lock` from `Runner.__init__`.
4. Delete `Runner.mode: Mode = Mode.from_testnet(config.binance.testnet)` (replace with nothing — the runner has no "current mode" property).
5. Delete `async def switch_mode(self, testnet: bool) -> bool` (the whole ~120 LOC body, `src/runner.py:573-696`).
6. Delete `from src/runner import Mode, RunnerBusy` imports (from `tests/unit/test_runner_switch_mode.py` and any other file that imports them).
7. Delete the `Mode` enum shim fields on `BinanceClientConfig` / `DatabaseConfig` / `RedisConfig` (the `testnet: bool` no-op shim from T-034b is deleted; the configs are pure direct fields).
8. Delete `handle_switch_mode` + `handle_mode_status` from `src/telegram_bot/handlers.py` (~50 LOC each).
9. Delete the `[🧪 Testnet | 🔄 Switch to …]` row + `_get_mode_label` from `src/telegram_bot/keyboards.py` (~20 LOC).
10. Remove `testnet: bool` arg from `get_main_keyboard()`.
11. Delete the `/mode` command registration + the `^🔄 Switch to .*` regex + the `^🧪 Testnet$|^💰 Live$` regex from `src/telegram_bot/bot.py::_register_handlers`.
12. Remove the `"/mode - Switch between testnet and live trading\n"` line from `handle_help`.
13. Update all `get_main_keyboard(testnet=...)` callers (in `handlers.py` and `bot.py: _handle_start` / `_handle_stop`) to call without arg.
14. Delete `tests/unit/test_runner_switch_mode.py` (~600 LOC).
15. Add `tests/unit/test_runner_no_switch_mode.py` static-guard test (~40 LOC) asserting `src/runner.py` does not contain the strings `"switch_mode"`, `"Mode.TESTNET"`, `"Mode.LIVE"`, or `"RunnerBusy"`.
16. `make lint && make type-check && make test-unit && make test-integration` all green.
17. Pre-flight: `rg "switch_mode|Mode\.TESTNET|Mode\.LIVE|RunnerBusy|_mode_lock" src/ tests/` returns 0 matches (the static-guard test asserts this in CI).
18. HANDOFF refresh per §4 schema.

#### T-034d (S4) — One image, two env files (compose + Makefile + env templates) (this session)

The deploy-visible change. Per **ADR-012** (one image, two env files; supersedes ADR-011 § D1 only — D2-D8 preserved): single `trading-engine:<sha>` image used by both `app-testnet` and `app-live` services; per-service `env_file:` (`.env.testnet` / `.env.live`) carries `MODE=testnet|live` + the service's creds; `Dockerfile` is unchanged (no per-mode Dockerfile); `make build` produces the single image. The earlier T-034d plan that called for `Dockerfile.base` + `Dockerfile.testnet` + `Dockerfile.live` is superseded by the operator's "one image, two env files" instinct; the image is byte-identical except for `MODE`, so the two-image model was over-claimed.

Order within T-034d (one cohesive code commit; per-ADR-012 this is the deploy-visible half of T-034):

1. `docker-compose.yml`: rename `app:` service to `app-testnet:`; `env_file: - .env.testnet`; `MODE=testnet` in the env file; `DATABASE_HOST=timescaledb-testnet` + `REDIS_HOST=redis-testnet` in the env file; testnet Telegram creds in the env file. Port `8000:8000`.
2. `docker-compose.yml`: add `app-live:` service; same `trading-engine:<sha>` image; `env_file: - .env.live`; `MODE=live` in the env file; `DATABASE_HOST=timescaledb-live` + `REDIS_HOST=redis-live`; live Telegram creds. Port `8001:8000`.
3. `docker-compose.yml`: split `migration:` into `migration-testnet:` + `migration-live:`, each running once and pointing only at its own DB (the migration service uses `service_completed_successfully` to block its `app-*` service). `scripts/migrate.py` already supports single-URL mode (it skips a DB whose `ALEMBIC_<MODE>_URL` is unset), so no script change.
4. `docker-compose.yml`: drop the per-mode double env var block (the `DATABASE__TESTNET_HOST` / `DATABASE__LIVE_HOST` / `REDIS__TESTNET_HOST` / `REDIS__LIVE_HOST` lines that the original `app:` service carried). The per-service env file replaces them.
5. `docker-compose.prod.yml`: same split. `trading-engine-blue` → `trading-engine-testnet` (port 8000, env_file: .env.testnet, MODE=testnet); `trading-engine-green` → `trading-engine-live` (port 8001, env_file: .env.live, MODE=live). Drop the nginx LB (per `AGENTS.md` repo-layout note). Drop the per-mode double env var block. Drop the `green` profile + `DEPLOYMENT_COLOR` labels. Both services use the same `image: ${DOCKER_REGISTRY}/trading-engine:${APP_VERSION}` (or a per-service tag if the operator wants per-mode canary in CI — but the simpler model is one image, two services).
6. Makefile: `make build` (single image, replaces `make build-testnet` / `make build-live`); `make docker-up` (testnet default); `make docker-up-testnet` (full testnet stack: infra + migration + app-testnet); `make docker-up-live` (full live stack); `make docker-up-both`; `make docker-down-*` split; `make db-migrate-testnet` + `make db-migrate-live` (split from the single `make db-migrate`); `make dev-start-testnet` + `make dev-start-live` + `make dev-start-both` (new for dev hot-reload).
7. Env templates: delete `.env.template` (single, superseded by the per-mode siblings); create `.env.testnet.template` (MODE=testnet, testnet creds, testnet DB/Redis host defaults); create `.env.live.template` (MODE=live, live creds, live DB/Redis host defaults). `.env.staging.tmpl` + `.env.production.tmpl` stay as-is (they were already single-set per the T-034b rewrite; verify MODE is present).
8. `tests/integration/test_docker_compose_config.py`: update `_app_services` helper to find `app-testnet` + `app-live` (dev) or `trading-engine-testnet` + `trading-engine-live` (prod) instead of the single `app` or `trading-engine-*` (blue/green). Update `test_per_mode_db_hosts_present` to assert `DATABASE_HOST` / `DATABASE_PORT` per service + the per-service infra binding (e.g., `app-testnet` → `timescaledb-testnet`, `app-live` → `timescaledb-live`); drop the `DATABASE__TESTNET_*` / `DATABASE__LIVE_*` assertions.
9. `tests/integration/conftest.py:20-25` back-compat fallback (`os.getenv("BINANCE_API_KEY") or os.getenv("BINANCE_TESTNET_API_KEY", "")`): **removed** — T-034d rewrites the prod compose + the env templates, so the operator's local `.env` should be migrated to the canonical names at the same time. The operator action is: rename `BINANCE_TESTNET_API_KEY` → `BINANCE_API_KEY` + `BINANCE_TESTNET_API_SECRET` → `BINANCE_API_SECRET` in the local `.env`.
10. Update 3 integration test docstrings referencing old env var names: `tests/integration/test_binance_futures_client_integration.py` (lines 6-7), `tests/integration/test_market_collector_integration.py` (lines 12-13), `tests/integration/test_market_collector_prefetch_integration.py` (lines 16-17). Update `tests/conftest.py:33` comment about the old env var names.
11. `AGENTS.md`: drop `Dockerfile.testnet` + `Dockerfile.live` lines (repo layout); drop `build-testnet` + `build-live` lines (commands); add `make build` (single image). Update the anti-pattern block to reference ADR-012 (already done in the docs commit).
12. `docker compose -f docker-compose.yml config` valid for both `app-testnet` and `app-live` services.
13. `make lint && make type-check && make test-unit && make test-integration` all green.
14. HANDOFF refresh per §4 schema. Update the "Operational Runbook" section to mention the new two-service ops model: `docker logs trading_app_testnet` for testnet, `docker logs trading_app_live` for live.

**Operator action before T-034d deploy** (per ADR-012 "Deploy sequence" step 1): create a second Telegram bot via BotFather; record the testnet and live bot tokens, API IDs/hashes, and chat IDs. Each env file carries only its own bot's creds.

**Operator action at the same time** (per T-034d step 9): rename `BINANCE_TESTNET_API_KEY` → `BINANCE_API_KEY` + `BINANCE_TESTNET_API_SECRET` → `BINANCE_API_SECRET` in the local `.env` (the back-compat fallback in `tests/integration/conftest.py` is removed).

---

## Session Priorities

**Must complete (P0):**
- T-039a (S1) — Planning + ADR-015 + docs + tracker + AGENTS.md + env templates (this session). **Status: 🔵 in progress this session.** Per ADR-015 (env-var-only dry-run; the operator pivoted from the original Telegram-toggle proposal in-session; the pivot is reflected in the new D1 + D5 + the 6-sub-task T-039 sequence): `dry_run: bool = False` on `ExecutionConfig` binds from `EXECUTION__DRY_RUN` env var or `execution: {dry_run: true}` in the YAML; **startup-only, no runtime mutation** (no `Runner.set_dry_run` dispatcher, no `set_dry_run` setter on any component, no Telegram UI, no flip-ON guard); the execution engine `_execute_leg` + `_rollback` short-circuit on `dry_run=true` (loud startup banner at `__init__` time); the position manager `create_position` / `close_position` / `_store_pnl_in_redis` / `_cleanup_redis_pnl` short-circuit on `dry_run=true` (build `Position` in memory; publish `positions:opened` / `positions:closed` events normally); the `PositionReconcilerJob` skips alert publishing on `dry_run=true` (the `account_info` + `futures_position_information` calls are still made for metrics visibility); the operator changes the mode by editing the env file and restarting the container. The new ADR-015 (~600 LOC; 5 binding decisions D1-D5 + ≥10 alternatives considered + compliance + references) replaces the original ADR-015 (Telegram-toggle design); the operator's review of the original pivot in-session decided the simpler env-var-only model is worth more than the runtime convenience. The static-guard test `tests/unit/test_runner_no_runtime_dry_run.py` (new; mirrors `tests/unit/test_runner_no_switch_mode.py` from ADR-011 / ADR-012) pins the no-runtime-mutation invariant. Steps: (1) write ADR-015 (env-var-only design; replaces the original Telegram-toggle design); (2) update SCOPE dry-run bullet; (3) update DESIGN § 0 + new § 13.7 + Changelog bumped to 2.11; (4) update AGENTS anti-pattern block (2 new rules: no runtime mutation of `dry_run`; per-strategy dry-run is out of scope); (5) the `feature/t-039-dry-run` branch is already cut from `main` at `6638f92`; (6) update `.env.testnet.template` + `.env.live.template` (new `EXECUTION__DRY_RUN=false` line + comment block citing ADR-015 D1); (7) refresh HANDOFF per §4; (8) pre-flight greps; (9) `make lint && make type-check && make test-unit` all green. Validation: `make test-unit` 858/858 unchanged (T-039a is docs-only); `make type-check` 267 errors unchanged; `make lint` 0 new errors; pre-flight greps clean (`rg "set_dry_run" src/` returns 0 matches; `rg "EXECUTION__DRY_RUN" src/ tests/` returns matches only in `config.py` + new test files + env templates; `rg "BTN_DRY_RUN" src/` returns 0 matches; `rg "handle_dry_run" src/` returns 0 matches).

**Done (✅):**
- T-038a (S1) — planning + ADR-014 + docs + tracker (docs-only). ✅ shipped in `19f521e` + `023f470` (T-038 was a previous task).
- T-038b (S2) — `PauseLevel` enum + `set_pause_level` + `process_pair` gating. **✅ shipped in this session.**
- T-038c (S3) — `Runner.set_pause_level` dispatcher. **✅ shipped in this session.**
- T-038d (S4) — Telegram UI: submenu + 3-way per-strategy button + handlers + status display. **✅ shipped in this session.**
- T-038e (S5) — final pre-flight + HANDOFF refresh. **✅ shipped in this session.** T-038 is ✅ 100% merged to `main` via PR #86 (commit `6638f92`).
- T-034b (S2) — config + Settings simplification. **✅ 8 commits pushed.** (T-034 was a previous task.)
- T-034c (S3) — Runner + Telegram UI simplification. **✅ 1 commit pushed in `7399567`.** (T-034 was a previous task.)
- T-034d (S4) — One image, two env files (compose + Makefile + env + tests). **✅ done.** (T-034 was a previous task.)

**Could complete if time (P3):**
- T-039b-f code slices (5 slices; ~22 new unit tests across 4 new test files; T-039b = execution engine, T-039c = position manager, T-039d = position reconciler + Runner wiring, T-039e = static-guard test + coverage check, T-039f = final pre-flight + HANDOFF refresh).
- T-027 / T-031 / T-032 PR push (each is a PR-ready branch that just needs to be pushed + CI-linked).

**Anti-patterns to avoid (per methodology §11):**
- ❌ Bundling T-039 (5 code slices) into one mega-commit. Per git-workflow skill: "Mixing refactor + feature in the same commit". T-039b/c/d/e/f are split into 5 commits: execution engine + position manager + position reconciler + static-guard test + final pre-flight.
- ❌ Re-introducing a `set_dry_run` setter on any component. The no-runtime-mutation invariant is structural (D5); re-introducing a setter would require a new ADR that supersedes ADR-015 D1 + D5.
- ❌ Re-introducing a `Runner.set_dry_run` dispatcher + a Telegram UI + a `/dry_run` slash command. The original D4 + D5 proposal was rejected by the operator in favour of the simpler env-var-only model; re-introducing the runtime toggle would require a new ADR that supersedes ADR-015 D5.
- ❌ Re-introducing per-strategy dry-run. The `dry_run` flag is global by design (D1); re-introducing per-strategy would require a new ADR that supersedes ADR-015 D1.
- ❌ Skipping the static-guard test in `tests/unit/test_runner_no_runtime_dry_run.py` — it enforces the no-runtime-mutation invariant that ADR-015 D5 binds.
- ❌ Mutating `dry_run` at runtime from any caller (the Telegram bot, the strategies, the position manager, the position reconciler, the runner). The field is env-var-bound and immutable at runtime per ADR-015 D1 + D5.
- ❌ Opening the PR before T-039a lands (T-039a is docs-only; T-039b-f are the code commits; the PR-worthy commits are T-039a + T-039b-f combined, or 6 separate PRs if the operator prefers).

## Context for This Session

**What happened in the T-034a planning slice (this session, just done):**
- ADR-011 written at `docs/adrs/adr-011-one-image-per-mode.md` (~280 LOC, 8 binding decisions).
- TRACKER T-034 entry added with 4 sub-tasks T-034a/b/c/d.
- SCOPE § "Per-mode deployment" replaces § "Switching Modes" (binding under ADR-011).
- DESIGN § 0 Decision Log gains ADR-011 row; § 11.1 rewritten; version bumped to 2.8.
- HANDOFF refreshed per §4: T-034 in Active Task; ADR-011 decisions in Decisions Made; per-mode deploy sequence in Next Steps; Status Summary gains T-034 row.
- AGENTS.md gains new anti-pattern rule + commands + repo layout updates.
- This `docs/todo.md` created for the T-034b per-session work plan (granular per-step breakdown).

**Current blockers/dependencies:**
- T-033 needs to land first (commit + push + PR merge) so the runner state is clean for the T-034b/c/d changes. The T-034b branch (`refactor/t-034-one-image-per-mode`) is cut from `main` after T-033 lands.
- T-027 / T-031 / T-032 PRs are independent and can land in parallel; they don't touch the per-mode code paths.

**Environment notes:**
- Local docker daemon assumed running; Redis is **not** running in this dev environment (the pre-existing `test_consumer_group_isolation` failure is the symptom).
- `tests/conftest.py` currently sets the per-mode double env vars; the T-034b step 7 rewrites this to a single set + `MODE=testnet`.
- The current `BinanceClient.__init__` rejects `your_*` and empty strings (T-019 § D3). The T-034b step 2 keeps this guard on the new single `api_key` field.
- The current `Mode` enum is `class Mode(Enum)` with `TESTNET` / `LIVE` and `from_testnet(bool)` / `testnet` / `db_suffix` accessors. T-034c deletes this whole class.

---

## Success Criteria for T-034b (next session)

By end of the next session, we should have:
- [x] `BinanceClientConfig` collapses to single `api_key` / `api_secret` field (T-034b step 2) — done in `ddea034`
- [x] `DatabaseConfig` collapses to single direct `host` / `port` / `name` fields (T-034b step 3) — done in `73049d8`
- [x] `RedisConfig` collapses to single direct `host` / `port` fields (T-034b step 4) — done in `2a8a46f`
- [x] `TelegramConfig` carries 4 single fields (`bot_token` / `api_id` / `api_hash` / `chat_id`) bound from `TELEGRAM_BOT_TOKEN` / `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` / `TELEGRAM_CHAT_ID` (T-034b step 5) — code-complete, commit pending this session (revert of `cf02820`'s 8-field design)
- [x] `TelegramBot` reads `config.bot_token` / `config.api_id` / `config.api_hash` / `config.chat_id` directly (T-034b step 6) — done in `c6549e5` (combined with step 5 redesign + step 7)
- [x] Env-var templates rewritten (T-034b step 7) — done in `c6549e5`
- [x] Runner plumbing reads static `Settings.mode` (T-034b step 8) — done in `e615dd6`
- [x] `make lint && make type-check && make test-unit` all green; pre-flight greps clean (0 matches on tracked files for the per-mode config fields, legacy env var names, and shim reads); HANDOFF + TRACKER refresh per §4 / §5 (T-034b step 9) — done in `308d2c6`
- [x] T-034c — `class Mode` enum + `class RunnerBusy` + `Runner._mode_lock` + `self.mode: Mode = ...` + `async def switch_mode` (~120 LOC body) all deleted from `src/runner.py`; `testnet: bool` shim deleted from `BinanceClientConfig` / `DatabaseConfig` / `RedisConfig`; `_get_mode_label()` + the first row of `get_main_keyboard` deleted from `keyboards.py`; `handle_switch_mode` + `handle_mode_status` + `_get_mode_label` import + `/mode` help line deleted from `handlers.py`; `/mode` command + `^🧪 Testnet$|^💰 Live$` + `^🔄 Switch to .*` regexes deleted from `bot.py::_register_handlers`; 6 operator scripts + 2 YAML configs + 4 integration tests + 5 unit test files updated; `tests/unit/test_runner_switch_mode.py` (659 LOC) deleted; new `tests/unit/test_runner_no_switch_mode.py` (7 static-guard tests) created; 26 files, 119 insertions, 1080 deletions; `make test-unit` 730/730; `make type-check` 281 errors (-1 net); 0 new E501s in touched files; pre-flight greps clean — code-complete, commit pending this session
- [x] `Settings.mode` + `MODE` env binding (T-034b step 1) — done in `f9f5b22`
- [ ] Runner plumbing reads static `Settings.mode` (T-034b step 8, with the `Mode` enum shim preserved until T-034c)
- [ ] `make lint && make type-check && make test-unit && make test-integration` all green
- [ ] Pre-flight greps: `rg "testnet_api_key|live_api_key|testnet_host|live_host|testnet_port|live_port" src/ tests/` → 0
- [ ] Pre-flight greps: `rg "BINANCE_TESTNET_API_KEY|BINANCE_LIVE_API_KEY|DATABASE__TESTNET_HOST|DATABASE__LIVE_HOST|REDIS__TESTNET_HOST|REDIS__LIVE_HOST" .` → 0
- [ ] HANDOFF + TRACKER refresh per §4 / §5

---

## Time Boxing

**Estimated breakdown for T-034b (next session):**
- Step 1 (Settings.mode + env binding): ~10 min
- Step 2 (BinanceClientConfig): ~30 min
- Step 3 (DatabaseConfig): ~20 min
- Step 4 (RedisConfig): ~15 min
- Step 5 (TelegramConfig): ~30 min
- Step 6 (TelegramBot reads active()): ~20 min
- Step 7 (env templates): ~15 min
- Step 8 (Runner plumbing): ~20 min
- Step 9 (validation + docs): ~30 min
- Buffer for cross-doc consistency + commit per step: ~30 min
- **Total:** ~220 min (~3.5 hours). Realistic in a single session.

**Estimated breakdown for T-034c (next+1 session):**
- 15 small steps; ~½ day total. Most are delete-only.

**Estimated breakdown for T-034d (next+2 session):**
- 14 small steps; ~1 day total. Mostly docker / Makefile work.

---

## Time Boxing (T-039)

**Estimated breakdown for T-039a (this session, planning slice; env-var-only pivot):**
- Step 1 (ADR-015 rewrite from Telegram-toggle to env-var-only): ~30 min
- Step 2 (SCOPE update): ~5 min
- Step 3 (DESIGN update + Changelog): ~10 min
- Step 4 (AGENTS update; replace runtime-mutation rule with no-runtime-mutation rule): ~5 min
- Step 5 (branch already cut): ~0 min (cut earlier in this session)
- Step 6 (env templates; update comment blocks to reflect env-var-only model): ~5 min
- Step 7 (HANDOFF refresh; T-039 Active Task + D1-D5 Decisions + Status Summary + Risks): ~5 min
- Step 8 (TRACKER final pre-flight + T-039 entry rewrite from 8 sub-tasks to 6 sub-tasks): ~5 min
- Step 9 (todo.md rewrite from Telegram-toggle detailed plan to env-var-only detailed plan): ~10 min
- Step 10 (lint + type-check + test-unit): ~3 min
- Buffer for cross-doc consistency + commit: ~10 min
- **Total:** ~90 min (~1.5 hours). Realistic in a single session. **No code changes in T-039a.**

**Estimated breakdown for T-039b (next session, execution engine):**
- 1 cohesive code commit; ~½ day total. The new `dry_run` field on `ExecutionConfig` (binds from `EXECUTION__DRY_RUN`) + the new `_execute_leg_dry_run` helper + the new `_rollback` short-circuit + the new loud startup banner at engine `__init__` + the new `dry_run_simulated_orders` Prometheus counter + **no `set_dry_run` setter on the engine** + ~10 new unit tests. Pre-flight greps clean; static-guard test pins the paper-engine-unaffected regression.

**Estimated breakdown for T-039c (next+1 session, position manager):**
- 1 cohesive code commit; ~½ day total. The new `dry_run` constructor arg on `HybridPositionManager` + `InMemoryPositionManager` + the create/close/persistence short-circuits + **no `set_dry_run` setter on the manager** + ~8 new unit tests. Pre-flight greps clean.

**Estimated breakdown for T-039d (next+2 session, position reconciler + Runner wiring):**
- 1 cohesive code commit; ~¼ day total. The skip-alerts-when-dry-run guard + the new `dry_run` constructor arg on `PositionReconcilerJob` + the new `dry_run` reads at `Runner._setup` (passed to `init_position_manager` + `PositionReconcilerJob`) + **no `Runner.set_dry_run` dispatcher** + ~3 new unit tests. Pre-flight greps clean.

**Estimated breakdown for T-039e (next+3 session, static-guard test + coverage check):**
- 1 cohesive commit; ~¼ day total. Just the static-guard test (1 new test file) + the coverage check; no new code beyond the static-guard test. Verifies ≥80% on touched lines per `docs/SCOPE.md` SLO.

**Estimated breakdown for T-039f (next+4 session, final pre-flight + HANDOFF):**
- 1 cohesive commit; ~¼ day total. Final pre-flight greps + `make test-unit && make type-check && make lint` + HANDOFF refresh per §4. The T-039 PR is ready to push once `gh` API access is restored.

---

## Relationship to Other Documents

- **tracker.md** — T-039 status (⚪ Not started; this planning slice), sub-tasks a–h, v1.43 changelog row
- **handoff.md** — Active Task = T-039, Decisions Made cites ADR-015, Next Steps reprioritised with T-039a at the top, Status Summary gains T-039 row
- **scope.md** — new "Dry-run mode for safe live testing" bullet (binding under ADR-015)
- **design.md** — § 0 Decision Log gains ADR-015 row; new § 13.7 (Dry-run mode subsection); Changelog bumped to 2.11
- **adrs/adr-015-dry-run.md** — Binding ADR (methodology §14); 5 binding decisions D1-D5
- **AGENTS.md** — 2 new anti-pattern rules: (a) no `engine.config.dry_run = ...` / `manager.dry_run = ...` reach-in from non-runner callers; (b) `Runner.set_dry_run` is global-only — per-strategy dry-run is out of scope
- **methodology §3, §4, §5, §6, §14** — session protocol, handoff schema, task format, DoD gates, ADRs

---

## Changelog

| Date       | Version | Changes                                                                                                          | Author |
|------------|---------|-------------------------------------------------------------------------------------------------------------------|--------|
| 2026-06-22 | 3.1     | **T-039a (planning slice) shipped this session** (TRACKER + todo.md only; no code; no branch cut yet — T-038 commit must land first). New T-039 entry in TRACKER (1.43) + new T-039 active-task section in todo.md. T-039 — [feature] Dry-run mode (live data, no orders, no persistence) (ADR-015). New `dry_run: bool = False` field on `ExecutionConfig` (orthogonal to `execution_mode`; binds from `EXECUTION__DRY_RUN` env var). Composes with `execution_mode`: `exchange + dry_run=true` is the new "live data, no orders" mode; `exchange + dry_run=false` is the current real-live default; `paper + dry_run=true` is a self-contained simulation with `[DRY-RUN]` log markers; `paper + dry_run=false` is the current `paper` default. The execution engine is the order-placement boundary; the position manager is the persistence boundary; the risk manager stays armed; `Runner.set_dry_run(enabled)` is the single dispatcher (runtime-mutable per operator request — diverges from the original "startup-only" proposal, matches the T-038 `Runner.set_pause_level` dispatcher pattern). Telegram UI: `🧪 Dry-Run` row in main keyboard + `🧪 DRY` header badge when on + two-tap confirm + `/dry_run on|off|status` slash command. **No DB migration; no new column; no new Redis stream; no new env var (reuses `EXECUTION__DRY_RUN`); no new module under `src/`**; **no per-strategy dry-run** (global only). Branch: `feature/t-039-dry-run` to be cut from `main` after T-038 lands. 8 sub-tasks T-039a-h; ~55 new unit tests planned across 6 new test files. | Dev    |
| 2026-06-20 | 3.0     | **T-034d ✅ 100% code-complete (2 commits `104ffee` docs + `c1895fb` code this session). T-034 ✅ 100%** (T-034a/b/c/d all done; 12 commits on `refactor/t-034-one-image-per-mode` ahead of `main`). Code commit `c1895fb` (12 files, 602 ins / 320 del): `docker-compose.yml` `app:` → `app-testnet:` (env_file: .env.testnet) + new `app-live:` (env_file: .env.live); `migration:` split into `migration-testnet:` + `migration-live:`; per-mode double env block dropped. `docker-compose.prod.yml` blue/green → `trading-engine-testnet` + `trading-engine-live`; nginx LB + per-mode double env block + `green` profile + `DEPLOYMENT_COLOR` labels dropped. Makefile: `make build` (single image, replaces build-testnet/build-live); per-mode `docker-up-*` + `db-migrate-*` + `dev-start-*` targets. `.env.template` deleted; `.env.testnet.template` + `.env.live.template` created. `tests/integration/test_docker_compose_config.py` updated (new `_app_services` + `_service_env` helpers + 2 new tests); `tests/integration/conftest.py` back-compat fallback removed; 3 integration test docstrings + `tests/conftest.py:33` comment updated. Validation: `make test-unit` 730/730; `make type-check` 281 errors; 0 new E501s in T-034d-touched files; `tests/integration/test_docker_compose_config.py` 11 passed + 1 skipped. Operator action: (1) create second Telegram bot; (2) migrate local `.env` (`BINANCE_TESTNET_API_KEY` → `BINANCE_API_KEY` + `BINANCE_TESTNET_API_SECRET` → `BINANCE_API_SECRET`). PR push pending `gh` API access (same blocker as T-034c). | Dev    |
| 2026-06-20 | 2.0     | **T-034d in progress this session.** New `docs/adrs/adr-012-one-image-two-env-files.md` (~280 LOC; supersedes ADR-011 § D1 only — D2-D8 preserved). ADR-011 Status field edited to `Superseded by ADR-012` (mechanical; D1 decision text immutable per methodology §14). T-034d plan rewritten: one image + two env files (no `Dockerfile.testnet` / `Dockerfile.live`; no `build-testnet` / `build-live`); `docker-compose.yml` `app:` → `app-testnet:` + new `app-live:` (per-service `env_file:`); `migration` split into per-mode; `docker-compose.prod.yml` blue/green → testnet/live + drop nginx; per-mode env templates (`.env.testnet.template` + `.env.live.template`); Makefile `make build` + per-mode targets; test_docker_compose_config.py + conftest back-compat fallback updates. Scope § Per-mode deployment rewritten. Design v2.9. AGENTS.md: dropped Dockerfile.testnet/live + build-testnet/live; anti-pattern rule updated to reference ADR-012. | Dev    |
| 2026-06-20 | 1.0     | Initial todo.md for T-034a planning slice (docs-only) + T-034b/c/d per-session work plans                        | Dev    |
| 2026-06-20 | 1.9     | T-034b step 9 (final pre-flight + HANDOFF refresh) ✅ pushed in `308d2c6`; T-034c (Runner + Telegram UI simplification — the actual breaking change) ✅ code-complete; 26 files, 119 insertions, 1080 deletions; 730/730 unit tests; 281 mypy errors (-1 net); 0 new E501s in touched files; pre-flight greps clean; session priorities + success checkboxes updated | Dev |
| 2026-06-20 | 1.8     | T-034b step 8 (Runner plumbing reads static `Settings.mode`) ✅ pushed in `e615dd6`; T-034b step 9 (final pre-flight + HANDOFF refresh) ✅ code-complete; session priorities + success checkboxes updated | Dev |
| 2026-06-20 | 1.7     | T-034b steps 5+6 redesign + step 7 ✅ pushed in `c6549e5`; T-034b step 8 (Runner plumbing reads static `Settings.mode`) ✅ code-complete; session priorities + success checkboxes updated | Dev |
| 2026-06-20 | 1.6     | T-034b steps 5+6 redesigned to 4 single fields (revert of `cf02820`'s 8-field design); T-034b step 7 (env-var template rewrite) ✅ code-complete; session priorities + success checkboxes updated | Dev |
| 2026-06-20 | 1.5     | T-034b steps 5+6 (TelegramConfig per-mode + TelegramBot reads active()) ✅ pushed in `cf02820`; T-034b step 7 (env-var template rewrite) ✅ code-complete; session priorities + success checkboxes updated | Dev |
| 2026-06-20 | 1.4     | T-034b step 4 (RedisConfig collapse) ✅ pushed in `2a8a46f`; T-034b steps 5+6 (TelegramConfig per-mode + TelegramBot reads active()) ✅ code-complete; session priorities + success checkboxes updated | Dev |
| 2026-06-20 | 1.3     | T-034b step 3 (DatabaseConfig collapse) ✅ pushed in `73049d8`; T-034b step 4 (RedisConfig collapse) ✅ code-complete; session priorities + success checkboxes updated | Dev |
| 2026-06-20 | 1.2     | T-034b step 2 (BinanceClientConfig collapse) ✅ pushed in `ddea034`; T-034b step 3 (DatabaseConfig collapse) ✅ code-complete; session priorities + success checkboxes updated | Dev |
| 2026-06-20 | 1.1     | T-034b step 1 (Settings.mode) ✅ done in `f9f5b22`; T-034b step 2 (BinanceClientConfig collapse) ✅ code-complete; session priorities + success checkboxes updated | Dev |
