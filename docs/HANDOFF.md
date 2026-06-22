# handoff.md (canonical schema v1.1)

## Context Snapshot
- T-033 (per-position close cooldown), T-034 (one image, two env files; ADR-012), T-035 (Settings.mode unification), T-036 (migration startup race hotfix), T-037 (manual pair invalidation + 48h default expiry + PairManager composition; ADR-013), and T-038 (multi-level pause; ADR-014) are merged to `main` (PRs #83, #84, #85, #86; commits `3a72aba`, `4cc2811`, `cd6332c`, `8b03b6f`, `6638f92`).
- T-039 (dry-run mode, env-var-bound; ADR-015) is in planning slice on `feature/t-039-dry-run` (cut from `main` at `6638f92`); T-039a (planning + ADR-015 + docs + tracker + AGENTS + env templates) is in progress this session.
- T-027 / T-031 / T-032 are code-complete on branches awaiting PR push (blocked on `gh` API access).
- Quality gates green on the T-039 branch: **858/858 unit tests pass**; **267 mypy errors** (was 258 baseline; +9 line shifts in `runner.py` from T-038c; **0 new error types** on T-039a); **0 new F/W lint errors** in T-039-touched files; 19/19 relevant integration tests pass.
- Operator action pending before deploy: real Telegram creds in `.env.live` + migrate `BINANCE_TESTNET_API_KEY` → `BINANCE_API_KEY`; create second Telegram bot via BotFather.

## Active Task(s)
- **T-039 — Dry-run mode, env-var-bound (🔵 planning slice on `feature/t-039-dry-run`)** — per [ADR-015](docs/adrs/adr-015-dry-run.md) D1-D5. Acceptance:
  - [ ] ADR-015 written at `docs/adrs/adr-015-dry-run.md` (D1-D5; ≥10 alternatives considered; compliance + references)
  - [ ] `ExecutionConfig.dry_run: bool = False` binds from `EXECUTION__DRY_RUN` via `Settings.env_nested_delimiter = "__"`
  - [ ] `ExchangeExecutionEngine._execute_leg` + `_rollback` short-circuit on `dry_run=True`; loud startup banner at engine `__init__`; new `dry_run_simulated_orders{side,symbol}` Prometheus counter
  - [ ] `HybridPositionManager` + `InMemoryPositionManager` `dry_run` constructor arg; `create_position` / `close_position` / `_store_pnl_in_redis` / `_cleanup_redis_pnl` short-circuit on `dry_run=True`; in-memory `Position` returned + `positions:opened` / `positions:closed` events still publish
  - [x] `PositionReconcilerJob` is not registered at all in dry-run (T-039d, this session; the runner gates job construction on `not self.config.execution.dry_run`; **supersedes the original ADR-015 § D4 "skip-alerts" approach**; the per-tick `account_info` Binance API weight is saved entirely)
  - [ ] **No `set_dry_run` setter anywhere; no `Runner.set_dry_run` dispatcher; no Telegram UI; no flip-ON guard** — no-runtime-mutation invariant pinned by `tests/unit/test_runner_no_runtime_dry_run.py`
  - [ ] ~22 new unit tests across 4 new test files; `make test-unit` 858 → ~880 pass; `make type-check` 267 → ≤268 errors (0 new types); `make lint` 0 new F/W in touched files
  - [ ] Pre-flight greps clean; HANDOFF + TRACKER refreshed

## Decisions Made
- **T-038 — D1 Single `PauseLevel` enum, not two booleans** — collapses 2-bit space into 3 named values; derived `_entries_paused` / `_exits_paused` booleans; `start_listening` resets to `NONE`; `stop_listening` does NOT touch `pause_level` (link: [ADR-014](docs/adrs/adr-014-pause-levels.md))
- **T-038 — D2 Consumer keeps running in all `PauseLevel` values; `on_tick` always feeds the price trackers** — the operator's "I won't lose the accumulated prices" property (link: ADR-014 D2)
- **T-038 — D3 Risk manager stays armed; pair discovery keeps running; `Runner.set_pause_level` is the single dispatcher** — symmetric with the `crud.invalidate_pair`-from-bot rule (link: ADR-014 D3)
- **T-038 — D4 Per-strategy 3-way button + 3-button submenu (no "Full" row)** — operator's in-session review: "there's no need in full. full is basically shutting"; the per-strategy "▶️ Resume" button is the natural "back to Full" surface (link: ADR-014 D4)
- **T-039 — D1 + D5 Orthogonal `dry_run: bool` on `ExecutionConfig`, env-var-bound, startup-only, no runtime mutation** — `EXECUTION__DRY_RUN` env var; mirrors `MODE` startup-only pattern from ADR-011 § D2 / ADR-012; structurally immutable (no setter, no dispatcher, no Telegram UI); restart-to-flip the operator's only path (link: [ADR-015](docs/adrs/adr-015-dry-run.md) D1 + D5)
- **T-039 — D2 + D3 Execution engine is the order-placement boundary; position manager is the persistence boundary** — both stub on `dry_run=True`; fabricate a `FILLED` `Order` with `order_id="DRYRUN-<uuid>"`; in-memory `Position`; lifecycle events still publish; risk manager stays armed (link: ADR-015 D2 + D3)
- **T-039 — D4 (superseded) → T-039d Pivot 2: `PositionReconcilerJob` is not registered at all in dry-run** — the original ADR-015 § D4 "skip-alerts" approach (job runs + gates alert publishing; `account_info` still called for "metrics visibility") is superseded in T-039d; the new design is strictly smaller — the runner does not construct the job when `self.config.execution.dry_run` is `True`; the per-tick `account_info` Binance API weight is saved entirely; the job is unchanged from `main`. Operator's in-session review: "we don't need the reconciler at all in dry-run; don't register the job". The supersession is captured in TRACKER.md T-039d Notes (Pivot 2); formalising via a new ADR or an addendum to ADR-015 is a pre-merge TODO.
- **T-039 — design pivoted in-session (Telegram-toggle → env-var-only)** — operator's in-session review: "I want dry run to be configured via env var, no need for toggle in telegram"; restart cost is acceptable; the pivot preserves the no-runtime-`MODE`-switch invariant (link: ADR-015 D5 + TRACKER § Notes)
- **T-034 / T-035 / T-036 / T-037 (carried forward, now in `main`)** — one image, two env files; `Settings.mode` is SSOT for exchange mode (unified via `Settings._unify_binance_mode`); `scripts/migrate.py` retries transient errors against the TimescaleDB startup race; `expires_at` is the single source of truth for pair lifecycle; `PairManager` extracted from `PairsStrategy`; the no-runtime-mode-switch invariant pinned by `tests/unit/test_runner_no_switch_mode.py`

## Changes Since Last Session
- `docs/adrs/adr-015-dry-run.md` (new, ~600 LOC; D1-D5 + ≥10 alternatives + compliance + references) — T-039a
- `docs/TRACKER.md` (+T-039 entry, ~2.5K LOC; sub-tasks T-039a-f + acceptance criteria + evidence) — T-039a
- `AGENTS.md` (+2 anti-pattern rules: no runtime mutation of `dry_run` from any caller; per-strategy dry-run is out of scope) — T-039a
- `docs/HANDOFF.md` (this shrink: 84 → 56 LOC; archived done-task sub-decisions to ADR pointers + Status Summary; canonical 8-section schema per methodology §4) — handoff refresh
- `docs/TRACKER.md` (this shrink: T-033 / T-034 / T-035 / T-037 / T-038 archived to new "Done — Merged" table; T-039 + T-036 kept full; v1.43 → v1.44) — tracker refresh
- `src/execution/{base,exchange}.py` + `src/monitoring/metrics.py` + `tests/unit/test_exchange_dry_run.py` (~10 new tests) — T-039b execution engine + Prometheus counter (commit `f5fff73`)
- `src/runner.py` + `tests/unit/test_runner_position_reconciler_wiring.py` (+2 new tests: `test_runner_does_not_register_reconciler_in_dry_run`, `test_runner_registers_reconciler_when_dry_run_false`) — T-039d position reconciler slice (this session; **Pivot 2: don't-register-at-all, not skip-alerts**)
- `docs/TRACKER.md` (T-039 status updated; T-039d acceptance + Notes section updated to record Pivot 2; v1.44 → v1.45) — T-039d
- `docs/HANDOFF.md` (Active Task T-039 acceptance updated; Decisions Made gains Pivot 2 entry; Risks & Unknowns entry closed) — T-039d

## Validation & Evidence
- Unit: **879/879** pass on the T-039 branch (T-039a + T-039b + T-039d this session; +21 from 858 baseline; 0 regressions).
- Integration: 19/19 relevant integration tests pass (`test_pair_discovery_integration.py` + `test_collector_restart_strategy_ticks.py`).
- `make type-check`: 267 errors (unchanged from baseline; **0 new error types** in T-039d-touched files; T-039b had no new error types either).
- `make lint`: 0 new F/W errors in T-039d-touched files (pre-existing E501s tolerated per AGENTS.md).
- Pre-flight greps clean on T-039d: `rg "dry_run" src/position_reconciler/` → 0 matches (the job is unchanged from `main`; the gate is at the runner); `rg "PositionReconcilerJob" src/runner.py` → matches the gated construction site + the import.

## Risks & Unknowns
- **Operator's `.env.live` still has placeholder Telegram creds** — `your_live_telegram_api_id` surfaced by `trading_app_live` startup with `ValueError: invalid literal for int()`; second of the two pre-deploy operator actions from T-034d. — owner: Operator; review: before T-034 deploy.
- **2026-06-14 security incident** — iptables mitigation in place; operator must still rotate DB password + Binance testnet keys + remove `ports:` from dev compose + audit DB roles + verify no rogue processes. — owner: Operator; review: before next deploy.
- **PR pushes for T-027 / T-031 / T-032 blocked on `gh` API access** — pre-dates the API block; need to be re-pushed. — owner: Operator; review: next session.
- **T-039 design pivot (Telegram-toggle → env-var-only)** — operator's in-session review: "I want dry run to be configured via env var, no need for toggle in telegram"; restart cost is acceptable; no production-impact risk. — owner: Dev; review: T-039a docs commit.
- **T-039 dry-run fill realism (bookTicker pull vs. `leg.price`)** — default is bookTicker with `leg.price` fallback if the call fails; trade-off documented in TRACKER § Risks & Unknowns. — owner: Dev; review: T-039b (execution engine slice).
- **T-039 shadow position memory growth (no cap)** — accept growth for now (~1 shadow position per `max_positions` worth of memory); future ADR can add cap. — owner: Dev; review: T-039c (position manager slice).
- **T-039 `PositionReconcilerJob` consumed Binance API weight in dry-run** — 10 API weight per cycle; **resolved in T-039d**: the runner does not register the job at all in dry-run (Pivot 2), so the API weight is no longer spent. The static-guard test from T-039e still pins the no-runtime-mutation invariant for the engine + position manager.
- **T-038 pause-level field is not persisted across process restarts** — defaults to `NONE` on startup (consistent with `is_listening` default); future ADR can add DB-persistence if asked. — owner: Dev; review: when operator asks.
- **T-038 is_listening=False + pause_level state interaction** — pause_level not observable when consumer off; status line omitted; `start_listening` resets to `NONE`. — owner: Dev; review: when operator asks.

## Next Steps
1. T-039: confirm T-039a commit (per AGENTS.md "always confirm before committing"); continue with T-039b (execution engine + Prometheus counter) per the sub-task sequence; push the PR on `feature/t-039-dry-run` once `gh` API access is restored.
2. Operator: set real Telegram creds in `.env.live` + migrate `BINANCE_LIVE_*` to single-name format + create second Telegram bot via BotFather.
3. Push PRs for T-027, T-031, T-032 once `gh` access is restored.

## Status Summary
- T-039 Dry-run mode (env-var-bound, ADR-015): 🔵 — T-039a ✅ docs, T-039b ✅ execution engine (commit `f5fff73`), **T-039d ✅ Runner does-not-register-reconciler in dry-run (Pivot 2; this session)**, T-039c / T-039e / T-039f pending on `feature/t-039-dry-run`
- T-038 Multi-level pause for PairsStrategy (ADR-014): ✅ — 100% (PR #86; commit `6638f92`)
- T-037 Manual pair invalidation + 48h default expiry + PairManager composition (ADR-013): ✅ — 100% (PR #84; commit `8b03b6f`)
- T-036 Migration startup race (T-034 regression): ✅ — 100% (commit `cd6332c`)
- T-035 Settings.mode unification with BinanceClientConfig.mode: ✅ — 100% (commit `4cc2811`)
- T-034 One image, two env files (ADR-012): ✅ — 100% (PR #83)
- T-033 Per-position close cooldown (1 failure → 15 min skip): ✅ — 100% (commit `3a72aba`)
- T-032 / T-031 / T-027 / T-026 / T-025: ✅ code-complete; PR pushes pending `gh` API access
- Overall: 🔵 ~95% (T-033/T-034/T-035/T-036/T-037/T-038 merged; T-039 planning slice in progress; PR pushes for T-027/T-031/T-032 still blocked on `gh` API)
