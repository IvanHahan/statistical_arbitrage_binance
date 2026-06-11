# tracker.md

**Version:** 1.8
**Last updated:** 2026-06-11
**Status:** Active task tracking — single source of truth for work items

---

## Purpose

This document tracks all tasks for the trading bot, their acceptance criteria, status, owners,
and evidence of completion. It's the primary reference for "what needs to be done" and is updated
continuously throughout implementation.

---

## Status Glyphs (Use These)

⚪ **Not started** — Task defined but not yet begun
🔵 **In progress** — Actively being worked on
✅ **Done** — Completed and meets acceptance criteria
⚠️ **Blocked** — Cannot proceed, needs intervention

---

## Active Tasks

> Per the tracker template: ≤3 in-progress tasks per person.
> T-018a is code-complete pending PR/CI (status 🔵). Move it to ✅ when
> the PR is merged and the CI run is linked.

### T-018a — [feature] Position reconciler engine (code-complete, PR pending)
- Owner: Dev
- Status: 🔵 100% (code complete, PR pending)
- Dates: started 2026-06-11, last touched 2026-06-11
- Scope: `src/position_reconciler/{__init__.py, models.py, engine.py}`,
  `tests/unit/test_position_reconciler_engine.py`
- Design: docs/DESIGN.md § 13.5.1
- ADR: [ADR-004](adrs/adr-004-position-reconciler-policy.md) (binding for
  the read path; the engine itself does no I/O so the detect-only
  decision is enforced at the job layer in T-018b)
- Acceptance:
  - [x] `Discrepancy` + `ReconciliationReport` Pydantic models with
        `DiscrepancyType` enum
  - [x] Pure `reconcile(db_positions, exchange_positions, *, tolerance_pct,
        min_step_qty) -> ReconciliationReport` function — no I/O, no
        scheduling, no alerting
  - [x] Multi-leg pair collapsing: aggregate DB `PositionLeg` rows to
        `(symbol, side) → net qty`; signed `position_amt` from Binance
        resolved against `position_side` (BOTH/LONG/SHORT)
  - [x] Handles empty inputs, perfect match, qty mismatch, missing,
        orphan, and quantity ≤ step_size (dust) gracefully
  - [x] Unit tests cover all cases above; 100% line coverage on `engine.py`
- Evidence:
  - `src/position_reconciler/engine.py` — `reconcile()` + `_aggregate_db_positions()` + `_aggregate_exchange_positions()` + `_tolerance_threshold()` (52 stmts, **100% line coverage**)
  - `src/position_reconciler/models.py` — `Discrepancy`, `DiscrepancyType` (`MISMATCH` / `MISSING_ON_EXCHANGE` / `ORPHAN_ON_EXCHANGE`), `ReconciliationReport`
  - `src/position_reconciler/__init__.py` — module docstring pointing to ADR-004 as the binding source
  - `tests/unit/test_position_reconciler_engine.py` — **21/21 tests passing** (empty inputs, perfect match, multi-leg collapse, closed-leg exclusion, mismatch within/above tolerance, `min_step_qty` dust floor, BOTH-mode sign resolution, hedge-mode LONG/SHORT, flat-position skip, mixed discrepancies, `checked` count, malformed `position_side` raise)
  - mypy `src/position_reconciler`: 0 errors in new code (1 pre-existing error in `src/domain.py:285` unchanged)
  - flake8 `--max-line-length=88` (project standard per `pyproject.toml`): clean for new files
- PR: pending (branch `docs/t-018-position-reconciler`, worktree clean, untracked additions under `src/position_reconciler/` and `tests/unit/test_position_reconciler_engine.py`)
- Dependencies: T-017 ✅, ADR-004 ✅
- Notes: Engine is the pure-function foundation for T-018b (job) and
  T-018c (scheduler). The detect-only invariant is enforced at the job
  layer in T-018b, not here.

---

## Backlog (Not Started)

---

