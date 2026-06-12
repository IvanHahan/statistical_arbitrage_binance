# tracker.md

**Version:** 1.11
**Last updated:** 2026-06-12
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
> T-018 is in its close-out phase: a–e are all code-complete
> (🔵 each), the PR is the only remaining gate. The next session
> should open the PR, link the CI run, and flip T-018 to ✅.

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

## T-019 — [bugfix] Live/testnet switching: env-var path, dead code, hard-coded testnet, no testnet-branch coverage
- Owner: Dev
- Status: ⚪ 0% | Dates: planned start TBD (next after T-018 PR lands)
- Scope: `src/infra/exchange/binance_client.py`, `src/utils/config.py`,
  `src/runner.py`, `src/infra/exchange/__init__.py`,
  `src/infra/exchange/binance_ws_client_off.py` (rename),
  `src/infra/exchange/binance_ws_client.py` (new path),
  `src/market_collector/collector.py`, `src/telegram_bot/handlers.py`,
  `src/telegram_bot/keyboards.py`, `.env.template`, `.env.staging.tmpl`,
  `.env.production.tmpl`, `docker-compose.prod.yml`,
  `tests/conftest.py`, `tests/integration/conftest.py`,
  `tests/integration/test_*` (mechanical rename of `binance_rest=` kwarg),
  `tests/unit/test_binance_config.py` (new),
  `tests/unit/test_runner_switch_mode.py` (new),
  `docs/adrs/adr-005-binance-config-unification.md` (new),
  `docs/SCOPE.md` (Switching modes section),
  `docs/HANDOFF.md` (Risks + Next Steps)
- Design: `docs/DESIGN.md` § 3.1 (Market Data Collector) for the
  WS-client rename, § 2.3 (Execution Engine) for the placeholder guard
- ADR: **new** [ADR-005](adrs/adr-005-binance-config-unification.md) —
  binding for collapsing `binance` + `binance_rest` into one config and
  standardising on the `BINANCE__*` env-var convention with the
  `env_nested_delimiter = "__"` Pydantic-settings option
- Root cause / motivation: audit on 2026-06-12 surfaced four
  independent defects in the live/testnet switching path. They are
  tracked together because fixing one without the others leaves the
  foot-gun in place.
  1. **Env-var path is silently broken.** `Settings` in
     `src/utils/config.py:62-89` has no `env_nested_delimiter`, so
     `BINANCE_TESTNET=false` (or any other `BINANCE__*` var) in `.env`
     has no effect on `Settings.binance.testnet`. The only ways to
     actually change the mode today are (a) edit `config/simulation.yaml`,
     or (b) the Telegram `/mode` command at runtime.
  2. **Three inconsistent env-var conventions across templates.**
     `.env.template` uses `BINANCE_API_KEY` / `BINANCE_SECRET_KEY` /
     `BINANCE_TESTNET`; `.env.staging.tmpl` and `.env.production.tmpl`
     use `BINANCE_API_KEY` / `BINANCE_API_SECRET` /
     `BINANCE_USE_TESTNET`; the actual Pydantic schema in
     `BinanceClientConfig` (prefix `binance_`) reads
     `BINANCE_TESTNET_API_KEY` / `BINANCE_TESTNET_API_SECRET` /
     `BINANCE_LIVE_API_KEY` / `BINANCE_LIVE_API_SECRET` / `BINANCE_TESTNET`
     / `BINANCE_SDK`. None of the three template families is read by
     `Settings` because of defect #1.
  3. **Dead code + confusing naming.**
     `BinanceClient.set_testnet` (`binance_client.py:213-223`) is
     defined but never called; `Runner.switch_mode` rebuilds the
     client from scratch instead. The two global helpers
     `init_binance_rest_client` / `init_binance_ws_client` in
     `src/infra/exchange/__init__.py:38-59` are also unused. The WS
     client lives at `binance_ws_client_off.py` with class alias
     `BinanceWebSocketClientOff`, implying a "main" client exists —
     it does not.
  4. **Placeholder API keys pass the guard.** `BinanceClient.__init__`
     at `binance_client.py:196-197` does a truthy check; the literal
     string `"your_api_key_here"` (default in `.env.template:10`) is
     truthy, so a fresh-clone deploy would send the placeholder to
     Binance and get rejected with `-2014` / `-2015` rather than a
     clean local error.
  Plus a structural risk: `Settings.binance` and `Settings.binance_rest`
  are two separate Pydantic objects that `Runner.switch_mode`
  (`runner.py:440-441`) mutates in lockstep — any future change that
  flips only one will make REST and WS disagree on mode, sdk, or
  credentials. Collapsing to a single `Settings.binance` removes the
  class of bug at the cost of a small breaking change to the `Settings`
  public API (mitigated by keeping the surface mechanical to update).
  No test currently exercises the live/testnet branch or
  `Runner.switch_mode`; integration tests hardcode `testnet=True`.
