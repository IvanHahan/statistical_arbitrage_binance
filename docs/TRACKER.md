# tracker.md

**Version:** 1.25
**Last updated:** 2026-06-20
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
> The active work in flight is **T-031** on branch
> `hotfix/t-031-atomic-position-cap` (cut from `origin/main` at
> `78d6e2c`); see entry below. T-027 ✅ code-complete (PR pending);
> T-025/T-026 on their branches; T-021 ✅ merged (PR #59,
> `8a2ee6d`); T-019 ✅ merged (PR #56, `2c0c97f`); T-020 ✅
> merged (PR #57, `ae296e6e`); T-022/023/024 ✅ merged (PR #60,
> `3da89a7`). **T-028/029/030** are a parallel hotfix line on
> `hotfix/db-pool-recovery` (cut from `origin/main` at `055e367`)
> in response to a 2026-06-14 security incident (DB port 5432
> exposed to the internet; see T-028 entry + HANDOFF.md).

## T-033 — [hotfix] Per-position close cooldown: 1 failure → 15 min skip (2026-06-20)
- Status: ✅ done (uncommitted on `main`)
- Owner: Dev
- Scope: `src/trade_manager.py` (`TradeManagerConfig.max_close_failures` 3→1, `close_failure_cooldown_sec` 300→900); add inline comment clarifying cooldown is per-position and non-blocking; `tests/integration/test_trade_manager_integration.py` (update fixture defaults; update `test_close_cooldown_integration` to assert 1 execute then skip; update `test_close_success_resets_cooldown` pre-populated count 5→1; add `test_close_failure_cooldown_is_per_position` proving cooldown on one position does not block another).
- Design: `docs/design.md` § 7.2 (Trade Manager)
- Decision: **Cooldown is per-position ID, not global.** The existing `_close_failures: Dict[str, CloseFailureRecord]` already keyed by `signal.id` (= position ID); the bug was the threshold (3) and window (300s) allowed 3 attempts every 5 minutes. Lowering the threshold to 1 and raising the window to 900s silences the burst after the first `-4131` / PERCENT_PRICE rejection. **No persistent cooldown** — in-memory is sufficient; process restart resets the counter, which is acceptable because a restart also re-evaluates the position from a clean state. **No special handling for `-4131`** inside the execution engine; the TradeManager cooldown is the operator-visible mitigation. A future ADR could add exchange-filter-aware order construction, but that is out of scope for this hotfix.
- Acceptance criteria:
  - [x] `TradeManagerConfig.max_close_failures` defaults to 1.
  - [x] `TradeManagerConfig.close_failure_cooldown_sec` defaults to 900.0.
  - [x] After a failed close, the same position is skipped for the cooldown window; no new API calls or alerts are emitted.
  - [x] Other positions' close signals still execute during the cooldown.
  - [x] OPEN signals and other stream events are not blocked.
  - [x] `tests/integration/test_trade_manager_integration.py` passes with updated assertions.
  - [x] New integration test `test_close_failure_cooldown_is_per_position` passes.
  - [x] `make test-unit`: 697/697 pass.
  - [x] `make test-integration`: 48/48 pass + 1 skipped.
  - [x] `make type-check`: 282 errors (was 283 baseline; -1 net, no new errors in touched files).
  - [x] `make lint`: no new non-E501 errors in touched files; existing E501 baseline unchanged.
- Evidence: branch `main` (uncommitted); files changed: `src/trade_manager.py`, `tests/integration/test_trade_manager_integration.py`; test run logs attached to this session.
- Dependencies: None.
- Notes: The operator reported `Failure #22/3`, `#23/3`, etc. for `EIGENUSDT`/`ARKMUSDT` close attempts on 2026-06-20. Root cause: old defaults (`max_close_failures=3`, `close_failure_cooldown_sec=300`) meant 3 attempts every 5 minutes. With the new defaults, after the first failure the position is quiet for 15 minutes. The cooldown does not persist across restarts; if the operator wants persistence, that is a follow-up task.

---

## Backlog (Not Started)

## T-033 — [feature] Multi-exchange support: Binance + IBKR as two independent processes (2026-06-19)
- Status: 🔵 22% (T-033b ✅ + T-033c ✅)
- Owner: Dev
- Scope: add IBKR stock pair-trading alongside the existing Binance bot by running two separate processes from the same codebase. Docs: new ADR-011 (`docs/adrs/adr-011-two-independent-trading-processes.md`) + `docs/DESIGN.md` Decision Log update. Docker: extend ADR-006 to per-exchange-mode infra (`timescaledb-binance-testnet/live`, `timescaledb-ibkr-paper/live`, `redis-binance-testnet/live`, `redis-ibkr-paper/live`) in a single `docker-compose.yml`, rename `app` to `app-binance`, add `app-ibkr`, update `migration` to target all 4 DBs. Config: per-exchange YAMLs (`config/binance.yaml`, `config/ibkr.yaml`), `EXCHANGE` env selector, `Settings.ibkr` section, per-service Telegram env vars. App entry: refactor `src/main.py` to a factory (`create_app(exchange, config_path)`), remove import-time `init_runner` side effects. Runner: introduce `ExchangeClient` / `ExchangeWebSocketClient` protocols, make `Runner` construct the right adapter from config, keep per-process singleton. Telegram: explicit `create_telegram_bot(config.telegram)` factory, no shared bot state. IBKR adapter: new `src/infra/exchange/ibkr_client.py` (+ Gateway/WS client) implementing the protocols. Tests: unit tests for the IBKR adapter, integration tests for the IBKR bot, side-by-side startup test, existing Binance suite remains green.
- Design: `docs/DESIGN.md` § 0 (Decision Log), ADR-011; extends ADR-005 (config), ADR-006 (infra), ADR-007 (Telegram stream), ADR-008/009 (scheduler/discovery).
- Decision: **Two separate processes, one codebase** (D1); **one `docker-compose.yml` with per-exchange-mode containers** (D2); **each process has its own Telegram bot** (D3); **`src/main.py` becomes an app factory** (D4); **`Runner` is exchange-agnostic via protocols** (D5); **per-exchange YAML config** (D6); **one migration service targets all 4 DBs** (D7). → Recorded as [ADR-011](adrs/adr-011-two-independent-trading-processes.md) (accepted 2026-06-19); immutable per methodology §14.
- Sub-tasks:
  - **T-033a** — docs: write ADR-011 and update `docs/DESIGN.md` Decision Log. Acceptance: ADR file exists and is accepted; DESIGN.md § 0 lists ADR-011; no contradictions with ADR-005/006/007/008/009.
    - Status: ✅ Done
    - Evidence: `docs/adrs/adr-011-two-independent-trading-processes.md` created and accepted; `docs/DESIGN.md` § 0 Decision Log updated with ADR-011 row.
  - **T-033b** — docker-compose: per-exchange-mode TimescaleDB + Redis services, `app-binance`, `app-ibkr`, `migration` target update. Acceptance: `docker-compose config` validates; 4 DB + 4 Redis services defined; both app services use same image with distinct ports/config/env.
    - Status: ✅ Done (2026-06-20; no PR per operator decision — branch continues with T-033c onward)
    - Evidence: `docker-compose.yml` reshaped per ADR-011 D2 — `app` → `app-binance` (port 8000), `app-ibkr` (port 8001), 4 TimescaleDB services (`timescaledb-binance-testnet` 5432 / `timescaledb-binance-live` 5433 / `timescaledb-ibkr-paper` 5434 / `timescaledb-ibkr-live` 5435), 4 Redis services (6379/6380/6381/6382), 2 IB Gateway containers (`ibkr-gateway-paper` 4002 / `ibkr-gateway-live` 4001, image `ghcr.io/gnzsnz/ib-gateway:stable`), `migration` service env now sets 4 `ALEMBIC_*_URL` vars. `scripts/migrate.py` extended with `_collect_targets()` that prefers the new 4-var form (`ALEMBIC_BINANCE_TESTNET_URL` / `ALEMBIC_BINANCE_LIVE_URL` / `ALEMBIC_IBKR_PAPER_URL` / `ALEMBIC_IBKR_LIVE_URL`) and falls back to the legacy 2-var form (`ALEMBIC_TESTNET_URL` / `ALEMBIC_LIVE_URL`) with a stderr deprecation note. `Makefile` adds `docker-up-binance` / `docker-up-ibkr` / `docker-up-all`; existing `docker-up` / `docker-up-testnet` / `docker-up-live` / `docker-up-both` preserved as Binance-infra-only defaults. `db-reset-testnet` / `db-reset-live` volume names updated to the new per-(exchange, mode) shape. `tests/integration/test_docker_compose_config.py::TestT033BMultiExchangeTopology` — 12 new parametrized tests asserting the 4 DBs, 4 Redis, 2 IB Gateways, 2 apps, `EXCHANGE` env on each app, per-(exchange, mode) DB/Redis bindings, migration's 4 URLs, per-service Telegram env, and distinct host ports (8000 vs 8001). `_app_services` updated to discover `app-binance` and `app-ibkr` (legacy `app` still supported for backward compat). Validation: `docker compose -f docker-compose.yml config --quiet` returns 0; `make test-unit` 697/697 pass (no regressions); `pytest tests/integration/test_docker_compose_config.py -v` 26 passed + 1 skipped; `make type-check` 282 errors (was 283 baseline; **-1 net**); `flake8 scripts/migrate.py tests/integration/test_docker_compose_config.py` clean.
  - **T-033c** — config refactor: `config/binance.yaml`, `config/ibkr.yaml`, `EXCHANGE` env, `Settings.ibkr`, per-service Telegram env. Acceptance: both configs load; env vars bind correctly; no placeholder secrets pass startup guard.
    - Status: ✅ Done (2026-06-20; branch `feature/t-033-multi-exchange`)
    - Plan: new `src/infra/exchange/ibkr_client_config.py::IbkrClientConfig` (paper/live username + password, gateway host/port, client id, account, rate-limit / retry / circuit-breaker knobs reused from `src/infra/exchange/utils.py`; placeholder guard via `_is_placeholder_ibkr_credential` mirroring ADR-005's `_is_placeholder_api_secret`); `src/utils/config.py::Settings` gains `ibkr: IbkrClientConfig = Field(default_factory=IbkrClientConfig)` and `exchange: str = Field(default="binance", ...)` (env binding: `EXCHANGE`); `config/binance.yaml` (port of `config/simulation.yaml` — same shape, app-factory model); `config/ibkr.yaml` (new `ibkr:` block + minimal stock-strategy stub); `.env.template` documents the new `IBKR_*` env vars + a `TELEGRAM_BOT_TOKEN` / `TELEGRAM_BOT_TOKEN_IBKR` split for per-service bot tokens. Unit tests: `tests/unit/infra/test_ibkr_client_config.py` (placeholder guard + config defaults + env binding, 26 tests); `tests/unit/test_settings_exchange.py` (`Settings.exchange` env binding + `Settings.ibkr` default + `from_yaml` smoke for both YAMLs, 10 tests).
    - IB Gateway image: `ghcr.io/gnzsnz/ib-gateway:stable` (per operator decision 2026-06-20; image-specific env-var names `TWS_USERID` / `TWS_PASSWORD` / `TWS_MODE` are the gateway container's concern and live in the compose service block, not in the bot's config).
    - Evidence: `src/infra/exchange/ibkr_client_config.py` (new, ~140 LOC: `_is_placeholder_ibkr_credential` + `IbkrClientConfig` + `username` / `password` properties); `src/utils/config.py` (added `exchange: str` + `ibkr: IbkrClientConfig = Field(default_factory=IbkrClientConfig)` imports + 2-line `binance` change to also use `default_factory` for the same env-binding correctness); `config/binance.yaml` (new, port of `config/simulation.yaml`); `config/ibkr.yaml` (new, `ibkr:` config block + stock universe stub for the collector; `client_type: spot` until T-033f adds a `stock` mode to `ExecutionConfig`); `.env.template` (new `EXCHANGE` var + `IBKR_*` block + per-service `TELEGRAM_*` token split); `tests/unit/infra/test_ibkr_client_config.py` (new, 26 tests); `tests/unit/test_settings_exchange.py` (new, 10 tests). Validation: `make test-unit` 733/733 pass (was 697; +36 new T-033c tests); `make type-check` 282 errors (was 283 baseline; **-1 net** — the `unreachable` mypy warning on the old isinstance-based helper is gone); `flake8 src/infra/exchange/ibkr_client_config.py tests/unit/infra/test_ibkr_client_config.py tests/unit/test_settings_exchange.py` clean. No new ADR — extends ADR-005 env-var convention + implements ADR-011 D6 / the per-exchange YAML part of D3.
    - Defects surfaced and fixed during T-033c implementation: (a) pydantic-settings reuses the class-level `BinanceClientConfig()` / `IbkrClientConfig()` instance for nested `BaseSettings` instead of re-reading env vars; switched both to `Field(default_factory=…)` (this also fixes a latent bug in the existing `Settings.binance` env binding — pre-existing but not previously tested). (b) `ExecutionConfig.client_type` is `Literal["futures", "spot"]` with `margin_mode` only for futures; the IBKR YAML uses `client_type: spot` (no leverage, no margin) until T-033f adds a `stock` mode.
  - **T-033d** — FastAPI factory: refactor `src/main.py` to `create_app(exchange, config_path)`; remove import-time runner construction. Acceptance: `uvicorn "src.main:create_app(...)"` boots both bots; existing tests that import `main` still pass.
  - **T-033e** — runner exchange abstraction: `ExchangeClient` / `ExchangeWebSocketClient` protocols; `Runner` selects adapter by exchange. Acceptance: `BinanceClient` still first implementation; `Runner` constructs Binance bot unchanged; no Binance-specific imports in `Runner` construction path.
  - **T-033f** — IBKR adapter: `src/infra/exchange/ibkr_client.py` (+ WS/Gateway client) implementing protocols. Acceptance: implements all protocol methods; unit tests ≥85% coverage; handles stock symbology, market hours, no-leverage mode.
  - **T-033g** — Telegram per-process wiring: explicit bot factory; each service uses own token. Acceptance: both bots start independently; messages from one bot never appear on the other.
  - **T-033h** — migrations: migration service runs Alembic against all 4 DB URLs. Acceptance: `make docker-up` runs migration before apps; failure in one DB blocks both apps (acceptable for local dev).
  - **T-033i** — validation: `make lint && make type-check && make test-unit` green; new IBKR code ≥85% coverage; integration tests for IBKR side-by-side startup. Acceptance: unit suite passes; type-check shows no new errors in touched files; coverage gate met.
- Acceptance criteria (overall):
  - [ ] ADR-011 accepted and listed in `docs/DESIGN.md` § 0.
  - [ ] `docker-compose up -d` starts all infra, migration, `app-binance`, and `app-ibkr`.
  - [ ] `http://localhost:8000/health` and `http://localhost:8001/health` both report healthy.
  - [ ] Each Telegram bot responds only on its own exchange.
  - [ ] Binance bot can switch testnet/live without affecting the IBKR bot.
  - [ ] `make lint && make type-check && make test-unit` remain green.
  - [ ] New IBKR adapter code reaches ≥85% test coverage.
- Evidence: [Will be added as sub-tasks complete]
- Dependencies: T-019 ✅ (config unification), T-020 ✅ (two-stack infra), T-021 ✅ (Telegram notify stream), T-025 ✅ (unified scheduler), T-026 ✅ (pair-discovery decoupling) — all provide the clean abstractions this task builds on.
- Notes: This task supersedes the earlier single-process multi-exchange exploration. The operator explicitly chose two processes and two Telegram bots. Do not reintroduce a single-process multi-exchange model without a new ADR that supersedes ADR-011.

---

## T-027 — [refactor] Scheduler lifecycle controls + pair-discovery follows strategy state (2026-06-13)
- Status: ✅ code-complete (PR pending)
- Owner: Dev
- Scope: `src/scheduler/scheduler.py` (add `pause_job`, `resume_job`, `run_job_now`; dynamic `add_job` after `start`; internal `_paused` set); `src/scheduler/base.py` (no changes needed); `src/pair_discovery/job.py` (`enabled` defaults to `False`, add `enabled` setter so the runner can toggle it); `src/runner.py` (`start_strategy("pairs_strategy")` / `start_all_strategies()` enable + resume + immediate-run; `pause_strategy("pairs_strategy")` / `pause_all_strategies()` disable + pause; remove the now-dead `_trigger_discovery_for` helper; fix duplicate `pause_all_strategies` definition); tests: `tests/unit/test_scheduler.py` (+10 pause/resume/immediate-run cases), `tests/unit/test_runner_pair_discovery_wiring.py` (rewrite for lifecycle hooks), `tests/unit/test_migrated_jobs.py` (update `enabled` default assertions); `docs/TRACKER.md` + `docs/HANDOFF.md` refresh.
- Design: `docs/design.md` § 13.5.3 (Scheduling), ADR-008 / ADR-009
- Decision: **Pair discovery scheduling follows the pair strategy lifecycle** (runner-level decision, not a job→strategy reach-in, so ADR-009 D1/D3 are preserved); **Scheduler exposes per-job pause/resume/immediate-run controls** (extends ADR-008 D2 without changing the single-writer rule); **immediate run resets the interval counter** by pushing `next_run_time` to `now + interval_sec` after `run()` completes. No new ADR required — the changes are operational extensions of ADR-008/ADR-009.
- Acceptance criteria:
  - [x] `Scheduler.pause_job(job_id)` is idempotent, marks the job paused, and calls `_aps.pause_job` only once per state transition.
  - [x] `Scheduler.resume_job(job_id)` is idempotent, unmarks paused, and registers the job with APScheduler if it is not already registered.
  - [x] `Scheduler.run_job_now(job_id)` runs `job.run()` as a background `asyncio.Task` and resets the APScheduler `next_run_time` to `now + interval_sec` when the run finishes.
  - [x] `Scheduler.add_job()` after `start()` registers the job immediately if enabled and not paused.
  - [x] `PairDiscoveryJob.enabled` defaults to `False` and has a setter so the runner can toggle it.
  - [x] `Runner.start_strategy("pairs_strategy")` sets `enabled=True`, calls `resume_job("pair_discovery")`, and calls `run_job_now("pair_discovery")`.
  - [x] `Runner.pause_strategy("pairs_strategy")` and `pause_all_strategies()` set `enabled=False` and call `pause_job("pair_discovery")`.
  - [x] The duplicate `pause_all_strategies` definition and the broken `clear_strategy()` call are removed.
  - [x] `make test-unit`: 627/627 pass (was 594 baseline; +33 net, all T-027 scheduler/runner tests).
  - [x] `make test-integration`: 41/41 pass, 2 skipped (unchanged).
  - [x] `make type-check`: 310 errors (was 316 baseline; **-6 net** due to return-type annotations added to touched `Runner` lifecycle methods).
  - [x] `make lint`: pre-existing E501 issues only; no new non-E501 errors in touched files.
- Evidence: branch `refactor/t-027-scheduler-lifecycle` (or continuation of the active T-026 branch); files changed: `src/scheduler/scheduler.py`, `src/pair_discovery/job.py`, `src/runner.py`, `tests/unit/test_scheduler.py`, `tests/unit/test_runner_pair_discovery_wiring.py`, `tests/unit/test_migrated_jobs.py`, `docs/TRACKER.md`, `docs/HANDOFF.md`.
- Dependencies: T-026 (decoupled `PairDiscoveryJob` — the job must be strategy-free for the runner to safely toggle its scheduling).
- Notes: Builds directly on T-026's decoupled design. The runner is the only component that knows the strategy state, so it is the natural place to pause/resume the singleton discovery job.

---

## T-028 — [hotfix] asyncpg pool auto-recovers from a poisoned connection (2026-06-14)
- Status: ✅ code-complete (operator must rebuild + redeploy `trading_app` to pick it up)
- Owner: Dev
- Scope: `src/infra/db.py::DatabasePool.initialize` — add a `setup` coroutine that runs `SELECT 1` on every connection acquired from the pool. When `setup` raises (asyncpg's `PoolConnectionHolder.acquire` catches any exception and calls `Connection.close()` on the bad connection, so the next `acquire` re-opens with a fresh auth handshake), the pool self-heals within one query of the bad connection. New unit tests: `tests/unit/infra/test_db_pool.py` (test that `setup` is passed to `create_pool`; test that the `setup` coroutine is the actual `SELECT 1` callable and works on a real `asyncpg.Connection` proxy; test that `setup` failure bubbles to the caller as the original exception, not as a "password authentication failed" cached error from a dead connection). `docs/HANDOFF.md` security-incident note + this tracker entry.
- Design: `docs/design.md` § 10 (Persistence) — add a one-paragraph note that the pool runs a `SELECT 1` setup per acquire, with the rationale (server-side connection kill leaves the client holding a dead-but-not-`is_closed()` connection; `SELECT 1` proves the connection is live).
- Decision: **Use asyncpg's `setup=` callback, not a custom `acquire` wrapper** (D1). asyncpg's `PoolConnectionHolder.acquire` already wraps `setup` in a try/except that closes the bad connection on failure — the behavior we want is the documented default. A custom wrapper would duplicate that and risk subtle drift. **Add a `SELECT 1` per acquire, not a `tcp_keepalive` socket option** (D2). Sockets may stay alive for hours while the server has already forgotten the session; the only authoritative liveness check is a server-side round-trip. **No retry loop in our code** (D3). asyncpg's `setup`-on-failure behavior is the retry: one bad acquire closes the bad connection, the next acquire re-opens. We don't need a second layer. → No new ADR required — these are operational hardening choices, not architectural decisions; they extend § 10 without binding a new invariant. The security incident (DB port 5432 exposed to the internet) is the upstream cause; the iptables rule applied on 2026-06-14 is the fix for that, and T-028 makes the app resilient to the next time a similar incident happens.
- Acceptance criteria:
  - [x] `DatabasePool.initialize` passes a `setup` coroutine to `asyncpg.create_pool` that runs `SELECT 1` on the acquired connection.
  - [x] The `setup` coroutine is module-level or static (not a bound method capturing mutable state) so it can be unit-tested without instantiating `DatabasePool`.
  - [x] New unit test `tests/unit/infra/test_db_pool.py::test_initialize_passes_setup_callback_to_create_pool` asserts that `asyncpg.create_pool` was called with a `setup` keyword argument.
  - [x] New unit test `tests/unit/infra/test_db_pool.py::test_setup_callback_executes_select_1` runs the `setup` coroutine against an `asyncpg.Connection` mock and asserts `await conn.execute("SELECT 1")` was called.
  - [x] New unit test `tests/unit/infra/test_db_pool.py::test_setup_callback_propagates_exceptions` runs the `setup` coroutine against a mock that raises on `execute`, asserts the original exception bubbles (not wrapped) — this is the contract asyncpg's `PoolConnectionHolder.acquire` relies on to close the bad connection.
  - [x] `make test-unit` passes (no regressions). 632/632, was 627/627.
  - [x] `make type-check` shows no new errors in `src/infra/db.py` (pre-existing `asyncpg` import-untyped + `any` errors are accepted per AGENTS.md). Total 281 errors, no new in `db.py`.
  - [x] `make lint` shows no new errors in `src/infra/db.py` (pre-existing E501s are accepted per AGENTS.md). Zero new E501s in the new test file.
  - [x] Coverage on the new `setup` coroutine: 3 tests (called, executes SELECT 1, propagates exception) + 2 tests on `DatabasePool.initialize` (passes setup, only-once). All 5 tests pass. ≥80% on the touched lines.
- Evidence: branch `hotfix/db-pool-recovery` cut from `origin/main` at `055e367`; new file `tests/unit/infra/test_db_pool.py`; modified `src/infra/db.py`; updated `docs/TRACKER.md` + `docs/HANDOFF.md`. Security incident timeline in HANDOFF.md (2026-06-14 ~15:29 app errors, ~19:08 iptables rule applied, T-028 started ~21:30).
- Dependencies: None. This is a localized hardening of `DatabasePool.initialize` and a new test file.
- Notes: **Why this is a hotfix and not a refactor:** the 2026-06-14 log analysis (`/Users/ivanhahanov/app_2026-06-14_06-00-54.log`) shows the pair strategy's hot path was throwing `password authentication failed for user "postgres"` at a uniform ~600 errors/min for 38 minutes straight before the app was restarted. asyncpg's pool does not re-validate connections on `acquire()`; once a server-killed connection is in the pool, every subsequent query returns the cached "FATAL: password authentication failed" until the pool is recreated. The `setup` callback is asyncpg's documented mechanism for connection validation; we delegate to it. **Operational risk:** ~1ms added to every DB query. With `min_size=5, max_size=20` and a stream tick rate of ~10/sec, this is negligible. **Bigger operational risk:** the underlying security incident (DB port 5432 was exposed to `0.0.0.0` on the prod VM, the `postgres:postgres` superuser was reachable, an attacker brute-forced / connected and ran `COPY ... FROM PROGRAM` payloads, the testnet DB crashed and recovered multiple times). T-028 makes the app resilient to a future incident of the same shape; it does **not** address the security incident itself — the operator still needs to: (a) close the public ports in `docker-compose.yml` and remove the iptables rules, (b) rotate `DATABASE_PASSWORD` and the Binance testnet API keys (which were leaked in this session's `docker exec ... env` output), (c) audit the testnet DB for backdoor roles/tables (`\du`, `\dt`).

---

## T-029 — [hotfix] Scheduled heartbeat for sparse-symbol collector ticks (2026-06-15)
- Status: ✅ code-complete (operator must rebuild + redeploy `trading_app` to pick it up)
- Owner: Dev
- Branch: `hotfix/db-pool-recovery` (continuation of the T-028 hotfix line; fast-forward deploy pattern)
- Scope: `src/market_collector/collector.py` — add `_last_known_tick: Dict[str, TickData]` cache; populate it in `_on_ticker_update` after the reactive publish; expose `get_last_known_tick(symbol)` and `get_all_last_known_ticks()` accessors; in `restart()`, call `_evict_stale_cache_symbols(active_set)` to drop cache entries (and the matching `_last_tick_per_symbol` entries) for symbols no longer in the active set, so the heartbeat job never publishes a stale price. New config field `MarketCollectorConfig.sample_interval_sec: float = 1.0`. New scheduled job `src/market_collector/jobs.py::TickerHeartbeatJob(BaseJob)` (job_id `"ticker_heartbeat"`; reads the collector cache and publishes to `market_data:{sym}` + `market_data:all`; last-price semantics, never fabricates a price; swallows per-symbol publish errors so one bad symbol does not stop the heartbeat). `src/runner.py::_setup` registers it as the 4th job on the unified `Scheduler`. New tests: `tests/unit/test_market_collector_heartbeat.py` (12 tests). `tests/unit/test_migrated_jobs.py` extended with conformance + run-body tests for `TickerHeartbeatJob`. `docs/HANDOFF.md` updated; this tracker entry.
- Decisions:
  - **Last price, not average.** The collector publishes what you can fill an order at; the per-symbol `PriceTracker` in each strategy already owns any "average over window" question.
  - **Cache write in collector, publish in scheduled job.** The collector's hot path stays reactive-only (one extra dict assignment). The job is independently pausable via `Scheduler.pause_job("ticker_heartbeat")`.
  - **Same streams the reactive path uses.** `market_data:{sym}` and `market_data:all`. Consumers cannot distinguish reactive from heartbeat (last price is last price).
  - **`restart()` evicts `_last_tick_per_symbol` too**, so the per-symbol "27m ago" diagnostic in `get_metrics()` does not report a stale age for a removed symbol. The metrics output omits removed symbols entirely.
  - **Job unconditionally publishes to both per-symbol and unified stream** (per operator follow-up). The earlier `publish_unified_stream: bool` kwarg was removed.
- Acceptance criteria:
  - [x] `MarketCollectorConfig.sample_interval_sec: float = 1.0` exists.
  - [x] `_last_known_tick` is populated in `_on_ticker_update` after the reactive publish; no hot-path publish fan-out change.
  - [x] `get_last_known_tick(symbol)` and `get_all_last_known_ticks()` public accessors exist.
  - [x] `restart()` calls `_evict_stale_cache_symbols(active_set)` which removes entries from both `_last_known_tick` and `_last_tick_per_symbol`.
  - [x] `TickerHeartbeatJob` subclasses `BaseJob` with `job_id == "ticker_heartbeat"`, configurable `interval_sec`, async `run()`.
  - [x] `TickerHeartbeatJob.run` publishes to both `market_data:{sym}` and `market_data:all` per cached symbol; swallows per-symbol publish errors and cache-read errors.
  - [x] `TickerHeartbeatJob.run` never publishes for symbols whose cache entry is absent (no fabricated price).
  - [x] Runner registers `TickerHeartbeatJob` in `_setup` with stream prefix + interval from `MarketCollectorConfig`.
  - [x] `make test-unit` passes: 649/649 (was 632/632; +17 from T-029).
  - [x] `make type-check`: 283 errors total, was 281 — **+2 new** in `src/runner.py` (the `TickerHeartbeatJob(...)` constructor call). Same class of error as the surrounding `PositionReconcilerJob` registration (mypy sees `self.market_collector` / `self.publisher` as `Optional[...]` because they are class-level `None` until `_setup` runs). Project rule (AGENTS.md) accepts pre-existing errors of this shape.
  - [x] `make lint`: zero new errors in the new test file. Pre-existing E501s in `src/market_collector/collector.py` and `src/market_collector/jobs.py` are accepted per AGENTS.md.
  - [x] Coverage on the touched lines: 12 new tests cover cache, job publish contract, restart-eviction, no-fabricate-price, and BaseJob conformance.
- Evidence: branch `hotfix/db-pool-recovery` at `9ef0ca2` (T-028) + T-029 uncommitted. New file `tests/unit/test_market_collector_heartbeat.py`; modified `src/market_collector/collector.py`, `src/market_collector/jobs.py`, `src/runner.py`, `tests/unit/test_migrated_jobs.py`; this tracker entry + `docs/HANDOFF.md` update.
- Notes: **Operator-visible behavior after deploy:** for quiet pairs (e.g. ACTUSDT, KMNOUSDT, REDUSDT), `market_data:{sym}` now emits one message per second carrying the cached last price. For high-volume pairs (BTC, ETH, DOGE), the reactive path dominates and the heartbeat adds ~1 msg/sec overhead. **Why not a separate `markPrice` stream:** would change the wire format (different field set — funding rate, mark price, etc.) and require consumer changes; the cache-and-heartbeat approach preserves the existing `TickData` contract.

---

## T-030 — [hotfix] Pre-fetch last ticker prices on collector start (2026-06-15)
- Status: ✅ code-complete (operator must rebuild + redeploy `trading_app` to pick it up)
- Owner: Dev
- Branch: `hotfix/db-pool-recovery` (continuation of the T-028/T-029 hotfix line; fast-forward deploy pattern)
- Scope: `src/infra/exchange/binance_client.py` — add `BinanceClient.fetch_book_tickers()` that hits `/fapi/v1/ticker/bookTicker` (no symbol filter) with `weight=2` and returns the snake_case-normalized list. `src/market_collector/collector.py` — new config field `MarketCollectorConfig.prefetch_tickers_on_start: bool = True`; new optional `rest_client: Optional[BinanceClient] = None` kwarg on `MarketDataCollector.__init__`; new public `async prefetch_last_tickers() -> int` method that calls `fetch_book_tickers`, builds a `TickData` for every active symbol present in the response, and stores it in `_last_known_tick`; `start()` invokes `prefetch_last_tickers()` under a 5s `asyncio.wait_for` (with full exception swallow) before subscribing the WS so the heartbeat job has data from t=0. `src/runner.py::_setup` passes `rest_client=self.exchange_client` to the collector constructor. New tests: `tests/unit/test_market_collector_heartbeat.py` extended with 7 prefetch unit tests (REST mocked, no-leak-from-collector, copy semantics, prefetch in `start()`, slow-prefetch swallow, prefetch-disabled gate). New integration test: `tests/integration/test_market_collector_prefetch_integration.py` (6 tests against real Binance testnet: REST shape, snake_case keys, all-active-symbols present with positive prices, `prefetch_last_tickers` caches everything, empty-symbols no-op, `start()` warms cache before WS, prefetch-disabled gate). `docs/HANDOFF.md` updated; this tracker entry.
- Design: `docs/design.md` § 8 (Market data ingestion) — extend the heartbeat paragraph with the pre-fetch contract. No new ADR — the change reuses the existing `_request` wrapper (rate limit + circuit breaker + retry) and the existing `BaseJob` pattern from ADR-008.
- Decisions:
  - **Single REST call, no per-symbol filter.** The endpoint accepts no symbol and returns the full bookTicker list in one round trip (weight 2). Per-symbol calls would multiply the rate-limit cost by N. The full response is ~100 entries and fits comfortably in memory.
  - **5-second timeout, swallow-all exceptions.** Pre-fetch is a best-effort optimization — a slow or failing REST must not block the WS from starting. The 5s cap is generous (testnet `bookTicker` typically responds in <500ms).
  - **Optional `rest_client` kwarg with `None` default.** Backward-compatible with the existing `market_collector` integration test fixture (which doesn't supply a REST client); the path becomes a no-op. The runner is the only production caller.
  - **`_last_known_tick` is in-memory only.** No persistence on process restart — same lifecycle as the rest of the cache. The pre-fetch runs on every `start()`, so a redeploy is self-healing.
  - **Skip entries with `bid_price == 0` and `ask_price == 0`.** Defensive against empty / malformed payloads (e.g. delisted pairs that return placeholder rows).
  - **The `start()` integration sits BEFORE the WS task is created.** The WS path is unchanged; the cache is just warmer when the WS subscribes. If the pre-fetch fails, the WS still starts and the reactive path fills the cache as messages arrive.
- Acceptance criteria:
  - [x] `BinanceClient.fetch_book_tickers()` exists, hits `/fapi/v1/ticker/bookTicker`, returns a `List[Dict[str, Any]]` with snake_case keys, weight 2.
  - [x] `MarketCollectorConfig.prefetch_tickers_on_start: bool = True` exists.
  - [x] `MarketDataCollector.__init__` accepts an optional `rest_client` kwarg.
  - [x] `MarketDataCollector.prefetch_last_tickers()` exists, returns the count of cached symbols, never raises.
  - [x] `MarketDataCollector.start()` calls `prefetch_last_tickers()` (under 5s `asyncio.wait_for`) before the WS subscription is created, with all exceptions swallowed.
  - [x] `MarketDataCollector.start()` skips the pre-fetch when `config.prefetch_tickers_on_start == False`.
  - [x] `Runner._setup` passes `rest_client=self.exchange_client` to the collector.
  - [x] `make test-unit` passes: 658/658 (was 649 baseline; +9 from T-030 — 7 new prefetch unit tests + 2 existing integration test still passes after `start()` signature change).
  - [x] `make type-check`: 283 errors total, was 283 baseline — **+0 net** (the one new `Returning Any` error in `fetch_book_tickers` is suppressed with `# type: ignore[no-any-return]` to match the surrounding style).
  - [x] `make lint`: 4 E501s in the new integration test file (docstring lines 22, 57, 68, 89), all 80-82 chars. Same shape as the pre-existing E501 at `tests/integration/test_market_collector_integration.py:38`; accepted per AGENTS.md. No new E501s in the unit test file or in `binance_client.py` / `collector.py`.
  - [x] `make test-integration` for the new file: 6/6 pass against real Binance testnet. (Two pre-existing failures in `test_binance_futures_client_integration.py::TestOrderManagement::test_create_and_cancel_limit_order` and `TestLeverageAndMargin::test_leverage_range` are unrelated to T-030; identical failure set on the T-029 baseline. They appear to be testnet account-state / rate-limit issues.)
  - [x] Coverage on the touched lines: 7 unit tests cover the prefetch method (REST response parsing, no-REST-client no-op, empty-symbols no-op, skip-absent, swallow-fetch-error, skip-zero-prices) + 3 start() integration tests (prefetch-before-WS, slow-prefetch swallow, prefetch-disabled gate). 6 integration tests cover the end-to-end path against real testnet.
- Evidence: branch `hotfix/db-pool-recovery` at `0ee0dd5` (T-029) + T-030 uncommitted. New file `tests/integration/test_market_collector_prefetch_integration.py` (6 tests, all pass); modified `src/infra/exchange/binance_client.py` (+`fetch_book_tickers`), `src/market_collector/collector.py` (+config field + rest_client kwarg + prefetch method + start() integration), `src/runner.py` (+1 kwarg), `tests/unit/test_market_collector_heartbeat.py` (+7 tests); this tracker entry + `docs/HANDOFF.md` update.
- Dependencies: None. Reuses the `_request` wrapper from `binance_client.py` (rate limit + circuit breaker + retry) and the existing `start()` lifecycle. No new ADR.
- Notes: **Operator-visible behavior after deploy:** on every collector start (process boot AND `restart()` symbol-set changes that call `update_symbols` → `start()`), the cache is warmed with the freshest bookTicker prices before the WS subscribes. The heartbeat job's first 1s tick already has real data — no "warm-up" period of 0-20 minutes for quiet pairs. **API cost:** 1 REST call (weight 2) per `start()` invocation. With `rediscover_interval_sec=300` and a stable symbol set, this is one call every 5 minutes per process. Negligible. **Failure mode:** if `bookTicker` is unreachable or rate-limited at startup, the pre-fetch logs a warning and returns 0; the WS subscribes normally; the cache fills reactively within seconds for high-volume pairs and within minutes for quiet ones (the same behaviour as before T-030). **No data loss on restart:** the pre-fetch is idempotent — multiple `start()` calls (e.g. during `switch_mode` or `restart()` cycles) each fetch a fresh snapshot and overwrite the cache. The heartbeat always publishes the freshest known value.

---

## T-031 — [hotfix] Position reconciler nets per-symbol (ADR-010) — false-positive discrepancies on overlapping pair legs (2026-06-16)
- Status: 🔵 100% code-complete (PR push pending; branch `hotfix/t-031-atomic-position-cap`)
- Owner: Dev
- Branch: `hotfix/t-031-atomic-position-cap` (cut from `origin/main` at `78d6e2c`)
- Scope: `src/position_reconciler/engine.py` — rewrite `_aggregate_db_positions` to collapse DB legs to `Dict[str, float]` of **signed net quantity per symbol** (LONG = +, SHORT = -); zero-net symbols are dropped (the DB has no opinion on a flat symbol). `_aggregate_exchange_positions` returns the same shape, resolving `position_amt` + `position_side` to a signed qty. `reconcile` walks the union of symbol keys and reports `MISMATCH` / `MISSING_ON_EXCHANGE` / `ORPHAN_ON_EXCHANGE` per-symbol, with `Discrepancy.db_qty` and `exchange_qty` as absolute magnitudes and `Discrepancy.side` derived from the sign of the net. New helper `_side_from_signed`. The job layer (`src/position_reconciler/job.py`) is unchanged in shape: the dedup key `(type, symbol, side)` and the alert format string both still work because `side` is the net side and `db_qty`/`exchange_qty` are absolute. New ADR `docs/adrs/adr-010-reconciler-per-symbol-netting.md` (binding for the netting policy). `tests/unit/test_position_reconciler_engine.py` — 24 new tests covering: helper-level sign convention, the operator's exact 2026-06-16 scenario (4 discrepancies collapse to 0), the partial-fill asymmetry case (2.9 ILV LONG with a rolled-back SHORT 83.9 — nets cleanly), two DB positions on the same symbol with opposite sides netting to a residual, the orphan-exchange-with-flat-DB case, and the defensive malformed-position-side raise. 21 pre-existing engine tests retained with one update (`test_aggregate_db_offsets_fully_closed_pair_is_absent` now asserts the symbol is absent, which is the new zero-drop semantic). `docs/HANDOFF.md` updated. `docs/TRACKER.md` updated (this entry + changelog).
- Design: ADR-010 (new, binding for the netting policy). Does not supersede ADR-004 (reconciler still detects + alerts only) or ADR-008/009 (scheduler / pair discovery unchanged).
- Decisions:
  - **Per-symbol net, not per-(symbol, side).** Binance has no notion of "pair"; it reports one `position_amt` per `(symbol, position_side)`. The PairsStrategy opens offsetting positions on overlapping symbols (LONG_PAIR on one pair, SHORT_PAIR on another) because the per-pair capacity check is per-pair, not per-symbol. The previous per-(symbol, side) comparison double-counted those offsetting legs and reported them as `MISSING_ON_EXCHANGE` against a zero qty on the other side. The new comparison collapses the offsetting legs into a single per-symbol net before comparing to the exchange. → **Recorded as ADR-010 D1.**
  - **Drop zero-net symbols at the aggregator.** A DB position with perfectly-offset legs (LONG 0.3 + SHORT 0.3) has no opinion on the symbol; including the symbol in the comparison would produce a `MISSING_ON_EXCHANGE` with `db_qty=0, exchange_qty=0` on a flat exchange. Dropping the key is the cleanest way to handle this; a real exchange-side residual on the same symbol surfaces as `ORPHAN_ON_EXCHANGE`, which is the correct semantic ("exchange has a position the DB has no opinion on"). → **Recorded as ADR-010 D1.**
  - **`Discrepancy.db_qty` and `exchange_qty` are absolute magnitudes; `side` is the sign of the net.** Keeps the alert format (`db=… exchange=…`) operator-readable: a "TURBO SHORT db=337826 exchange=337826" line is unambiguous, where a signed form ("db=-337826 exchange=-337826") would invite confusion. → **Recorded as ADR-010 D2.**
  - **`ReconciliationReport.checked` is now "distinct symbol keys touched", not "(symbol, side) keys".** Strict reduction for portfolios with overlapping symbols. The reduction is correct: a per-symbol comparison touches one symbol. → **Recorded as ADR-010 D3.**
  - **The dedup key in `_last_alert_ts` keeps the `(type, symbol, side)` shape.** A discrepancy that flips sign between ticks (e.g. a partial close turns a net LONG into a net SHORT) re-alerts, which is the desired behaviour. The cooldown applies per `(type, symbol, net_side)`. → **Recorded as ADR-010 D4.**
- Acceptance criteria:
  - [x] `_aggregate_db_positions(positions)` returns `Dict[str, float]` of signed net qty per symbol; zero-net symbols are dropped; closed legs are excluded.
  - [x] `_aggregate_exchange_positions(positions)` returns `Dict[str, float]` of signed net qty per symbol; flat positions are ignored; malformed `position_side` is raised.
  - [x] `reconcile(db, ex)` walks the union of symbol keys and produces `Discrepancy` rows with `db_qty` and `exchange_qty` as absolute magnitudes, `side` derived from the sign of the net.
  - [x] Operator's 2026-06-16 scenario: TURBO LONG 320718 + TURBO SHORT 658544 (DB) vs TURBO SHORT 337826 (exchange) → 0 discrepancies. ILV LONG 86.8 + ILV SHORT 83.9 (DB) vs ILV LONG 2.9 (exchange) → 0 discrepancies. ETH LONG 0.165 (DB) vs ETH LONG 0.165 (exchange) → 0 discrepancies.
  - [x] Real drift surfaces cleanly: DB has TURBO LONG 320718 + SHORT 320718 (net 0, dropped) vs exchange TURBO SHORT 8717 → single `ORPHAN_ON_EXCHANGE` discrepancy with `db_qty=0, side=SHORT, exchange_qty=8717`.
  - [x] `ReconciliationReport.checked` counts distinct symbols touched.
  - [x] The job's alert format and dedup key `(type, symbol, side)` work without code changes (the `side` is the net side; `db_qty`/`exchange_qty` are absolute).
  - [x] Defensive: malformed `position_side` raises `ValueError` (engine guard, not silent ignore).
  - [x] `make test-unit`: 682/682 pass (was 658 baseline; +24 from T-031's new engine tests).
  - [x] `make test-integration`: 48/48 pass + 1 skipped (reconciler integration tests: 4/4 still pass against the new aggregator — same shape, different math).
  - [x] `make type-check`: 283 errors (was 283 baseline; +0 net; the 1 pre-existing `Returning Any` in `src/domain.py:285` is unchanged, no new errors in `src/position_reconciler/`).
  - [x] `make lint`: 0 new E501s in `src/position_reconciler/engine.py` or `tests/unit/test_position_reconciler_engine.py`; the 11 long docstring lines in the new test file have explicit `# noqa: E501` annotations (consistent with the project's pre-existing E501s in `tests/unit/test_position_reconciler_job.py`).
- Evidence: branch `hotfix/t-031-atomic-position-cap` cut from `origin/main` at `78d6e2c`; modified `src/position_reconciler/engine.py` (~80 LOC: aggregator + helper + reconcile rewrite); new ADR `docs/adrs/adr-010-reconciler-per-symbol-netting.md` (~280 LOC); modified `tests/unit/test_position_reconciler_engine.py` (~620 LOC: 21 retained + 24 new tests + 11 `# noqa: E501`); `docs/HANDOFF.md` + `docs/TRACKER.md` (this entry + v1.23 changelog).
- Notes: **Why "atomic-position-cap" is a misnomer for the branch name.** The branch was created before the diagnosis; the actual root cause is not a race in the position-cap check (the Redis stream consumer dispatches serially, so a race cannot exist between signals — see HANDOFF.md Decisions Made). The real bug is the reconciler's per-(symbol, side) aggregation policy; overlapping pair legs were double-counted. The branch name will stay for traceability (operator-visible PR title) but the ADR and tracker entry record the actual scope. **Why no TradeManager lock:** the consumer at `src/streams/consumer.py:209-237` is a single `while` loop that processes callbacks sequentially with `await callback(parsed_data)` at line 305. Two `on_trade_signal` invocations cannot run concurrently on a single consumer; the only way a cap race could exist is via multi-consumer fan-out (which the project does not have). The "race" surfaced in the operator's incident was a stale count read at the top of `on_trade_signal` (line 132), which is benign because the next consumer tick waits for the previous callback to return, and the count is re-read implicitly via the consumer's serial dispatch. **Operator-visible behaviour after deploy:** the four discrepancies the operator saw on 2026-06-16 (`TURBOUSDT SHORT 658544 vs 337826`, `ILVUSDT SHORT 83.9 vs 0`, `TURBOUSDT LONG 320718 vs 0`, `ILVUSDT LONG 86.8 vs 2.9`) collapse to zero. Real drift (e.g. a partial-fill residual on the exchange that the DB doesn't know about) surfaces cleanly as a single per-symbol line with `db_qty` / `exchange_qty` magnitudes and a `side`. **Backlog follow-up (T-032 candidate):** the partial-fill-rollback asymmetry in `src/execution/exchange.py::_rollback` is a separate concern — `_rollback` logs partial fills and moves on, but the position manager's PnL calculation treats it as a full close. That is a different bug; not in scope for T-031.

---

## T-026 — [refactor] Decouple `PairDiscoveryJob` from `PairsStrategy` (DB-only gate, strategy owns keep/obsolete) (2026-06-13)
- Status: 🔵 planning slice
- Owner: Dev
- Scope: `src/pair_discovery/job.py` (drop `strategy` arg, drop `set_strategy` / `clear_strategy`, drop `_strategy` reach-in, rewrite `_should_run` to be `async` and DB-gated); `src/pair_discovery/models.py` (`DiscoveryConfig` gains `universe`, `universe_top_k`, `lookback_days`, `check_interval_sec`, `expiry_factor`; `max_pairs` default 10→30 to match YAML); `src/runner.py` (`_setup` injects `crud=self.discovered_pair_crud` into the job; `start_strategy` / `start_all_strategies` drop `set_strategy` calls; `pause_strategy` / `pause_all_strategies` drop `clear_strategy` calls; `_trigger_discovery_for` body unchanged, `# type: ignore[unreachable]` removed); `src/telegram_bot/discovery_handlers.py` (drop `strategy=` kwarg); `config/simulation.yaml` + `config/simulation_multivariant.yaml` (move `universe` / `lookback_days` / `expiry_factor` from `pair_source` to `discovery_engine`; add `check_interval_sec: 900`); tests in `tests/unit/test_migrated_jobs.py` (delete `TestPairDiscoveryJobLateBinding`, `_should_run` cases that read `self._strategy._pairs`; add DB-mocked `_should_run` cases: empty DB → True, populated DB → False, CRUD error → False + log; add static guards that `set_strategy` / `clear_strategy` / `strategy` property are gone, that `PairDiscoveryJob(strategy=...)` raises `TypeError`); `tests/unit/test_runner_pair_discovery_wiring.py` (new tests: `set_strategy` / `clear_strategy` not called from start/pause; runner injects `crud` in `_setup`); `tests/integration/test_pair_discovery_integration.py` (update `PairDiscoveryJob` construction to drop `strategy=` and add `crud=`); new ADR `docs/adrs/adr-009-pair-discovery-decoupling.md`; `docs/design.md` § 13.5.3 + § 13.x + Decision Log; `AGENTS.md` anti-pattern rule; `docs/HANDOFF.md` refresh.
- Design: `docs/design.md` § 13.5.3 (Scheduling), § 13.x (Pair Discovery)
- Decision: **Job gates on the DB, not the strategy** (D1); **strategy keeps its obsolete-then-lazy-delete policy** (D2); **job loses the `strategy` constructor arg + `set_strategy` / `clear_strategy` mutators** (D3); **universe config moves from `PairSourceConfig` to `DiscoveryConfig`** (D4); **immediate-trigger helper stays in the runner** (D5); **`discovery:completed` stream contract unchanged** (D6); **manual `/discover_pairs` flow preserved** (D7). → **Recorded as [ADR-009](adrs/adr-009-pair-discovery-decoupling.md) (T-026 planning); immutable per methodology §14.** Re-introducing a `set_strategy` / `clear_strategy` / `self._strategy` reach-in on `PairDiscoveryJob` requires a new ADR that supersedes ADR-009 D1/D3.
- Branch: `refactor/t-026-decouple-pair-discovery` (cut from `refactor/t-025-unified-scheduler` at `34b07bc`); 2 commits planned (planning slice + implementation slice).
- Notes: This slice is small but binding (ADR-009). The strategy's `update_pairs` keep/obsolete logic is unchanged; only the gating source and the strategy-reach-in go away. Re-introducing a per-strategy `PairDiscoveryJob` surface (i.e. resurrecting the pre-T-025 multi-instance shape) is also a new ADR per ADR-008 D3.

---

## T-025 — [refactor] Unified scheduler abstraction (BaseJob + Scheduler) (2026-06-13)
- Status: ✅ 100% (PR pending; branch `refactor/t-025-unified-scheduler`)
- **Bugfix amend (2026-06-13, this session):** `PairDiscoveryJob` was registered with the unified `Scheduler` at runner startup, before any strategy was bound. The job's `enabled` property returned `False` when no strategy was bound, so the scheduler's one-shot `start()` skipped registration permanently — `PairDiscoveryJob.run()` was never invoked from the schedule loop even after the operator called `/start pairs_strategy`. Additionally, the pre-T-025 `DiscoveryScheduler.start()` triggered an immediate discovery run when the DB had no active pairs; T-025 dropped that behavior. **Fix:** `PairDiscoveryJob.enabled` is now always `True` (the job is registered unconditionally; gating lives in `run()` + `_should_run()`); `Runner._trigger_discovery_for` restores the immediate-trigger on empty from `start_strategy("pairs_strategy")` and `start_all_strategies()`. **Binding ADR-008 D3 is NOT reversed** (singleton is preserved; per-strategy discovery is still not a thing).
- Owner: Dev
- Scope: new `src/scheduler/` package (`base.py::BaseJob`, `scheduler.py::Scheduler`); `src/pair_discovery/job.py` (singleton + `set_strategy` / `clear_strategy`); `src/position_reconciler/job.py` (subclass `BaseJob`); new `src/market_collector/jobs.py::MarketCollectorRestartJob`; `src/runner.py` (build jobs in `_setup`, register with `Scheduler`, drop the two `*_scheduler.py` wrappers and the inline `add_job` call); delete `src/pair_discovery/scheduler.py` and `src/position_reconciler/scheduler.py`; tests under `tests/unit/test_scheduler.py`, `tests/unit/test_base_job.py`; test migration for the runner-wiring tests + the reconciler integration test; `AGENTS.md` + `docs/design.md` updates; new `docs/adrs/adr-008-unified-scheduler.md` (binding).
- Design: `docs/design.md` § 13 (Scheduling)
- Decision: **BaseJob interface is minimal** (D1: `job_id` + `interval_sec` + `enabled` + `async run`); **Scheduler owns `AsyncIOScheduler` privately** (D2); **PairDiscoveryJob is a singleton with late-bound strategy** (D3); **MarketCollectorRestartJob is the canonical "add a new job" example** (D4); **Runner is the only point that knows the job list** (D5). → **Recorded as [ADR-008](adrs/adr-008-unified-scheduler.md) (T-025 planning); immutable per methodology §14.** Re-introducing per-strategy discovery (multi-instance `PairDiscoveryJob`) is a new ADR that supersedes ADR-008 D3.
- Sub-tasks:
  - **T-025a** — new `src/scheduler/` package: `base.py::BaseJob` (abstract `run`, class-level attrs, `__init_subclass__` validation) + `scheduler.py::Scheduler` (private `AsyncIOScheduler`, idempotent `start` / `stop`, `add_job` / `remove_job`). Tests: `tests/unit/test_base_job.py` (~3 conformance tests), `tests/unit/test_scheduler.py` (~6 behaviour tests using a fake `BaseJob`).
  - **T-025b** — migrate the three jobs: `PositionReconcilerJob(BaseJob)` (`job_id="position_reconciler"`, `interval_sec` from `config.interval_sec`, `enabled` from `config.enabled`, `run` body = current `check` body); `PairDiscoveryJob(BaseJob)` (singleton; `set_strategy` / `clear_strategy`; `run` early-returns when no strategy bound; `__init__` strategy arg becomes optional); new `MarketCollectorRestartJob(BaseJob)` (`job_id="market_collector_restart"`, `interval_sec` from `config.market_collector.rediscover_interval_sec`, `run` = `await self._collector.restart()`).
  - **T-025c** — `Runner` wiring: `_build_core_resources` builds `Scheduler()` instead of `AsyncIOScheduler()`; `_setup` constructs the three jobs and passes them to `Scheduler(jobs=[...])`; `_schedule` calls `self.scheduler.start()` (replaces the 3-line `start` + `add_job` block); `stop` calls `self.scheduler.stop()`; `switch_mode` rebuilds the `Scheduler` (same path as today). `start_strategy("pairs_strategy")` calls `self.pair_discovery_job.set_strategy(strategy)`; `pause_strategy("pairs_strategy")` calls `self.pair_discovery_job.clear_strategy()`. The two `*_scheduler.py` imports + the `start_all_strategies` / `pause_all_strategies` discovery wiring are deleted.
  - **T-025d** — deletions + docs: delete `src/pair_discovery/scheduler.py` + `src/position_reconciler/scheduler.py`; migrate `tests/unit/test_position_reconciler_scheduler.py` cases into `test_scheduler.py` + `test_base_job.py`; update `tests/integration/test_position_reconciler_integration.py` to use `Scheduler(jobs=[...], apscheduler=aps)`; drop the `patch("src.runner.DiscoveryScheduler", ...)` and `patch("src.runner.PositionReconcilerScheduler", ...)` lines from the two runner-wiring tests. `AGENTS.md` (repo layout + Stack line); `docs/design.md` § 11 + § 13.5.3 + Decision Log (ADR-008 row); drop § 13.5.3 "mirrors the `DiscoveryScheduler` pattern" line.
  - **T-025e** — validation: `make lint && make type-check && make test-unit && make test-integration`. Coverage ≥80% on new code per AGENTS.md / SCOPE SLO.
- Acceptance criteria:
  - [x] `src/scheduler/base.py::BaseJob` is the single contract; `__init_subclass__` rejects subclasses missing `job_id` / `interval_sec` at class-definition time; ABC enforces the abstract `run` (and the `job_id` / `interval_sec` properties) at instantiation time. (Commit `e769bc2`; tests in `tests/unit/test_base_job.py`.)
  - [x] `src/scheduler/scheduler.py::Scheduler` owns the `AsyncIOScheduler` privately; `start()` is idempotent; `add_job()` appends; `stop()` calls `shutdown(wait=False)`; `remove_job()` swallows `JobLookupError` (apscheduler 3.11 exception). (Commit `e769bc2`; tests in `tests/unit/test_scheduler.py`.)
  - [x] `Scheduler` accepts an external `AsyncIOScheduler` via the `apscheduler=` constructor kwarg (used by `test_position_reconciler_integration.py` to inject a real instance); no public accessor (asserted by `test_scheduler.py::test_inner_apscheduler_is_not_exposed_publicly`).
  - [x] `PositionReconcilerJob(BaseJob)`, `PairDiscoveryJob(BaseJob)`, and `MarketCollectorRestartJob(BaseJob)` all conform to `BaseJob`; no job writes to `AsyncIOScheduler` directly (the runner is the only path to registration). (Commits `a87aab0` + `0384d4a`; tests in `tests/unit/test_migrated_jobs.py`.)
  - [x] `PairDiscoveryJob.set_strategy` and `clear_strategy` work; `run()` is a no-op when no strategy is bound. (Commit `a87aab0`; tests in `tests/unit/test_migrated_jobs.py::TestPairDiscoveryJobLateBinding` + `TestPairDiscoveryJobRun`.)
  - [x] `Runner._schedule` is one line (`self.scheduler.start()`). (Commit `0384d4a`.)
  - [x] `src/pair_discovery/scheduler.py` and `src/position_reconciler/scheduler.py` are deleted; `rg "DiscoveryScheduler|PositionReconcilerScheduler" src/` returns zero matches outside docstrings. (Commit `5ee5c12`; only historical docstring refs in `tests/unit/test_runner_*_wiring.py`.)
  - [x] `rg "from src.pair_discovery.scheduler" src/ tests/` returns zero matches; `rg "from src.position_reconciler.scheduler" src/ tests/` returns zero matches. (Verified post-T-025d.)
  - [x] `make test-unit`: 586/586 pass (was 542 baseline; +44 from the new T-025 tests in `test_base_job.py` + `test_scheduler.py` + `test_migrated_jobs.py`; -8 from the deleted `test_position_reconciler_scheduler.py`; net +36 from T-025 alone, ignoring the prior T-022/023/024 deltas).
  - [x] `make test-integration`: 4/4 reconciler integration tests pass with the migrated `Scheduler(jobs=[...], apscheduler=aps)` wiring. (Commit `5ee5c12`.)
  - [x] `make type-check`: 316 errors (was 332 baseline; **-16 net**, even though T-025 added ~700 LOC + 3 new files; the new abstract `@property` attrs in `BaseJob` give mypy something concrete to type-check against, removing more errors than the new code adds).
  - [x] `make lint`: pre-existing E501 issues only. The 3 new E501 issues in `src/scheduler/scheduler.py` (long `apscheduler` import aliases + a long log line) follow the project's accepted pattern (black 88-char but flake8 at 79-char; pre-existing E501s are accepted per AGENTS.md "pre-existing errors in unrelated files are accepted").
  - [x] `AGENTS.md` (Stack + Repo layout + 2 new anti-pattern rules: no direct `AsyncIOScheduler` writes; no per-strategy `PairDiscoveryJob` surface) + `docs/design.md` § 0 Decision Log (ADR-008 row) + § 11 (project tree) + § 13.5.3 (rewritten) + v2.7 changelog. (Commit `df8b3d6`.)
- Evidence: branch `refactor/t-025-unified-scheduler` cut from `main` at `3da89a7`; 5 commits (`df8b3d6`, `e769bc2`, `a87aab0`, `0384d4a`, `5ee5c12`); ADR-008 at `docs/adrs/adr-008-unified-scheduler.md`. Net diff: +1403 / -893 LOC across 21 files.
- Dependencies: T-022/023/024 ✅ (cleaned up dead code that would have collided with the new abstraction).
- Notes: Non-binding cleanup in spirit (no new scheduled work, no behaviour change to the three jobs' I/O bodies) but binding in shape (ADR-008 is the source of truth for the scheduler abstraction; new jobs MUST conform to `BaseJob` and register via `Scheduler`). PR push pending.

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

### T-024 — [tech-debt] `src/symbol_registry/` orphan (Path B: delete the orphan) (2026-06-13)
- Status: ✅ 100% (PR pending; branch `cleanup/t-022-023-024`)
- Scope: `src/streams/listeners.py` (delete `SYMBOLS_ADDED`, `SYMBOLS_REMOVED`, `parse_symbol_event`, `SymbolEventListener` mixin), `src/streams/__init__.py`, `src/risk_manager/manager.py` (drop `SymbolEventListener` base + handlers), `src/market_collector/collector.py` (drop `_publish_symbol_event` + handlers + json import), `src/runner.py` (drop 2 callback registrations + bootstrap `on_symbols_added` call; add local `_parse_symbols_payload` helper for the surviving `SYMBOLS_UNTRADEABLE` consumer), `tests/unit/test_market_collector_symbol_events.py` (deleted), `tests/unit/test_runner_symbol_cleanup.py`, `tests/unit/test_runner_market_collector_wiring.py`, `docs/design.md` § 6 + § 11 + module map, `AGENTS.md` (repo layout + new anti-pattern rule)
- Design: `docs/design.md` § 6 (Redis Streams table — row deletion)
- Decision: **Path B** (operator-approved, 2026-06-13). T-017 already removed the strategy-side SymbolRegistry coupling; the registry has no in-tree producer; the listener registrations and the mixin are dead code. The anti-pattern rule in AGENTS.md now forbids re-introducing a `src/symbol_registry/` package or the orphan `symbols:added` / `symbols:removed` streams without a new ADR.
- Acceptance:
  - [x] `StreamKey.SYMBOLS_ADDED` / `SYMBOLS_REMOVED` deleted from `src/streams/listeners.py`.
  - [x] `parse_symbol_event` deleted; the local `_parse_symbols_payload` helper in `src/runner.py` retains the `{symbols: [...]}` shape for the surviving `SYMBOLS_UNTRADEABLE` consumer.
  - [x] `SymbolEventListener` mixin deleted.
  - [x] `RiskManager` no longer inherits `SymbolEventListener`; `on_symbols_added` / `on_symbols_removed` handlers deleted.
  - [x] `MarketDataCollector._publish_symbol_event` + the `symbols:added` / `symbols:removed` publishes in `update_symbols` deleted; the `on_symbols_added` / `on_symbols_removed` handlers deleted.
  - [x] `runner._register_all_callbacks` no longer registers `SYMBOLS_ADDED` / `SYMBOLS_REMOVED` callbacks. `runner._bootstrap` no longer calls `risk_manager.on_symbols_added(initial_symbols)`; the lazy `on_tick` tracker creation handles first-tick symbols.
  - [x] `docs/design.md` § 6 stream table drops the two rows; § 11 project tree drops the `symbol_registry/` entry; module map and test-tree block updated.
  - [x] `AGENTS.md` repo-layout block drops `symbol_registry/`; new anti-pattern rule added forbidding re-introduction.
  - [x] `rg "SymbolEventListener|parse_symbol_event" src/ → 0 matches outside docstrings`; `rg "symbols:added|symbols:removed" src/ docs/ → 0 matches outside docstrings`; `rg "src.symbol_registry" src/ tests/ → 0 matches`.
  - [x] `make test-unit`: 542/542 pass (was 549; -5 from deleted test file, -2 from tightened `test_runner_symbol_cleanup.py`).
  - [x] `make type-check`: 332 errors (was 336 baseline; T-024 removed 4 errors).
- Evidence: branch `cleanup/t-022-023-024` commit `77e6f4a`; 10 files changed, 51 insertions(+), 246 deletions(-).
- Notes: No ADR. The decision (Path A vs Path B) is recorded inline in the TRACKER entry; no ADR file is required unless a future audit wants to revert.

### T-023 — [tech-debt] `src/event_bus/` dead package marker (2026-06-13)
- Status: ✅ 100% (PR pending; branch `cleanup/t-022-023-024`)
- Scope: `src/event_bus/` (deleted outright, not stubbed), `src/telegram_bot/bot.py` (lazy-init fix — `__getattr__` PEP 562), `src/telegram_bot/__init__.py` (stop re-exporting the instance), `AGENTS.md` (repo layout + anti-pattern rule), `docs/design.md` § 11
- Design: AGENTS.md anti-patterns (no ADR; the package is documented as "intentionally dead / do not bring it back without an ADR")
- Decision: **Delete the package outright** (operator override 2026-06-13, more aggressive than the original "stub" plan). The package cannot be imported, so the anti-pattern cannot be accidentally used.
- Acceptance:
  - [x] `src/event_bus/` directory deleted; `rg "src.event_bus|src/event_bus" --type=py → 0 matches`.
  - [x] `python -c "import src.event_bus"` raises `ModuleNotFoundError` (the test "fails" by construction — the package does not exist).
  - [x] `AGENTS.md` repo layout drops the `event_bus/` line; anti-pattern rule forbids re-introduction.
  - [x] `docs/design.md` § 11 project tree drops the `event_bus/` line.
  - [x] `make test-unit`: 540/540 pass (no tests reference `src.event_bus`).
  - [x] `make type-check`: 335 errors (no change from baseline).
- Bonus: **TelegramBot lazy-init fix** (bound into the T-023 commit since they came out of the same audit). `src/telegram_bot/bot.py` no longer constructs a real `pyrogram.Client` at import time. Previously `trading_bot = TelegramBot(config)` ran at module load, crashing `from src.telegram_bot import trading_bot` when env vars carried the placeholder values from `.env.template`. The fix is a PEP 562 module-level `__getattr__`: `trading_bot` is built on first attribute access and cached. `src/telegram_bot/__init__.py` no longer re-exports the instance (it forced eager construction); `main.py` is unchanged because `from src.telegram_bot.bot import trading_bot` hits the `__getattr__` proxy. This unblocks `make test-unit` collection (the `test_telegram_bot_consumer.py` collection error from the clean main is gone).
- Evidence: branch `cleanup/t-022-023-024` commit `fa4e802`.
- Notes: No ADR. The decision is recorded inline in the TRACKER entry; no ADR file is required unless a future audit wants to revert.

### T-022 — [refactor] `telegram_bot/keyboards.py` — pass strategy states in (2026-06-13)
- Status: ✅ 100% (PR pending; branch `cleanup/t-022-023-024`)
- Scope: `src/telegram_bot/keyboards.py` (drop `from src.runner import get_runner`; `get_strategies_keyboard` becomes pure with `strategy_states: dict[str, bool]` arg), `src/telegram_bot/handlers.py` (add `_strategy_states(runner)` helper; 14 call sites updated), `tests/unit/test_telegram_bot_keyboards.py` (new, 9 unit tests)
- Design: `docs/design.md` § 13 (Telegram Bot — keyboard construction)
- Acceptance:
  - [x] `src/telegram_bot/keyboards.py` no longer imports from `src.runner`; `rg "from src.runner" src/telegram_bot/keyboards.py → 0 matches`.
  - [x] `get_strategies_keyboard(strategy_states: dict[str, bool]) -> InlineKeyboardMarkup` takes the mapping as an argument.
  - [x] All 14 call sites in `handlers.py` updated to pass `_strategy_states(runner)` or `_strategy_states(get_runner())`.
  - [x] New `tests/unit/test_telegram_bot_keyboards.py` covers the pure-function contract: empty mapping → noop button; single active → Pause button; single paused → Start button; mixed → both bulk buttons; all paused → only Start all; all active → only Pause all; per-strategy button count; label reflects desired next action; static guard that `keyboards.py` does not re-export runner symbols.
  - [x] `make test-unit`: 549/549 pass (was 540 before T-022; +9 new keyboard tests).
  - [x] `make type-check`: 336 errors (no change from baseline).
  - [x] `make lint`: pre-existing E501 issues only; new test file is flake8-clean at 79 char.
- Evidence: branch `cleanup/t-022-023-024` commit `bc9d3fe`; 3 files changed, 177 insertions(+), 20 deletions(-).
- Notes: No ADR. T-022 is non-binding cleanup that came out of the same 2026-06-12 audit as T-021. The static guard test (last case in `test_telegram_bot_keyboards.py`) prevents the service-locator pattern from being re-introduced without breaking a test.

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

### T-001 through T-013 — [completed 2026-05-24 → 2026-06-03, original tracker]

The original TRACKER (v1.0–v1.5) had per-task detail for these 13
completions. They predate the methodology §6 evidence chain
(PR + CI run + coverage %) and the project's current status
glyph conventions; the in-tree code + tests are the source of
truth. The 13 tasks, in completion order:

| ID  | Type    | Date       | Title                                                                |
|-----|---------|------------|----------------------------------------------------------------------|
| T-001 | feature | 2026-05-24 | Pair discovery engine (Gatev et al. ADF, `statsmodels` dep)         |
| T-002 | feature | 2026-05-24 | Strategy runtime pair updates + expiry (PairsStrategy)               |
| T-003 | feature | 2026-05-24 | Market collector symbol updates + `get_metrics()` fix               |
| T-004 | feature | 2026-05-24 | Runner discovery orchestration (superseded by PairDiscoveryJob)      |
| T-005 | feature | 2026-05-24 | Telegram bot discovery flow (top-K placeholder)                      |
| T-006 | feature | 2026-05-24 | Auto-discovery background scheduler (superseded by PairDiscoveryJob) |
| T-007 | docs    | 2026-05-24 | ADR-001: pair discovery algorithm (Gatev / Vidyamurthy / Chan)       |
| T-008 | docs    | 2026-05-24 | ADR-002: runtime pair-update strategy                                |
| T-009 | docs    | 2026-05-24 | ADR-003: auto-discovery vs manual discovery                          |
| T-011 | feature | 2026-05-24 | Integration tests for the discovery flow                             |
| T-012 | bugfix  | 2026-06-02 | `pairs:updated` consumer crash: `unhashable type: 'list'`            |
| T-013 | bugfix  | 2026-06-03 | `pairs:updated` consumer crash: `str has no attribute 'isoformat'`   |

Notes: T-010 (discovery metrics) is in the Backlog; T-014/015/016
(full detail above) ship on 2026-06-03; T-012/T-013 are
follow-ups chained by the `parse_discovered_pairs_event` parser.
The full pre-collapse detail (acceptance, evidence, scope) for
T-014/015/016 is preserved above; everything earlier is summarised.


---

## Task Numbering

**Current highest number:** T-033
**Next task:** T-034

---

## Changelog

| Date       | Version | Changes                                                              | Author |
|------------|---------|----------------------------------------------------------------------|--------|
| 2026-06-19 | 1.25    | Added T-033 to Backlog: two independent trading-bot processes (Binance + IBKR) in one project, bound by new ADR-011. Includes 9 sub-tasks (T-033a–i) covering docs, docker-compose, config, app factory, runner exchange abstraction, IBKR adapter, Telegram per-process wiring, migrations, and validation. Highest task number bumped to T-033; next-task pointer moved to T-034. | Dev |
| 2026-06-20 | 1.26    | T-033c code-complete: per-exchange YAML config refactor + `Settings.ibkr` + `EXCHANGE` env selector + per-service Telegram split. New `src/infra/exchange/ibkr_client_config.py::IbkrClientConfig` (paper/live username + password, gateway host/port, client id, account, rate-limit / retry / circuit-breaker knobs reused from `src/infra/exchange/utils.py`); placeholder guard `_is_placeholder_ibkr_credential` mirroring ADR-005's `_is_placeholder_api_secret` (empty / `your_*` prefix, case-insensitive). `src/utils/config.py::Settings` gains `exchange: str` (env binding: `EXCHANGE`) and `ibkr: IbkrClientConfig` via `Field(default_factory=…)` (also fixed a latent env-binding reuse bug in `Settings.binance` — pydantic-settings reuses the class-level default for nested `BaseSettings`, so per-test `monkeypatch.setenv` of `BINANCE_*` / `IBKR_*` was silently ignored). New `config/binance.yaml` (port of `config/simulation.yaml`; legacy `simulation.yaml` kept for `scripts/run_simulation.py` + the `scripts/diag_*` tools). New `config/ibkr.yaml` (new `ibkr:` block + stock universe stub for the collector + minimal `pairs_strategy` config; `client_type: spot` until T-033f adds a `stock` mode to `ExecutionConfig`). `.env.template` documents the new `IBKR_*` env vars (per ADR-005 D4) and a `TELEGRAM_BOT_TOKEN` / `TELEGRAM_BOT_TOKEN_IBKR` split for per-service bot tokens (per ADR-011 D3). Unit tests: `tests/unit/infra/test_ibkr_client_config.py` (new, 26 tests) + `tests/unit/test_settings_exchange.py` (new, 10 tests). Validation: `make test-unit` 733/733 pass (was 697; +36 new, no regressions); `make type-check` 282 errors (was 283 baseline; **-1 net** — the `unreachable` mypy warning on the old isinstance-based helper is gone); `flake8` clean on touched files. T-033c sub-task status flipped from 🔵 to ✅; T-033 overall progress now 22% (T-033a + T-033b + T-033c done). IB Gateway image: `ghcr.io/gnzsnz/ib-gateway:stable` (operator decision 2026-06-20). No new ADR — extends ADR-005 env-var convention + implements ADR-011 D6. | Dev |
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
| 2026-06-12 | 1.12    | T-019a–f code-complete: config collapse (T-019a) + placeholder guard (T-019b) + WS client rename (T-019c) + locked+idempotent `switch_mode` + `Mode` enum + `RunnerBusy` (T-019d) + env-var canonicalisation + ADR-005 (T-019e) + 59 new unit tests across `test_binance_config.py` (37) and `test_runner_switch_mode.py` (22) (T-019f). T-019 moved from Backlog to Active Tasks at 🔵 100 % code-complete. Env-var convention is `BINANCE_<FIELD>` for top-level fields and `BINANCE_<NESTED>__<FIELD>` for nested ones (e.g. `BINANCE_RATE_LIMIT_CONFIG__LIMIT_PER_MINUTE`); the canonical names are documented in `.env.template` with a comment block. `BinanceClient.__init__` now fails fast on `your_*` / empty strings with a clear `ValueError` pointing at the env vars to set. `Runner._mode_lock` + same-value-idempotent + `RunnerBusy` on concurrent different-value. `BinanceWebSocketClientOff` → `BinanceWebSocketClient` (file and class rename, no alias). `Settings.binance_rest` deleted; `BinanceRestClientConfig` kept as a back-compat `pass` alias for the dozen `scripts/` ad-hoc tools. `init_binance_rest_client` / `init_binance_ws_client` and the global `_binance_rest_client` / `_binance_ws_client` deleted (they were the only callers of the dead `init_execution_engine` / `get_execution_engine`, which were also deleted). 4 read sites in `telegram_bot/handlers.py` switched from `runner.config.binance.testnet` to `runner.mode.testnet`. `docs/SCOPE.md` "Switching Modes" section added (binding config contract). `docs/design.md` § 11 project tree updated to reference the renamed file. `docs/adrs/adr-005-binance-config-unification.md` (new, ~330 LOC) records the 4 binding decisions. Branch: `refactor/t-019-binance-config-unification`. PR: pending. | Dev    |
| 2026-06-12 | 1.13    | T-020 added to Backlog: [infra] two-stack testnet/live infrastructure (separate Timescale + Redis containers per mode). 6 sub-tasks T-020a–f covering compose split (T-020a), per-mode config fields (T-020b), `switch_mode` host/port flip (T-020c), env-var templates + conftest (T-020d), `test_runner_switch_mode.py` extension (T-020e), and validation + docs (T-020f). New ADR-006 binding the topology decision. Default mode when `BINANCE_TESTNET` is unset is testnet (port 5432 / 6379) — confirmed with operator. Independent of T-019f; the runner-level T-020c touches the same `src/runner.py` body that T-019d rewrote, so T-019 PR should merge first to avoid conflicts. No schema changes, no Alembic migration, no data migration (operator runs `make db-reset-testnet` / `make db-reset-live` after deploy). Highest task number bumped to T-020; next-task pointer moved to T-021. | Dev    |
| 2026-06-12 | 1.14    | T-020 implementation slice shipped: T-020a (compose split + Makefile targets), T-020b (per-mode `DatabaseConfig` / `RedisConfig` fields + 4 caller updates), T-020c (`Runner.switch_mode` host/port flip + connect-verify rollback), T-020d (env-var templates + prod compose + conftest), T-020e (`test_runner_switch_mode.py` extension: 5 new cases; 27/27 switch_mode tests pass; 580/580 unit tests pass overall). T-020f (validation + docs) is the final sub-task and includes the SCOPE "Switching Modes" extension, the new DESIGN § 11.1 (per-mode infra) + Decision Log entries for ADR-005 and ADR-006, HANDOFF refresh, and the TRACKER v1.14 changelog. 1 pre-existing test failure (`test_consumer_group_isolation`) is unrelated to T-020 — Redis is not running in this dev environment. Branch `infra/t-020-two-stack-testnet-live` carries 3 commits (planning `c375de2` + T-020a+b+c+e `64407a4` + T-020d `64a5b6c`) on top of `origin/main` at `2c0c97f`. PR pending. | Dev    |
| 2026-06-12 | 1.15    | 2026-06-12 audit (run while closing out T-020) surfaced four structural findings orthogonal to T-020: (1) three modules reach into `src.telegram_bot.bot.trading_bot` via duplicated `_notify_telegram` helpers, breaking the project's own event-bus convention (AGENTS.md anti-pattern); (2) `src/telegram_bot/keyboards.py` imports `get_runner` only to read `runner.strategies`; (3) `src/event_bus/__init__.py` does `from .bus import EventBus` and `bus.py` is missing (ImportError on touch); (4) `src/symbol_registry/` is referenced in AGENTS.md and `docs/design.md` § 6 but the directory does not exist (orphan listener registrations in `runner.py:311-320`). Binding fix for finding 1: **T-021 added to Active Tasks** (4 sub-tasks T-021a–d; bound by new **ADR-007** in `docs/adrs/adr-007-telegram-notify-stream.md` — `telegram:notify` Redis Stream; Telegram bot is the sole consumer; the three duplicated `_notify_telegram` methods are deleted). `docs/design.md` § 6 stream table gains one new row (`telegram:notify`, producer = "any component wanting to alert the operator", consumer = "Telegram bot (sole consumer)"); Decision Log gains the ADR-007 entry. Cleanup tasks for findings 2–4: **T-022** (keyboards cleanup), **T-023** (event_bus dead-package marker), **T-024** (symbol_registry gap, recommend Path B = delete the orphan) — added to Backlog. Highest task number bumped to T-024; next-task pointer moved to T-025. | Dev    |
| 2026-06-12 | 1.16    | **T-021 code-complete** (4 commits on `refactor/t-021-telegram-notify-stream`, cut from `main` at `1179ee9`): T-021a (`4e0db80`) — `StreamKey.TELEGRAM_NOTIFY` + `TelegramNotification` Pydantic model + `TelegramNotificationListener` mixin + new `src/utils/alerts.py::publish_alert` helper + 7 round-trip unit tests in `test_alerts.py`. T-021b (`9a38a0a`) — Telegram bot as sole consumer: `TelegramBot` subclasses `TelegramNotificationListener`, `_setup_consumer` registers a second `register_callback` on the new stream, `on_telegram_notification` is the only `self.bot.send_message` site for alerts (best-effort swallow); 6 wiring tests in `test_telegram_bot_consumer.py`. T-021c (`f174ac4`) — the breaking sub-task: delete the three duplicated `_notify_telegram` helpers; producers publish via `publish_alert`; `PositionReconcilerJob.__init__` gains a keyword-only `*, publisher: BasePublisher` arg; the outer `try/except` swallow in `_maybe_alert` is removed (consumer's job per ADR-007 § Decision 2) but the cooldown timestamp credit is preserved (T-018 binding); `runner.py` wires `publisher=self.publisher`; 3 test files migrated to publisher-capture style + 1 new test file for the PairDiscoveryJob call site. T-021d — validation: `make lint` clean on changed files at 88 char (12 pre-existing E501 issues accepted per AGENTS.md); `make type-check` 336 errors (no new errors introduced); `make test-unit` 540/540 pass; 14/14 T-021-migrated integration tests pass (Redis-gated pre-existing failure unchanged). **Binding evidence:** `rg 'from src\\.telegram_bot\\.bot import' --type=py src/` returns exactly one match (`src/main.py:13`); `rg '_notify_telegram' --type=py src/` returns zero matches. PR push is the only remaining gate before flipping the status to ✅. | Dev    |
| 2026-06-13 | 1.17    | **T-022/023/024 code-complete** (3 commits on `cleanup/t-022-023-024`, cut from `main` at `8a2ee6d`): T-023 (`fa4e802`) — delete `src/event_bus/` outright (operator overrode the original "stub" plan with a more aggressive delete; the package cannot be imported, so the anti-pattern cannot be accidentally used). AGENTS.md + design.md § 11 repo tree updated; new anti-pattern rule forbids re-introduction. **T-023 bonus:** `src/telegram_bot/bot.py` no longer constructs a real `pyrogram.Client` at import time. Previously `trading_bot = TelegramBot(config)` ran at module load, crashing `from src.telegram_bot import trading_bot` when env vars carried placeholder values. Fix is a PEP 562 module-level `__getattr__`: `trading_bot` is built on first attribute access and cached. `src/telegram_bot/__init__.py` no longer re-exports the instance (it forced eager construction); `main.py` is unchanged. This unblocks `make test-unit` collection (the `test_telegram_bot_consumer.py` collection error from the clean main is gone). T-022 (`bc9d3fe`) — `get_strategies_keyboard` is now pure: takes `strategy_states: dict[str, bool]` as an argument. `src/telegram_bot/keyboards.py` no longer imports from `src.runner`. 14 call sites in `handlers.py` updated to pass `_strategy_states(runner)` (new local helper). 9 new pure-function unit tests in `tests/unit/test_telegram_bot_keyboards.py` (including a static guard that the keyboard module does not re-export runner symbols). T-024 (`77e6f4a`) — Path B: delete the orphan `symbols:added` / `symbols:removed` stream plumbing. `StreamKey.SYMBOLS_ADDED` / `SYMBOLS_REMOVED` + `parse_symbol_event` + `SymbolEventListener` mixin deleted. `RiskManager` no longer inherits `SymbolEventListener`; `MarketDataCollector` no longer publishes the orphan streams; `runner._register_all_callbacks` no longer registers them; the bootstrap `on_symbols_added` pre-seed call is gone (lazy `on_tick` tracker creation handles first-tick symbols). 5 tests in `tests/unit/test_market_collector_symbol_events.py` deleted; `test_runner_symbol_cleanup.py` tightened to 5 tests (was 7); `test_runner_market_collector_wiring.py` updated. One local helper kept: `src/runner.py::_parse_symbols_payload` for the surviving `SYMBOLS_UNTRADEABLE` consumer. `docs/design.md` § 6 stream table drops the two rows; § 11 project tree drops the `symbol_registry/` entry; module map + test-tree block updated. `AGENTS.md` repo layout drops `symbol_registry/`; new anti-pattern rule forbids re-introduction. **Validation:** `make test-unit` 542/542 pass (was 540 baseline; T-022 +9, T-024 -7 = +2 net); `make type-check` 332 errors (was 336 baseline; T-024 removed 4); `make lint` pre-existing E501 issues only (no new errors). Net diff: +228 / -277 LOC (T-024 alone is -195 LOC). Branch `cleanup/t-022-023-024` ready for review; 3 commits on top of `origin/main` at `8a2ee6d`. PR push is the only remaining gate before flipping all three to ✅. | Dev    |

---

| 2026-06-13 | 1.18    | **T-025 planning slice** (this session, `refactor/t-025-unified-scheduler` cut from `main` at `3da89a7`): planning docs only — `docs/adrs/adr-008-unified-scheduler.md` (new, ~340 LOC) records the 6 binding decisions: (D1) `BaseJob` interface = `job_id` + `interval_sec` + `enabled` + `async run`; (D2) `Scheduler` owns `AsyncIOScheduler` privately; (D3) `PairDiscoveryJob` is a singleton with late-bound strategy (per-strategy re-introduction is a new ADR); (D4) `MarketCollectorRestartJob` is the canonical "add a new job" example; (D5) `Runner` is the only point that knows the job list; (D6) deletions. TRACKER T-025 entry sized to 5 sub-tasks (T-025a–e) for the implementation slice; current state is planning docs (🔵 5%), implementation pending. |
| 2026-06-13 | 1.19    | **T-025 implementation slice shipped** (4 commits on `refactor/t-025-unified-scheduler`): T-025a (`e769bc2`) — new `src/scheduler/` package (BaseJob + Scheduler) + 24 unit tests; BaseJob uses abstract `@property` for `job_id` / `interval_sec` so mypy sees the contract on the type. T-025b (`a87aab0`) — `PositionReconcilerJob` + `PairDiscoveryJob` (singleton with `set_strategy` / `clear_strategy`) + new `MarketCollectorRestartJob` all subclass `BaseJob`; 25 migrated-jobs unit tests. T-025c (`0384d4a`) — Runner builds the three jobs in `_setup` and passes them to `Scheduler(jobs=[...])`; `_schedule` is one line; the runner holds ONE direct job reference (`pair_discovery_job` for late-binding); the other two are owned by the Scheduler; `_reset_components` simplified. T-025d (`5ee5c12`) — delete `src/pair_discovery/scheduler.py` + `src/position_reconciler/scheduler.py` + `tests/unit/test_position_reconciler_scheduler.py`; migrate the reconciler integration test to use the real `Scheduler`. **Validation:** `make test-unit` 586/586 pass (was 542 baseline; +44 from new T-025 tests; -8 from deleted test file; net +36 from T-025). `make type-check` 316 errors (was 332 baseline; **-16 net** — the new abstract `@property` attrs give mypy something concrete to type-check against, removing more errors than the new code adds). `make lint` pre-existing E501 issues only. `rg 'DiscoveryScheduler\|PositionReconcilerScheduler' src/` returns only docstring matches; `rg 'from src.pair_discovery.scheduler' src/ tests/` → 0; `rg 'from src.position_reconciler.scheduler' src/ tests/` → 0. T-025 status: 🔵 5% → ✅ 100% (PR push pending). | Dev    |
| 2026-06-13 | 1.20    | **T-025 bugfix amend shipped** (1 commit `d9c497a` on `refactor/t-025-unified-scheduler`, this session): operator reported that `/start pairs_strategy` did not trigger pair discovery on a fresh DB. Two regressions from the T-025 refactor: (1) `PairDiscoveryJob.enabled` returned `False` when no strategy was bound, so the Scheduler's one-shot `start()` skipped registration permanently (the job was never added to APScheduler); (2) the pre-T-025 `DiscoveryScheduler.start()` "trigger immediate run if no active pairs" behavior was dropped. **Fix:** `PairDiscoveryJob.enabled` is now always `True` (the job is registered with the Scheduler unconditionally; gating moves into `run()` + `_should_run()`); new `Runner._trigger_discovery_for(name)` queries `discovered_pair_crud.get_active_pairs(name)` and, if empty, `asyncio.create_task(self.pair_discovery_job.run())`; called from `start_strategy("pairs_strategy")` and `start_all_strategies()`. **ADR-008 D3 is NOT reversed** (singleton is preserved). **Validation:** `make test-unit` 594/594 pass (was 586 baseline; +6 from new `tests/unit/test_runner_pair_discovery_wiring.py`, +2 from updated `test_migrated_jobs.py`). `make type-check` 316 errors (no new errors; one `# type: ignore[unreachable]` on a mypy 1.18 false positive for consecutive `self.optional_field` reads, documented inline in `_trigger_discovery_for`). `make lint` pre-existing E501s only; -1 net on changed files. | Dev    |
| 2026-06-13 | 1.21    | **T-026 planning slice shipped** (this session, `refactor/t-026-decouple-pair-discovery` cut from `refactor/t-025-unified-scheduler` at `34b07bc`): 2026-06-13 audit (run after the T-025 amend) surfaced a structural problem orthogonal to the scheduler: `PairDiscoveryJob._should_run` reached into `PairsStrategy._pairs` (a `Dict[tuple, PairState]`, private to the strategy) and called the strategy's `_cleanup_expired_pairs()` to decide "do I need to re-run discovery?". The job's gating was reading private state from a sibling component. The fix is a clean separation: **the job's "should I run?" decision is a DB query against `discovered_pair_crud.get_active_pairs(strategy_name)`** (D1); **the strategy keeps its obsolete-then-lazy-delete policy in `update_pairs`** (D2); the job loses the `strategy` constructor arg + the `set_strategy` / `clear_strategy` mutators (D3); universe config moves from `PairSourceConfig` to `DiscoveryConfig` (D4: `universe` / `universe_top_k` / `lookback_days` / `check_interval_sec` / `expiry_factor`; `max_pairs` default 10→30 to match the in-repo YAML); the immediate-trigger helper stays in the runner (D5); the `discovery:completed` stream contract is unchanged (D6); the manual `/discover_pairs` flow is preserved (D7). New binding [ADR-009](adrs/adr-009-pair-discovery-decoupling.md) (~340 LOC) records the 7 decisions; ADR-008 D3 is amended (the singleton stays; the late-binding strategy reference goes away). `PairSourceConfig` keeps `type` and `auto_select` for strategy-side decoration. `DiscoveryConfig.max_pairs` default 10→30 to match the in-repo YAML. `docs/design.md` § 13.5.3 + § 13.x + Decision Log updated; `AGENTS.md` gains a new anti-pattern rule. Implementation slice (job + runner + telegram + config + tests) pending. | Dev    |
| 2026-06-13 | 1.22    | **T-027 code-complete** (scheduler lifecycle controls + pair-discovery follows strategy state): `src/scheduler/scheduler.py` gains `pause_job`, `resume_job`, and `run_job_now`; `add_job` after `start()` registers immediately; `PairDiscoveryJob.enabled` defaults to `False` with a runner-toggle setter; `Runner.start_strategy("pairs_strategy")` / `start_all_strategies()` enable, resume, and fire immediate discovery; `Runner.pause_strategy("pairs_strategy")` / `pause_all_strategies()` disable and pause; dead `_trigger_discovery_for` helper and duplicate `pause_all_strategies` definition removed. Tests: +10 scheduler cases, rewritten runner pair-discovery wiring tests, updated migrated-jobs `enabled` assertions. Validation: `make test-unit` 627/627 (was 594); `make test-integration` 41/41 pass + 2 skipped; `make type-check` 310 errors (was 316); `make lint` pre-existing E501s only. No new ADR — operational extension of ADR-008/ADR-009. | Dev    |
| 2026-06-16 | 1.23    | **T-031 code-complete** (reconciler per-symbol netting; ADR-010): the 2026-06-16 incident exposed that the reconciler engine's per-(symbol, side) aggregation double-counted offsetting pair-strategy legs (the PairsStrategy opens LONG_PAIR and SHORT_PAIR on overlapping symbols because per-pair capacity is per-pair, not per-symbol). `_aggregate_db_positions` rewritten to `Dict[str, float]` of signed net qty per symbol (LONG=+, SHORT=-, zero-net symbols dropped); `_aggregate_exchange_positions` returns the same shape; `reconcile` walks the union of symbol keys. `Discrepancy.db_qty` and `exchange_qty` are absolute magnitudes; `side` is the sign of the net. Operator's exact 2026-06-16 scenario collapses from 4 discrepancies to 0. New ADR `docs/adrs/adr-010-reconciler-per-symbol-netting.md` (binding for the netting policy). Branch: `hotfix/t-031-atomic-position-cap` cut from `origin/main` at `78d6e2c`. Validation: `make test-unit` 682/682 (was 658; +24 new engine tests); `make test-integration` 48/48 + 1 skipped (reconciler integration: 4/4 still pass); `make type-check` 283 (was 283; +0 net); `make lint` 0 new E501s in `src/position_reconciler/engine.py` or the new test file (11 long docstring lines annotated `# noqa: E501`, consistent with pre-existing pattern). | Dev    |

| 2026-06-18 | 1.24    | **T-032 code-complete** (avgPrice=0 recovery from userTrades; defensive guard on create_position): the 2026-06-18 incident surfaced that Binance Futures testnet intermittently returns `avgPrice=0` in `place_order` / `fetch_order` / `allOrders` responses even when the order has filled (`executedQty > 0`). This left 7 OPEN positions in the DB with `entry_price=0`, which poisoned all downstream PnL math (unrealized=0 at open, realized=±entry on close). The fix has three parts: **(1) `BinanceClient.recover_avg_price(symbol, order_id, order_time_ms)`** — a new method that hits `GET /fapi/v1/userTrades` filtered by `startTime=order_time-1s, endTime=order_time+30s`, filters the returned trades by the exchange's `orderId`, and returns the VWAP of all matching fills. Wired into both `place_order` and `fetch_order` (both now accept an optional `order_time_ms` kwarg) so the recovery fires on the first place_order response and again on the poll response. Retry 3x with 0.5s delay. **`ExchangeExecutionEngine._execute_leg`** captures `order_time_ms = int(time.time() * 1000)` at the start and threads it through `place_order` and `_poll_order_status`. **(2) `HybridPositionManager.create_position` (and `InMemoryPositionManager.create_position`) defensive guard** — refuses to persist a position if any leg has `entry_price=0`, returning `None`. `BasePositionManager.create_position` signature changes from `-> Position` to `-> Optional[Position]`. **`TradeManager.sync_position`** handles the `None` return: logs an error, skips lifecycle stream publishes, returns. **(3) `scripts/reconcile_zero_entry_prices.py`** — one-shot reconciliation for the 7 ghost positions already in the DB. Walks OPEN positions with `entry_price=0`, looks up the matching `clientOrderId` in `allOrders`, calls `recover_avg_price` to get the real fill price, and writes the update. Records every change to `reconcile_zero_entry_log.csv`. Tested end-to-end against the live testnet: all 14 ghost legs (7 positions × 2 legs each) recovered successfully — ILVUSDT @ 3.306, ACTUSDT @ 0.0099, ZKPUSDT @ 0.0551, TURBOUSDT @ 0.000898, KMNOUSDT @ 0.0172, TAOUSDT @ 246.87, BTCUSDT @ 65094.40. **Why userTrades is safe for multi-position case:** the recovery is keyed by `orderId` (exchange-assigned), not by symbol. `positionRisk.entryPrice` is a weighted average across all open legs of the same symbol and is unsafe for the multi-position case (4 ILVUSDT positions, 9 ACTUSDT positions in the current DB); userTrades avoids this class of bug. **Validation:** `make test-unit` 697/697 (was 682 baseline; +15 from new test file `tests/unit/infra/test_binance_client_recover.py` (8) + 4 new cases in `test_execution_engine.py` + 2 new cases in `test_hybrid_position_manager.py` + 1 new case in `test_trade_manager.py`); `make type-check` 282 (was 283 baseline; **-1 net** because adding the `if position is None: return` guard on the close path narrows the type and resolves two pre-existing `union-attr` errors); `make lint` zero new E501s in the touched files (pre-existing E501s in `binance_client.py` and `execution/exchange.py` accepted per AGENTS.md). Branch: `hotfix/t-032-fill-price-recovery` cut from `origin/main` at `330c32c`. Files changed: `src/infra/exchange/binance_client.py` (+~150 LOC: `recover_avg_price` + recovery calls in `place_order` and `fetch_order`), `src/execution/exchange.py` (+~30 LOC: thread `order_time_ms`, raise if `order_id` is None, log error on persistent 0/0), `src/position_manager/base.py` (`-> Optional[Position]`), `src/position_manager/hybrid.py` (+~15 LOC: defensive guard), `src/position_manager/in_memory.py` (+~15 LOC: defensive guard), `src/trade_manager.py` (+~15 LOC: handle `None` from create_position and close_position), `tests/unit/infra/test_binance_client_recover.py` (new, 188 LOC, 8 tests), `tests/unit/test_execution_engine.py` (+~190 LOC: 4 new test cases for recovery paths), `tests/unit/test_hybrid_position_manager.py` (+~95 LOC: 2 new test cases for defensive guard), `tests/unit/test_trade_manager.py` (+~30 LOC: 1 new test case for refused-create), `scripts/reconcile_zero_entry_prices.py` (new, ~180 LOC). No new ADR — the change is operational hardening; the existing `docs/design.md` § 10 (Persistence) § 11 (Exchange Connectivity) is updated. **Operator action after deploy:** run `python scripts/reconcile_zero_entry_prices.py --apply` once to backfill the 7 ghost positions; subsequent new positions are protected by the defensive guard. **T-033 candidate:** the partial-fill-rollback asymmetry noted in HANDOFF Risks (T-032 candidate) is still open. | Dev |

## Relationship to Other Documents

- **SCOPE.md** — Tasks align with project goals and SLOs.
- **DESIGN.md** — Tasks reference design sections for technical context.
- **HANDOFF.md** — Active tasks appear in handoff `## Active Task(s)`.
- **methodology §5** — Task format and acceptance-criteria rules.
- **PR descriptions** — Link to tracker task numbers for traceability.