## T-018 — [feature] Position Reconciler (DB ↔ Binance sync check)
- Owner: Dev
- Status: ⚪ 0% | Dates: planned start TBD
- Scope: scope.md § System Integration (state observability)
- Design: design.md § 13.5 Position Reconciler
- ADR: [ADR-004](adrs/adr-004-position-reconciler-policy.md) (binding
  for the two detect-only + `BasePositionManager`-only decisions)
- Root cause / motivation: silent divergence between PostgreSQL state of
  truth and Binance Futures open positions. Execution bugs, missed closes,
  orphaned positions, or partial fills can leave the DB and the exchange
  disagreeing on what is actually open. Today nothing detects this — PnL
  numbers come from a mix of sources and the operator has no programmatic
  signal.
- Decomposed into sub-tasks below; each lands as a single commit/PR.
- Acceptance criteria (overall):
  - [x] Per-leg quantity comparison (DB aggregated to `(symbol, side) → qty`
        vs. Binance `position_amt`), with a configurable absolute + relative
        tolerance — **shipped in T-018a**
  - [x] Detects: quantity mismatch, missing-on-exchange (DB says OPEN,
        Binance says zero), orphan-on-exchange (Binance says open, DB has
        nothing) — **shipped in T-018a**
  - [ ] **Detect + alert only** (ADR-004 § Decision 1). No DB writes, no
        orders, no auto-correction — **T-018b**
  - [ ] Scheduled job, 5-minute interval by default, configurable
        — **T-018c**
  - [ ] Reads positions directly from `BasePositionManager` (DB layer);
        does **not** route through `PortfolioManager` (ADR-004 §
        Decision 2) — **T-018c**
  - [ ] Telegram alert fired only when discrepancies are present, deduped
        per-signature within `alert_cooldown_sec` — **T-018b**
  - [ ] Prometheus metrics exported; no impact on hot path
        — **T-018b**
  - [ ] Unit coverage ≥85% on `src/position_reconciler/` (SCOPE SLO for new
        code) + ≥1 integration test — partial (T-018a = 100% on engine);
        remainder ships in T-018b/c/d
  - [ ] Lint, mypy, full unit suite, and integration suite green
        — pending T-018b/c/d
  - Evidence: see T-018a block in Active Tasks. PR + CI run still
    pending for T-018a.
- Dependencies: T-017 ✅, ADR-004 ✅
- Notes: discover, alert, do not fix. Operator-driven remediation keeps
  blast radius small until the reconciler has been observed to be reliable.
  Any change to the detect-only policy or the read-path choice requires a
  new ADR that supersedes ADR-004 (methodology §14).

### T-018a — [feature] Position reconciler engine
- Scope: `src/position_reconciler/{__init__.py, models.py, engine.py}`,
  `tests/unit/test_position_reconciler_engine.py`
- Design: docs/DESIGN.md § 13.5
- Status: 🔵 100% (code complete, PR pending)
- Acceptance:
  - [x] `Discrepancy` + `ReconciliationReport` Pydantic models with
        `DiscrepancyType` enum
  - [x] Pure `reconcile(db_positions, exchange_positions, *, tolerance_pct,
        min_qty_step) -> ReconciliationReport` function — no I/O, no
        scheduling, no alerting
  - [x] Multi-leg pair collapsing: aggregate DB `PositionLeg` rows to
        `(symbol, side) → net qty`; signed `position_amt` from Binance
        resolved against `position_side` (BOTH/LONG/SHORT)
  - [x] Handles empty inputs, perfect match, qty mismatch, missing,
        orphan, and quantity ≤ step_size (dust) gracefully
  - [x] Unit tests cover all cases above; 100% line coverage on `engine.py`