- Decomposed into sub-tasks below; each lands as a single commit/PR.
- Acceptance criteria (overall):
  - [ ] `Settings.binance` is the only Binance config field on
        `Settings`; `Settings.binance_rest` is deleted
  - [ ] `Settings.Config` carries `env_nested_delimiter = "__"` and
        `BinanceClientConfig` keeps `env_prefix = "binance_"`; the
        canonical env form is `BINANCE__TESTNET` /
        `BINANCE__TESTNET__API_KEY` / `BINANCE__TESTNET__API_SECRET` /
        `BINANCE__LIVE__API_KEY` / `BINANCE__LIVE__API_SECRET` /
        `BINANCE__SDK`
  - [ ] `BinanceClient.__init__` rejects empty `api_key` / `api_secret`
        and any value starting with `your_` with a clear `ValueError`
  - [ ] `BinanceClient.set_testnet` and the two `init_binance_*_client`
        helpers are deleted
  - [ ] `binance_ws_client_off.py` is renamed to `binance_ws_client.py`;
        the class is renamed from `BinanceWebSocketClientOff` to
        `BinanceWebSocketClient`; every import site is updated
  - [ ] `Runner.switch_mode` is wrapped in an `asyncio.Lock`; same-value
        calls return `True` before acquiring the lock; concurrent
        different-value calls raise `RunnerBusy`; the new
        `runner.mode` enum property is the canonical read for callers
        (replaces `runner.config.binance.testnet` reads in
        `telegram_bot/handlers.py:580` etc.)
  - [ ] All `.env*` templates, `docker-compose.prod.yml`, and the
        test conftests use the canonical `BINANCE__*` env form; a
        comment in `.env.template` explains the `__` delimiter comes
        from pydantic-settings `env_nested_delimiter`
  - [ ] Unit tests cover: `api_key` / `api_secret` selection by
        `testnet` flag, `sdk` field pass-through, placeholder rejection,
        empty-string rejection, WS URL builder for all four
        (testnet/live × futures/spot) combinations, `switch_mode`
        same-value early-return, `switch_mode` different-value flips
        `config.binance.testnet` and rebuilds both clients,
        `switch_mode` rebases DB name + Redis db as documented,
        `switch_mode` raises `RunnerBusy` on concurrent different-value
        switch, `runner.mode` enum updated
  - [ ] Lint, mypy on new code, full unit suite, integration suite —
        all green; coverage on changed `src/infra/exchange/` and
        `src/runner.py` lines ≥80 % (SCOPE SLO)
  - [ ] Old env-var names (`BINANCE_TESTNET`, `BINANCE_USE_TESTNET`,
        `BINANCE_API_KEY`, `BINANCE_SECRET_KEY`, `BINANCE_API_SECRET`)
        are documented as removed in `docs/HANDOFF.md` Risks; deploy
        pipeline picks up the new docker-compose env keys
- Dependencies: T-018 PR ✅ (per the post-T-018 sequencing in HANDOFF.md
  Next Steps)