- Evidence:
  - `src/position_reconciler/engine.py` — `reconcile()` + `_aggregate_db_positions()` + `_aggregate_exchange_positions()` + `_tolerance_threshold()` (52 stmts, 100% line coverage)
  - `src/position_reconciler/models.py` — `Discrepancy`, `DiscrepancyType` (`MISMATCH` / `MISSING_ON_EXCHANGE` / `ORPHAN_ON_EXCHANGE`), `ReconciliationReport`
  - `src/position_reconciler/__init__.py` — module docstring pointing to ADR-004 as the binding source
  - `tests/unit/test_position_reconciler_engine.py` — 21 tests passing (empty inputs, perfect match, multi-leg collapse, closed-leg exclusion, mismatch within/above tolerance, `min_step_qty` dust floor, BOTH-mode sign resolution, hedge-mode LONG/SHORT, flat-position skip, mixed discrepancies, `checked` count, malformed `position_side` raise)
  - mypy `src/position_reconciler`: 0 errors in new code (1 pre-existing error in `src/domain.py:285` unchanged)
  - flake8 `--max-line-length=88` (project standard per `pyproject.toml`): clean for new files

### T-018b — [feature] Reconciler job + metrics + Telegram alert
- Scope: `src/position_reconciler/job.py`, `src/monitoring/metrics.py`
  (new metrics), `tests/unit/test_position_reconciler_job.py`
- Design: docs/DESIGN.md § 13.5.2
- ADR: [ADR-004](adrs/adr-004-position-reconciler-policy.md) — binding
  for the detect-only policy and the `BasePositionManager` injection
- Acceptance:
  - [ ] `PositionReconcilerJob.check()` is async, takes `BasePositionManager`
        + `BinanceClient` + `PositionReconcilerConfig`; pulls DB via
        `position_manager.get_all_active_positions()`, pulls Binance via
        `exchange_client.account_info()`
  - [ ] New Prometheus metrics registered: `position_reconciliation_runs_total`
        (counter, `result={ok,mismatch,error}`),
        `position_reconciliation_last_success_timestamp` (gauge),
        `position_reconciliation_discrepancies_total` (counter,
        `type={mismatch,missing_on_exchange,orphan_on_exchange}`),
        `position_reconciliation_duration_seconds` (histogram)
  - [ ] Telegram alert on discrepancy, deduped per `(type, symbol, side)`
        within `alert_cooldown_sec`; swallows Telegram transport errors
        (mirrors `trade_manager._notify_telegram` and
        `pair_discovery/job._notify_telegram`)
  - [ ] **Detect-only invariant (ADR-004):** the job does not write to the
        DB, does not call any `close_*` / `cancel_*` method, and does not
        emit any stream event that would be consumed by a mutating
        component. Verified by code review + a test that fails if the
        job is wired to a DB writer or to `TradeManager`.
  - [ ] Binance or DB errors: log, increment `result="error"`, do **not**
        alert (transient)
  - [ ] Unit tests with mocked `BasePositionManager` and `BinanceClient`
        cover: clean run, single mismatch, mixed discrepancies, alert
        cooldown, both data sources raising, and the detect-only
        invariant
- Evidence: `src/position_reconciler/job.py`,
  `src/monitoring/metrics.py` lines, unit tests

### T-018c — [feature] Reconciler scheduler + config + Runner wiring
- Scope: `src/position_reconciler/scheduler.py`,
  `src/utils/config.py` (new `PositionReconcilerConfig` + `Settings`
  field), `src/runner.py` (instantiate job, schedule it), config YAML
  templates updated, `tests/unit/test_position_reconciler_scheduler.py`
- Design: docs/DESIGN.md § 13.5.3
- ADR: [ADR-004](adrs/adr-004-position-reconciler-policy.md) — the
  Runner MUST inject `BasePositionManager`, not `PortfolioManager`
- Acceptance:
  - [ ] `PositionReconcilerScheduler` mirrors `DiscoveryScheduler` shape:
        constructor takes the shared `AsyncIOScheduler`, job, and config;
        `start()` adds an `interval` job with id `"position_reconciler"`
        and `replace_existing=True`; `stop()` removes it
  - [ ] `PositionReconcilerConfig` exposes `enabled`, `interval_sec`
        (default 300), `quantity_tolerance_pct` (default 0.001),
        `alert_cooldown_sec` (default 300)
  - [ ] **`Runner._setup()` instantiates the job from `self.position_manager`
        and `self.exchange_client` (NOT `self.portfolio_manager`)
        (ADR-004)**; an explicit assertion or test fails the build if
        `portfolio_manager` is passed
  - [ ] `Runner._schedule()` calls `self.position_reconciler_scheduler.start()`
        after `self.scheduler.start()`
  - [ ] `Runner.stop()` / `switch_mode()` clean teardown via the shared
        scheduler
  - [ ] `config/simulation.yaml` and `config/simulation_multivariant.yaml`
        carry the new `position_reconciler` block
  - [ ] Unit tests cover: enable/disable, interval is honored, idempotent
        re-registration, teardown removes the job id, and the
        `PositionManager`-not-`PortfolioManager` wiring invariant
- Evidence: `src/position_reconciler/scheduler.py`, `src/runner.py`
  diffs, YAML diffs, unit tests

### T-018d — [test] Reconciler integration test
- Scope: `tests/integration/test_position_reconciler_integration.py`
- Design: docs/DESIGN.md § 13.5.4
- Acceptance:
  - [ ] Mocked `BinanceClient` + mocked `HybridPositionManager`; full
        `PositionReconcilerJob.check()` exercise end-to-end
  - [ ] Asserts metrics, alert payload, and that a perfectly matching run
        does **not** alert
  - [ ] Asserts DB or Binance exception is contained and counted as
        `result="error"` with no alert
  - [ ] Test gated by existing `integration` marker
- Evidence: integration test file + passing CI run

### T-018e — [docs] Reconciler design + tracker + handoff
- Scope: `docs/DESIGN.md` (this section), `docs/TRACKER.md` (T-018
  status/evidence), `docs/HANDOFF.md` (Risks + Next Steps entries)
- Design: docs/DESIGN.md § 13.5 (this section)
- ADR: [ADR-004](adrs/adr-004-position-reconciler-policy.md)
- Acceptance:
  - [ ] § 13.5 documents the engine, job, scheduler, config, metrics, and
        points to ADR-004 for the binding decisions
  - [ ] DESIGN Decision Log (§ 0) includes ADR-004; DESIGN changelog bumped;
        TRACKER T-018 status moves to ✅ once T-018a–d land
  - [ ] HANDOFF Risks entry explains the `PortfolioManager` bypass and
        cross-references ADR-004
- Evidence: doc diffs

---

## T-010 — [feature] Metrics and Observability for Discovery
- Owner: Dev
- Status: ⚪ 0% | Dates: planned start TBD
- Scope: scope.md § Observability
- Design: design.md § 13 Observability
- Acceptance criteria:
  - `pair_discovery_scans_total` counter
  - `pair_discovery_pairs_found` gauge
  - `pair_strategy_active_pairs` gauge
  - `pair_strategy_expired_pairs` gauge
  - Strategy metrics endpoint includes discovery metadata
- Evidence: [Will be added when started]
- Dependencies: T-001 ✅, T-002 ✅
- Notes: Prometheus metrics, can be done in parallel with the discovery refactor

---

## Completed Tasks

> Most recent first. Evidence required per methodology §6 (PR + CI run + coverage %).
> Older completions (T-001 … T-009) are summarised at the bottom of this file.