- Notes: the user explicitly chose the **full** scope (collapse
  `binance` + `binance_rest`), the **reject `your_*` and empty strings**
  guard, the **lock + idempotent** `switch_mode` shape, and the
  **clean break** (no alias env vars). Each sub-task is small and
  mechanical; the largest sub-task by LOC is T-019b (config +
  placeholder guard + dead-code removal). The `BinanceClient.set_testnet`
  deletion is the only deletion that touches a public-looking method on
  a public-looking class; if any external code uses it (verified by
  `rg "set_testnet" --type=py`), surface the deprecation first.

### T-019a — [refactor] Collapse `Settings.binance` + `Settings.binance_rest` into one config
- Scope: `src/utils/config.py`, `src/runner.py:52-53`,
  `src/infra/exchange/binance_client.py:120-123` (drop the
  `BinanceRestClientConfig` subclass), `src/main.py` (Settings loader),
  all call sites in `src/` that read `config.binance_rest` (verify with
  `rg "binance_rest"`)
- Design: `docs/DESIGN.md` § 3.1 (Market Data Collector) — the
  MarketDataCollector and the exchange client share one config; the
  split is the bug
- Status: ⚪ 0%
- Acceptance:
  - [ ] `Settings.binance: BinanceClientConfig` is the only field; the
        `BinanceRestClientConfig` subclass at
        `binance_client.py:120-123` is deleted
  - [ ] `Settings.Config` gains `env_nested_delimiter = "__"`; the
        canonical env form is `BINANCE__TESTNET` etc. (prefix
        `binance_` on `BinanceClientConfig` produces the `BINANCE__`
        double-underscore when nested)
  - [ ] `Runner.__init__` constructs both clients from
        `self.config.binance`
  - [ ] mypy clean on the new shape; existing tests still pass against
        the new field

### T-019b — [refactor] Placeholder guard + dead-code removal
- Scope: `src/infra/exchange/binance_client.py:194-197` (placeholder
  guard), `src/infra/exchange/binance_client.py:213-223` (delete
  `set_testnet`), `src/infra/exchange/__init__.py:38-59` (delete
  `init_binance_rest_client` / `init_binance_ws_client`)
- Design: `docs/DESIGN.md` § 2.3 (Execution Engine) — the exchange
  client must fail fast on misconfiguration, not pass a placeholder
  to the exchange
- Status: ⚪ 0%
- Acceptance:
  - [ ] `BinanceClient.__init__` raises `ValueError` for empty
        `api_key` / `api_secret` and for any value starting with
        `your_`
  - [ ] `BinanceClient.set_testnet` is deleted
  - [ ] `init_binance_rest_client` / `init_binance_ws_client` are
        deleted
  - [ ] `rg "set_testnet" --type=py` and
        `rg "init_binance_(rest|ws)_client" --type=py` both return
        zero matches in `src/`
  - [ ] Unit tests cover empty / placeholder / valid combinations

### T-019c — [refactor] Rename `BinanceWebSocketClientOff` → `BinanceWebSocketClient`
- Scope: `git mv src/infra/exchange/binance_ws_client_off.py
  src/infra/exchange/binance_ws_client.py`, class rename, import
  updates in `src/runner.py:12,53,461`,
  `src/market_collector/collector.py:11,36`,
  `scripts/run_simulation.py:31,124`, `src/infra/exchange/__init__.py:7`
- Design: `docs/DESIGN.md` § 3.1 — the WS client is the only one in the
  repo, the `_off` suffix and the `Off` class alias are confusing
- Status: ⚪ 0%
- Acceptance:
  - [ ] No `binance_ws_client_off.py` file; no `BinanceWebSocketClientOff`
        symbol; `rg "BinanceWebSocketClientOff" --type=py` is empty
  - [ ] All import sites updated to `BinanceWebSocketClient`
  - [ ] mypy + lint + unit + integration suite still green (no
        behaviour change; rename only)

### T-019d — [feature] Hardened `Runner.switch_mode` (lock + idempotent + mode enum)
- Scope: `src/runner.py:421-472` (`switch_mode` body),
  `src/runner.py:52-53` (`__init__` adds `self._mode_lock` and
  `self.mode: Mode`), `src/telegram_bot/handlers.py:573-606` (read
  `runner.mode` instead of `runner.config.binance.testnet`;
  catch `RunnerBusy` and reply with a friendly error),
  `src/telegram_bot/keyboards.py:34-41` (no behaviour change,
  regression test that the label still matches the new enum)
- Design: `docs/DESIGN.md` § 9 (Runner) — `switch_mode` is the
  runtime mode switch; concurrent or duplicated `/mode` calls must
  not race
- Status: ⚪ 0%
- Acceptance:
  - [ ] `Runner.__init__` adds `self._mode_lock = asyncio.Lock()` and
        `self.mode: Mode = Mode.TESTNET` (enum defined in this
        sub-task; one of `Mode.TESTNET` / `Mode.LIVE`)
  - [ ] `switch_mode` body is wrapped in
        `async with self._mode_lock:` after the same-value early
        return
  - [ ] Concurrent different-value calls raise `RunnerBusy` (new
        exception in `src/utils/exceptions.py` or wherever the
        project keeps its exception hierarchy)
  - [ ] `telegram_bot.handlers.handle_switch_mode` reads
        `current_mode = runner.mode`; on `RunnerBusy` it sends a
        "switch already in progress" message and does not call
        `switch_mode` again
  - [ ] Unit tests cover same-value no-op, different-value flip,
        `RunnerBusy` on concurrent calls, mode enum sync with
        `config.binance.testnet`

### T-019e — [docs] Env-var cleanup + ADR-005
- Scope: `.env.template:10-12`, `.env.staging.tmpl:30-33`,
  `.env.production.tmpl:31-33`, `docker-compose.prod.yml:141-145,186-190`,
  `tests/conftest.py:32-36`, `tests/integration/conftest.py:17-18`,
  `docs/adrs/adr-005-binance-config-unification.md` (new),
  `docs/SCOPE.md` (new "Switching modes" section),
  `docs/HANDOFF.md` (Risks entry for the clean break)
- Design: scope-and-design § "Switching modes"
- ADR: **new** [ADR-005](adrs/adr-005-binance-config-unification.md)
  — captures the config collapse and the `BINANCE__*` env convention
- Status: ⚪ 0%
- Acceptance:
  - [ ] All six files use the canonical
        `BINANCE__TESTNET` / `BINANCE__TESTNET__API_KEY` /
        `BINANCE__TESTNET__API_SECRET` / `BINANCE__LIVE__API_KEY` /
        `BINANCE__LIVE__API_SECRET` / `BINANCE__SDK` form
  - [ ] `.env.template` carries a comment block explaining the `__`
        delimiter comes from pydantic-settings
        `env_nested_delimiter`
  - [ ] ADR-005 documents: (1) collapse to one `Settings.binance`,
        (2) `env_nested_delimiter = "__"`, (3) clean break (no
        alias env vars), (4) the placeholder-rejection policy, (5)
        the locked + idempotent `switch_mode` shape
  - [ ] `docs/SCOPE.md` "Switching modes" section lists the three
        supported paths (YAML, env var, Telegram `/mode`) and the
        precedence order
  - [ ] `docs/HANDOFF.md` Risks entry documents the clean break

### T-019f — [test] Unit coverage for the live/testnet branch and `switch_mode`
- Scope: `tests/unit/test_binance_config.py` (new),
  `tests/unit/test_runner_switch_mode.py` (new)