### T-017 — [refactor] Dynamic symbol discovery + unified market data stream + strategy self-management (2026-06-09)
- Status: ✅ 100%
- Scope: `src/market_collector/collector.py`, `src/risk_manager/manager.py`, `src/runner.py`, `src/strategies/base_strategy.py`, `src/strategies/pair_strategy.py`, `src/strategies/trend_strategy.py`, `src/strategies/multivariant_strategy.py`, `src/streams/listeners.py`, `tests/unit/`, `tests/integration/`
- Design: docs/DESIGN.md § 3.1 Market Data Collector, § 4 Risk Manager
- Root cause: MarketDataCollector used a static `symbols` config list that went stale when strategies or positions changed; RiskManager had to resubscribe/unsubscribe per-symbol, creating races and orphan callbacks; strategies were coupled to SymbolRegistry via `on_symbols_added/removed`.
- Acceptance:
  - [x] `MarketDataCollector.get_active_symbols()` unions active positions + active strategies' `symbols`
  - [x] `MarketDataCollector.restart()` rediscovers symbols and restarts WS only when the set changes
  - [x] Runner schedules `restart()` via APScheduler with configurable interval
  - [x] RiskManager consumes `market_data:all` once, never resubscribes/unsubscribes
  - [x] RiskManager lazily creates `PriceTracker` on first tick for a new symbol
  - [x] `TickListener.subscribed_symbols` renamed to `symbols`; deleted everywhere
  - [x] `SymbolEventListener` removed from `BaseStrategy`; all strategies decoupled from SymbolRegistry
  - [x] `PairsStrategy` self-manages tick callbacks via `_sync_symbol_callbacks()`
  - [x] `TrendStrategy` registers/unregisters callbacks in `start_listening()` / `stop_listening()`
  - [x] All unit tests pass (420/420)
- Evidence:
  - `src/market_collector/collector.py` — `get_active_symbols()`, `restart()`, unified stream publish
  - `src/risk_manager/manager.py` — single `market_data:all` subscription, lazy tracker creation
  - `src/strategies/pair_strategy.py` — `symbols` property, `_sync_symbol_callbacks()`, no SymbolRegistry coupling
  - `src/strategies/trend_strategy.py` — self-managed callback registration in `start_listening()` / `stop_listening()`
  - `src/runner.py` — no strategy SymbolRegistry registration, no bootstrap `on_symbols_added` calls
  - `tests/unit/test_market_collector_rediscovery.py` — 4 new tests covering discovery, restart, idempotency, paused-strategy exclusion
  - `tests/unit/test_risk_manager.py` — updated for unified stream behavior

### T-016 — [bugfix] Surface Binance error code in Telegram open/close failure alert (2026-06-03)
- Status: ✅ 100%
- Scope: `src/trade_manager.py`, `tests/unit/test_trade_manager.py`, `tests/integration/test_trade_manager_integration.py`
- Design: docs/DESIGN.md § 8 Error Handling
- Root cause: `_notify_execution_failure` dropped the numeric `code=` token from exception strings,
  making it impossible to distinguish `-2019` (margin) from `-4164` (min notional) from `-2027`
  (per-symbol cap).
- Acceptance:
  - [x] `_extract_error_code` helper parses `APIError(code=-NNNN)`, bare `-NNNN`, and missing code
  - [x] `_notify_execution_failure` appends `[code=-NNNN]` suffix to the Error line
  - [x] Message truncated to ≤4096 chars when needed
  - [x] All existing tests pass; 9 new unit tests + 3 integration tests
- Evidence:
  - `src/trade_manager.py:20-51` — `_extract_error_code` helper + `_ERROR_CODE_PATTERN` / `_BARE_CODE_PATTERN`
  - `src/trade_manager.py:409-419` — suffix append + length guard in `_notify_execution_failure`
  - `tests/unit/test_trade_manager.py:684-952` — 9 new T-016 tests passing
  - `tests/integration/test_trade_manager_integration.py:488-584` — 3 integration tests passing

### T-015 — [bugfix] Honour `MIN_NOTIONAL` in `_calibrate_order` (2026-06-03)
- Status: ✅ 100%
- Scope: `src/domain.py`, `src/execution/exchange.py`, `src/infra/exchange/binance_client.py`,
  `tests/unit/test_execution_engine.py`, `tests/integration/test_execution_engine_integration.py`
- Design: docs/DESIGN.md § 2.3 Execution Engine
- Root cause: `_calibrate_order` never read `MIN_NOTIONAL` / `NOTIONAL` filters, so low-price
  coins (CHR, ONE) could submit orders below the 5 USDT minimum and hit `-4164`.