- Design: `docs/DESIGN.md` § 9 (Runner), § 3.1 (Market Data Collector)
- Status: ⚪ 0%
- Acceptance:
  - [ ] `tests/unit/test_binance_config.py` covers:
        - `api_key` / `api_secret` selection by `testnet` flag
        - `sdk` field pass-through
        - `BinanceClient.__init__` rejects empty strings
        - `BinanceClient.__init__` rejects `your_*` placeholders
        - WS URL builder for all four
          (testnet/live × futures/spot) combinations
        - env-var binding via `env_nested_delimiter` (set
          `BINANCE__TESTNET=false` in `monkeypatch.setenv` and
          construct `Settings.from_yaml(...)` to confirm the flag
          flips)
  - [ ] `tests/unit/test_runner_switch_mode.py` covers:
        - same-value early-return (lock NOT acquired)
        - different-value flips `config.binance.testnet` and
          rebuilds both `BinanceClient` and `BinanceWebSocketClient`
        - DB name rebased as `f"{base}_{env}"`
        - Redis db rebased as `0` (testnet) or `1` (live)
        - `RunnerBusy` raised on concurrent different-value switch
        - `runner.mode` enum updated to match `config.binance.testnet`
  - [ ] ≥80 % line coverage on `tests/unit/test_binance_config.py`
        and `tests/unit/test_runner_switch_mode.py` (SCOPE SLO);
        the underlying `src/` modules targeted at ≥80 % on the
        changed lines
  - [ ] No new integration tests required (T-019f is pure unit;
        T-019e mechanical env-var updates in
        `tests/integration/conftest.py:17-18` are covered by the
        existing integration suite's import-time smoke check)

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

**Current highest number:** T-019
**Next task:** T-020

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
| 2026-06-11 | 1.9     | T-018b/c/d code-complete: job + 4 metrics + deduped alert (T-018b), scheduler + Runner wiring with explicit `BasePositionManager`-not-`PortfolioManager` binding test + runtime guard (T-018c), and end-to-end integration test asserting real metrics scrape + alert path (T-018d). 33 new unit tests + 4 new integration tests, 97% line coverage on `src/position_reconciler/`. Test migration: 2 misclassified unit-test files (T-014 set-leverage block + circuit-breaker file) moved to `tests/integration/` and marked with `pytestmark = pytest.mark.integration` because they instantiate `BinanceClient(testnet=True)` — the testnet mode flag is the integration boundary regardless of whether the test happens to mock the network call. Suite split: 523 unit + 33 integration. YAML `position_reconciler` block deferred (Pydantic defaults are sufficient). Pre-existing `test_runner_symbol_cleanup.py::test_bootstrap_starts_collector_and_restarts` failure is unrelated to T-018 and present on the clean tree. | Dev |
| 2026-06-11 | 1.10    | T-018e code-complete: TRACKER sub-tasks T-018a–d all 🔵 100 % with per-sub-task evidence; T-018e flipped to 🔵; HANDOFF refreshed (Context Snapshot now mentions shipped reconciler + corrected unit/integration split; Active Task at ~80 % pending PR; new Decisions Made entries for the `__init__` runtime guard, the Telegram cooldown-on-failure semantics, and the testnet-equals-integration rule; Changes Since Last Session now covers all 5 T-018 commits + the test fix; Validation & Evidence updated to 458/458 + 33/33 + 97 % module coverage; YAML-deferral moved to Risks). Pre-existing `test_bootstrap_starts_collector_and_restarts` failure also fixed in this session (`8323bc8`); the suite is now fully green. | Dev    |
| 2026-06-12 | 1.11    | T-019 added to Backlog: live/testnet switching fixes (6 sub-tasks T-019a–f). Audit on 2026-06-12 surfaced four defects (broken env-var path, three inconsistent env-var templates, dead code + confusing `_off` suffix, placeholder API keys pass the guard) plus the `binance` + `binance_rest` lockstep risk. Plan approved: full scope (collapse to one config), reject `your_*` and empty strings, lock + idempotent `switch_mode`, clean env-var break. New ADR-005 binding for the unification. Scope: `src/utils/config.py`, `src/runner.py`, `src/infra/exchange/{binance_client.py,__init__.py,binance_ws_client_off.py→binance_ws_client.py}`, `src/telegram_bot/handlers.py`, `.env*` templates, `docker-compose.prod.yml`, `tests/conftest.py`, `tests/integration/conftest.py`, two new test files. Highest task number bumped to T-019; next-task pointer moved to T-020. | Dev    |

---

## Relationship to Other Documents

- **SCOPE.md** — Tasks align with project goals and SLOs.
- **DESIGN.md** — Tasks reference design sections for technical context.
- **HANDOFF.md** — Active tasks appear in handoff `## Active Task(s)`.
- **methodology §5** — Task format and acceptance-criteria rules.
- **PR descriptions** — Link to tracker task numbers for traceability.