- Acceptance:
  - [x] `NotionalFilter` domain model with `min_notional`, `apply_to_market`, `avg_price_mins`
  - [x] `BinanceClient.get_symbol_info` populates `notional_filter` from both `MIN_NOTIONAL` and `NOTIONAL` filters
  - [x] `_calibrate_order` bumps market-order qty to `ceil(min_notional / price / step_size) * step_size`, clamped to `max_qty`
  - [x] Unit tests: step_size respect, max_qty clamp + warning, missing filter → no change, limit-order unaffected, CHR/ONE budget leg clears floor
  - [x] Integration test: end-to-end market order bump verified with mocked exchange
- Evidence:
  - `src/domain.py:131-148` — `NotionalFilter` model
  - `src/infra/exchange/binance_client.py:141-187` — `_parse_notional_filter` helper
  - `src/execution/exchange.py:248-290` — MIN_NOTIONAL bump logic in `_calibrate_order`
  - `tests/unit/test_execution_engine.py:726-1202` — 12 T-014/T-015 tests passing
  - `tests/integration/test_execution_engine_integration.py:459-621` — T-015 integration test passing

### T-014 — [bugfix] Set leverage/margin mode unconditionally on first trade of a symbol (2026-06-03)
- Status: ✅ 100%
- Scope: `src/execution/exchange.py`, `src/infra/exchange/binance_client.py`,
  `tests/unit/test_execution_engine.py`, `tests/integration/test_execution_engine_integration.py`
- Design: docs/DESIGN.md § 2.3 Execution Engine
- Root cause: `_execute_leg` only called `set_leverage` / `set_margin_type` when `pos_info` was
  non-`None`, leaving fresh symbols at the account default 1× leverage and causing `-2019`.
- Acceptance:
  - [x] `_execute_leg` calls `set_leverage` and `set_margin_type` unconditionally for futures
  - [x] `set_leverage` swallows `-4028` / "no need to change" for idempotency
  - [x] Unit tests: no-position → leverage set, no-position → margin set, multi-leg per-symbol calls, spot untouched, 4028 swallow, message swallow, other errors propagate
  - [x] Integration test: first trade on BTCUSDT at 2× leverage succeeds on testnet
- Evidence:
  - `src/execution/exchange.py:97-108` — unconditional leverage/margin calls
  - `src/infra/exchange/binance_client.py:651-680` — `-4028` swallow in `set_leverage`
  - `tests/unit/test_execution_engine.py:762-1012` — 7 T-014 tests passing
  - `tests/integration/test_execution_engine_integration.py:459-521` — T-014 integration test passing

### T-013 — [bugfix] `pairs:updated` consumer crash: `'str' object has no attribute 'isoformat'` (2026-06-03)
- Status: ✅ 100%
- Scope: `src/streams/listeners.py`, `src/strategies/pair_strategy.py`, `tests/unit/test_listeners.py`
- Design: docs/DESIGN.md § 6 Pair Update
- Root cause: publisher uses `default=str` in `src/pair_discovery/job.py:201`, so `discovered_at` /
  `expires_at` reached the consumer as ISO strings; `DiscoveredPair` is a plain `@dataclass` and
  stored the string verbatim, leaving `PairState.expires_at: str`; `get_metrics()` at
  `src/strategies/pair_strategy.py:1062` then called `.isoformat()` on a `str` and crashed the
  Telegram `/status` handler at `src/telegram_bot/handlers.py:440`.
- Acceptance:
  - [x] Extend `parse_discovered_pairs_event` to rehydrate `discovered_at` and `expires_at` back to `datetime`
  - [x] Defensive fallback in `get_metrics()` so the bot status handler never crashes on a leaked string
  - [x] Unit tests for ISO rehydration, pass-through, unparseable-string tolerance, missing-field tolerance
- Evidence:
  - `src/streams/listeners.py:69-110` — extended parser + `_parse_iso_datetime` helper
  - `src/strategies/pair_strategy.py:1061-1068` — defensive guard in `get_metrics()`
  - `tests/unit/test_listeners.py` — 12/12 parser tests passing
  - Full unit suite: 363/363 passing
- Notes: Resolves the deferred follow-up from T-012. Any new datetime field added to
  `DiscoveredPair` must also be added to `_DATETIME_FIELDS` in the parser (see HANDOFF.md Risks).

### T-012 — [bugfix] `pairs:updated` consumer crash: `unhashable type: 'list'` (2026-06-02)
- Status: ✅ 100%
- Scope: `src/streams/listeners.py`, `src/runner.py`, `tests/unit/test_listeners.py`
- Design: docs/DESIGN.md § 6 Pair Update
- Root cause: `DiscoveredPair.pair` is typed as `tuple[str, str]` but JSON round-trips it as
  `list`; `update_pairs` failed at `discovered_set.add(pair)` (src/strategies/pair_strategy.py:505).
- Acceptance:
  - [x] Add `parse_discovered_pairs_event` parser in `src/streams/listeners.py` to convert the
        `pair` list back to a tuple
  - [x] Wire the new parser in `src/runner.py` for the `pairs:updated` stream
  - [x] Unit tests: list→tuple conversion, tuple pass-through, multiple pairs, missing `pairs`
        key, missing `pair` field, non-list value, hashability invariant
- Evidence:
  - `src/streams/listeners.py:64-83` — new parser
  - `src/runner.py:29, 249-256` — wiring
  - `tests/unit/test_listeners.py` — 7/7 tests passing
- Follow-up: resolved by T-013 (same parser now rehydrates datetime fields too).

### T-011 — [feature] Integration Tests for Discovery Flow (2026-05-24)
- Status: ✅ 100%
- Scope: docs/SCOPE.md § Testing
- Design: docs/DESIGN.md § 6.5 / § 3.5
- Acceptance:
  - [x] Mock exchange REST with synthetic OHLCV
  - [x] Full flow: trigger discovery → select pairs → verify strategy update
  - [x] Verify expiry blocks entries but allows exits
  - [x] Verify auto-discovery triggers and notifies
- Evidence:
  - `tests/integration/test_pair_discovery_integration.py` — 13/13 tests passing
  - Covers: discovery engine, strategy update, expiry blocking, expiry allowing exits, runner
    orchestration, auto-scheduler trigger, auto-scheduler no-trigger, scheduler no-pairs,
    end-to-end discovery→update, end-to-end expiry cycle
- Notes: Fixed circular import `auto_scheduler ↔ runner` via `TYPE_CHECKING` guard.

### T-009 — [docs] ADR-003: Auto-Discovery vs Manual Discovery (2026-05-24)
- Status: ✅ 100%
- Evidence: `docs/adrs/adr-003-auto-discovery-vs-manual.md`
- Notes: One page, documents why both modes are supported, safety guards, notifications.

### T-008 — [docs] ADR-002: Runtime Pair Update Strategy (2026-05-24)
- Status: ✅ 100%
- Evidence: `docs/adrs/adr-002-runtime-pair-updates.md`

### T-007 — [docs] ADR-001: Pair Discovery Algorithm Choice (2026-05-24)
- Status: ✅ 100%
- Evidence: `docs/adrs/adr-001-pair-discovery-algorithm.md`
- Notes: References Gatev et al. (2006), Vidyamurthy (2004), Chan (2013).

### T-006 — [feature] Auto-Discovery Background Scheduler (2026-05-24)
- Status: ✅ 100% *(superseded by the PairDiscoveryJob refactor; see HANDOFF.md)*
- Evidence: `src/pair_discovery/auto_scheduler.py` (deleted), replaced by
  `src/pair_discovery/scheduler.py` + `src/pair_discovery/job.py`.

### T-005 — [feature] Telegram Bot Discovery Flow (2026-05-24)
- Status: ✅ 100%
- Evidence: `src/telegram_bot/discovery_state.py`, `discovery_handlers.py`, `keyboards.py`,
  `bot.py`, `handlers.py`.
- Notes: Top-K by volume is currently a placeholder (fetches all USDT pairs, takes first K).

### T-004 — [feature] Runner Discovery Orchestration (2026-05-24)
- Status: ✅ 100% *(superseded by the PairDiscoveryJob refactor)*
- Evidence: `src/runner.py` — `discover_pairs()`, `update_strategy_pairs()`.

### T-003 — [feature] Market Collector Symbol Updates (2026-05-24)
- Status: ✅ 100%
- Evidence: `src/market_collector/collector.py` — `add_symbols()`, `remove_symbols()`, `update_symbols()`.
- Notes: Also fixed bug: `self.symbols` → `self.config.symbols` in `get_metrics()`.

### T-002 — [feature] Strategy Runtime Pair Updates + Expiry (2026-05-24)
- Status: ✅ 100%
- Evidence: `src/strategies/pair_strategy.py` — `update_pairs()`, `pair_expiry`, `PairSourceConfig`.
- Notes: 50/50 strategy tests passing at the time. Consumer group handling for new streams uses
  duck-typing via `ensure_stream_registered()`.

### T-001 — [feature] Pair Discovery Engine (2026-05-24)
- Status: ✅ 100%
- Evidence: `src/pair_discovery/engine.py`, `src/pair_discovery/models.py`,
  `tests/unit/test_pair_discovery.py` (32/32 tests passing at the time).
- Notes: Added `statsmodels` dependency for the ADF test.

---

## Task Numbering

**Current highest number:** T-017
**Next task:** T-018

---

## Changelog

| Date       | Version | Changes                                                              | Author |
|------------|---------|----------------------------------------------------------------------|--------|
| 2026-05-24 | 1.0     | Initial tracker created                                              | Dev    |
| 2026-05-24 | 1.0     | T-001 through T-009 completed                                        | Dev    |
| 2026-05-24 | 1.0     | T-011 integration tests passing                                      | Dev    |
| 2026-06-02 | 1.0     | T-012 pairs:updated unhashable fix                                   | Dev    |
| 2026-06-03 | 1.1     | T-013 pairs:updated isoformat crash fix (T-012 follow-up)            | Dev    |
| 2026-06-03 | 1.2     | Destructive refresh: restructured Active/Backlog/Completed sections, added T-006/T-009/T-011 evidence notes, marked T-004/T-006 as superseded by the PairDiscoveryJob refactor | Dev |
| 2026-06-03 | 1.3     | Added T-014/T-015/T-016 from the CHR/ONE pairs-strategy margin diagnostic; backlog only, none started | Dev |
| 2026-06-03 | 1.4     | T-014/T-015/T-016 completed: merged from worktrees, missing unit tests added, integration tests written | Dev |
| 2026-06-09 | 1.5     | T-017 dynamic symbol discovery + unified market data stream refactor | Dev    |
| 2026-06-11 | 1.6     | Added T-018 Position Reconciler to Backlog (5 sub-tasks T-018a–e) | Dev    |
| 2026-06-11 | 1.7     | T-018 sub-tasks T-018b/c/e now reference ADR-004 (binding for detect-only + `BasePositionManager` read path); T-018 acceptance criterion now cites ADR-004 § Decision 1/2; added explicit "no DB writes / no orders" invariant to T-018b acceptance and an assertion/test requirement for the `PositionManager`-not-`PortfolioManager` wiring to T-018c | Dev |
| 2026-06-11 | 1.8     | T-018a code-complete: engine + models + 21 unit tests passing, 100% line coverage on `engine.py`, mypy clean, flake8 clean at 88. Marked 🔵 100% in Active Tasks (PR + CI run still pending before ✅). T-018 overall acceptance updated to reflect partial progress on sub-task a only. | Dev |

---

## Relationship to Other Documents

- **SCOPE.md** — Tasks align with project goals and SLOs.
- **DESIGN.md** — Tasks reference design sections for technical context.
- **HANDOFF.md** — Active tasks appear in handoff `## Active Task(s)`.
- **methodology §5** — Task format and acceptance-criteria rules.
- **PR descriptions** — Link to tracker task numbers for traceability.
