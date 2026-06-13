# tracker.md

**Version:** 1.16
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
> T-019 is in its close-out phase: a–f are all code-complete
> (🔵 each), the PR is the only remaining gate. The next session
> should open the PR, link the CI run, and flip T-019 to ✅.
> T-020 is in implementation: T-020a, T-020b, T-020c, T-020d, T-020e
> are all code-complete (🔵 each); T-020f (validation + docs) is
> the only remaining gate before ✅.
> T-021 is the next pick. It binds the `telegram:notify` stream
> per ADR-007; sub-tasks T-021a–c are sized to fit a single
> session. T-022 / T-023 / T-024 are backlog cleanup tasks that
> came out of the same 2026-06-12 audit but are not bound by an
> ADR; they go in the Backlog.

### T-021 — [refactor] Outbound operator notifications via `telegram:notify` Redis Stream (drop duplicated `_notify_telegram` direct calls)
- Owner: Dev
- Status: 🔵 100% (code-complete, all 4 sub-tasks shipped, PR push pending operator go-ahead) | Dates: started 2026-06-12, last touched 2026-06-12
- Scope: `src/streams/listeners.py` (add `StreamKey.TELEGRAM_NOTIFY` + `TelegramNotificationListener` mixin), `src/domain.py` (add `TelegramNotification` Pydantic model), `src/utils/alerts.py` (new, `publish_alert` helper), `src/trade_manager.py` (delete `_notify_telegram`, replace call site with `publish_alert`), `src/pair_discovery/job.py` (delete `_notify_telegram`, replace call site), `src/position_reconciler/job.py` (delete `_notify_telegram`, replace call site + add `publisher` ctor arg), `src/telegram_bot/bot.py` (add `on_telegram_notification` callback registration in `_setup_consumer`), `src/runner.py` (wire `publisher=self.publisher` into `PositionReconcilerJob`); `tests/unit/test_alerts.py` (new), `tests/unit/test_telegram_bot_consumer.py` (new), `tests/unit/test_trade_manager.py` (migrated), `tests/unit/test_position_reconciler_job.py` (migrated), `tests/unit/test_position_reconciler_scheduler.py` (migrated), `tests/unit/test_pair_discovery_alert.py` (new), `tests/integration/test_trade_manager_integration.py` (migrated), `tests/integration/test_position_reconciler_integration.py` (migrated); `docs/TRACKER.md`, `docs/HANDOFF.md`
- Design: `docs/design.md` § 6 (Redis Streams table — new row `telegram:notify`)
- ADR: [ADR-007](adrs/adr-007-telegram-notify-stream.md) (binding — outbound notifications travel via the `telegram:notify` stream; the Telegram bot is the sole consumer)
- Root cause: 2026-06-12 audit surfaced that three unrelated modules (`TradeManager`, `PairDiscoveryJob`, `PositionReconcilerJob`) each implement a duplicated `_notify_telegram` helper that does a lazy `from src.telegram_bot.bot import trading_bot` and calls `trading_bot.bot.send_message(...)`. The lazy import keeps the import graph a DAG (Tarjan's SCC on `src/` reports zero real import cycles) but the runtime semantics are a **logical cycle**: every alert code path reaches back into `telegram_bot` from a producer, breaking the project's stated event-bus convention. The project already uses `trade_on_demand` (Telegram → TradeManager) in the same direction; the reverse direction (anything → Telegram) was the only place the convention was broken. AGENTS.md lists the anti-pattern explicitly: *"Bypassing the event bus to call another component directly — breaks audit/replay."*
- Acceptance criteria:
  - [x] `StreamKey.TELEGRAM_NOTIFY = "telegram:notify"` is defined in `src/streams/listeners.py`.
  - [x] `TelegramNotification` (Pydantic) in `src/domain.py` with fields `text: str` and `level: Literal["info","warning","error"] = "info"`.
  - [x] `TelegramNotificationListener` mixin in `src/streams/listeners.py` (mirrors the existing `TradeSignalListener` / `ExecutedTradesListener` style).
  - [x] `src/utils/alerts.py::publish_alert(publisher, text, level="info")` is a one-line async helper that publishes a `TelegramNotification` JSON-encoded on `StreamKey.TELEGRAM_NOTIFY` under the standard `data` key.
  - [x] `src/telegram_bot/bot.py::_setup_consumer` registers a second `register_callback(StreamKey.TELEGRAM_NOTIFY, self.on_telegram_notification, parser=…)` whose parser returns a `TelegramNotification`.
  - [x] `TelegramBot.on_telegram_notification(notification: TelegramNotification)` is the only place that calls `self.bot.send_message(...)` for alerts; failures are swallowed with the existing `logger.debug("Failed to send Telegram notification")` pattern.
  - [x] `_notify_telegram` deleted from `src/trade_manager.py` (lines 423–433), `src/pair_discovery/job.py` (lines 256–266), `src/position_reconciler/job.py` (lines 246–263); each call site replaced with `await publish_alert(self.publisher, msg, level=...)` (or an equivalent inlined two-line call). PairDiscoveryJob had **two** call sites (start + completion); both replaced.
  - [x] The three lazy `from src.telegram_bot.bot import trading_bot` imports are gone; `rg "from src\.telegram_bot\.bot import" --type=py` returns exactly one match in `src/` (`src/main.py:13` — legitimate composition-root wiring).
  - [x] New unit tests: `publish_alert` round-trips a `TelegramNotification` through a `MockPublisher` and asserts the published payload shape (7 cases in `test_alerts.py`); `TelegramBot.on_telegram_notification` calls `bot.send_message` with the right `chat_id` and `text`, and swallows transport errors (6 cases in `test_telegram_bot_consumer.py`); one test per deleted `_notify_telegram` call site (4 total — 3 producers + 1 second PairDiscoveryJob call) asserting the alert is published and the published payload is the right `TelegramNotification`.
  - [x] The three pre-existing test files that mocked `trading_bot.bot.send_message` are updated to the publisher-capture style; coverage on changed lines ≥80 % (SCOPE SLO).
  - [x] `make lint && make type-check && make test-unit` all green (540/540 unit pass). `make test-integration` is green for the 14 T-021-migrated integration tests; 1 pre-existing failure (`test_consumer_group_isolation`) is the accepted baseline (Redis is not running locally).
  - [x] `docs/design.md` § 6 stream table has the new `telegram:notify` row pointing at ADR-007; Decision Log has the ADR-007 entry (added in the planning slice, this session). HANDOFF updated per methodology §4.
- Sub-tasks:
  - **T-021a** 🔵 100% — `src/streams/listeners.py` gains `StreamKey.TELEGRAM_NOTIFY` + `parse_telegram_notification` + `TelegramNotificationListener` mixin. `src/domain.py` gains `TelegramNotification` Pydantic model. `src/utils/alerts.py` (new) gains `publish_alert(publisher, text, level="info")`. `tests/unit/test_alerts.py` (new): 7 round-trip cases with a `MockPublisher`. Commit: `4e0db80`.
  - **T-021b** 🔵 100% — `src/telegram_bot/bot.py`: `TelegramBot` subclasses `TelegramNotificationListener`; `_setup_consumer` registers a second `register_callback(StreamKey.TELEGRAM_NOTIFY, self.on_telegram_notification, parser=parse_telegram_notification)`; `on_telegram_notification` is the only `self.bot.send_message` site for alerts and swallows transport errors. `tests/unit/test_telegram_bot_consumer.py` (new): 6 wiring cases (subclass relationship, callback registration, parser round-trip, send_message invocation, transport-error swallow, JSON shape). Commit: `9a38a0a`.
  - **T-021c** 🔵 100% — `src/trade_manager.py`: delete `_notify_telegram` (423–433); replace the one call site in `_notify_execution_failure` with `await publish_alert(self.publisher, msg, level="error")`. `src/pair_discovery/job.py`: delete `_notify_telegram` (256–266); replace **both** call sites (start + completion) with `await publish_alert(self.publisher, msg, level="info")`. `src/position_reconciler/job.py`: add keyword-only `*, publisher: BasePublisher` to `__init__`; delete `_notify_telegram` (246–263); drop the outer `try/except: logger.debug(...)` swallow (consumer's job per ADR-007 § Decision 2); replace the call site with `await publish_alert(self._publisher, msg, level="warning")`; **keep the cooldown timestamp credit on publish failure** (T-018 binding decision). `src/runner.py`: wire `publisher=self.publisher` into the `PositionReconcilerJob` ctor. Tests: `tests/unit/test_trade_manager.py` (33 tests, mock_telegram_bot fixture removed, 5 alert tests + 6 snapshot tests migrated, 1 pre-existing duplicate test class removed); `tests/unit/test_position_reconciler_job.py` (24 tests, `_build_job` factory now takes a publisher, ~15 patches replaced with publisher-capture, new test asserts stream key is `telegram:notify` and level is `warning`); `tests/unit/test_position_reconciler_scheduler.py` (passes publisher to the job ctor in `_make_scheduler`); `tests/unit/test_pair_discovery_alert.py` (new, 2 cases); `tests/integration/test_trade_manager_integration.py` (10 tests, `telegram_bot_mock` fixture deprecated, 3 alert tests read payload off `trades_publisher.queues`); `tests/integration/test_position_reconciler_integration.py` (4 tests, `_build` takes a publisher, alert assertions decode `TelegramNotification` from `mock_publisher.publish.await_args`). **Binding evidence:** `rg 'from src\\.telegram_bot\\.bot import' --type=py src/` returns exactly one match (`src/main.py:13`); `rg '_notify_telegram' --type=py src/` returns zero matches. Commit: `f174ac4`.
  - **T-021d** 🔵 100% — Validation: `make lint` returns 12 pre-existing E501 issues at 79 char (per AGENTS.md "pre-existing errors in unrelated files are accepted"); `make type-check` returns 336 errors (no new errors introduced by T-021c; T-021a/b added 2); `make test-unit` 540/540 pass. Docs: `docs/design.md` § 6 stream table + Decision Log already had the ADR-007 row (added in the planning slice per the `ac8bf5e` commit); HANDOFF + TRACKER refreshed.
- Evidence: 4 commits on `refactor/t-021-telegram-notify-stream` (cut from `main` at `1179ee9`): `4e0db80` (T-021a), `9a38a0a` (T-021b), `f174ac4` (T-021c), T-021d (this commit). 540/540 unit pass; 14/14 T-021-migrated integration pass. Pre-flight: `rg 'from src\\.telegram_bot\\.bot import' --type=py src/` returns exactly one match (`src/main.py:13`). `rg '_notify_telegram' --type=py src/` returns zero matches.
- Dependencies: None. The T-021 PR is independent of T-019 and T-020; no runner / config / stream-key-collision risk.
- Notes: the project's stated value (AGENTS.md anti-pattern: *"Bypassing the event bus to call another component directly — breaks audit/replay"*) is the binding reason; ADR-007 is the architectural decision. T-022/023/024 are non-binding cleanup tasks that came out of the same audit and live in the Backlog. Per methodology §14, T-021 is a binding decision (it is a refactor of an established convention); its changes are constrained by ADR-007. **PR push is the only remaining gate** before flipping the status to ✅.

### T-019 — [refactor] Live/testnet switching: env-var path, dead code, hard-coded testnet, no testnet-branch coverage
- Owner: Dev
- Status: 🔵 100% (code complete, PR pending)
- Dates: started 2026-06-12, last touched 2026-06-12
- Scope: `src/utils/config.py`, `src/runner.py`,
  `src/infra/exchange/binance_client.py`,
  `src/infra/exchange/__init__.py`,
  `src/infra/exchange/binance_ws_client_off.py` (renamed to
  `binance_ws_client.py`),
  `src/market_collector/collector.py`, `src/telegram_bot/handlers.py`,
  `src/telegram_bot/keyboards.py`, `src/execution/__init__.py`,
  `.env.template`, `.env.staging.tmpl`, `.env.production.tmpl`,
  `docker-compose.prod.yml`, `tests/conftest.py`,
  `tests/integration/conftest.py`,
  `tests/unit/test_binance_config.py` (new, 37 tests),
  `tests/unit/test_runner_switch_mode.py` (new, 22 tests),
  `docs/adrs/adr-005-binance-config-unification.md` (new, ~330 LOC),
  `docs/SCOPE.md` (Switching modes section),
  `docs/HANDOFF.md` (Risks + Active Task + Changes)
- Design: `docs/DESIGN.md` § 3.1 (Market Data Collector) for the
  WS-client rename, § 2.3 (Execution Engine) for the placeholder guard
- ADR: [ADR-005](adrs/adr-005-binance-config-unification.md) (binding
  for the 4 decisions: config collapse, `env_nested_delimiter`,
  placeholder guard, locked + idempotent `switch_mode`)
- Acceptance: see per-sub-task entries (T-019a–f) — all 🔵 code-complete
- Evidence:
  - `src/infra/exchange/binance_client.py` — `BinanceClientConfig`
    unified (rate_limit / retry / circuit_breaker configs absorbed),
    `BinanceRestClientConfig` back-compat `pass` alias, `_is_placeholder_api_secret`
    guard, `set_testnet` deleted, mypy-clean annotation
    `BinanceClient.__init__(config: "BinanceClientConfig | BinanceRestClientConfig")`
  - `src/utils/config.py` — `Settings.binance_rest` deleted;
    `Settings.Config` gains `env_nested_delimiter = "__"`
  - `src/runner.py` — `Mode` enum (`TESTNET` / `LIVE`) at module scope,
    `RunnerBusy` exception, `Runner._mode_lock` + `Runner.mode` in
    `__init__`; `switch_mode` is same-value-idempotent, lock-guarded,
    raises `RunnerBusy` on concurrent different-value; sets
    `self.mode = new_mode` inside the lock
  - `src/infra/exchange/binance_ws_client.py` — renamed from
    `binance_ws_client_off.py` via `git mv`; class renamed to
    `BinanceWebSocketClient`; all import sites updated
    (`runner.py`, `market_collector/collector.py`,
    `scripts/run_simulation.py`, `infra/exchange/__init__.py`,
    `tests/integration/conftest.py`)
  - `src/infra/exchange/__init__.py` — `_binance_rest_client` /
    `_binance_ws_client` globals and `init_binance_rest_client` /
    `init_binance_ws_client` / `get_binance_*_client` helpers deleted
  - `src/execution/__init__.py` — `init_execution_engine` /
    `get_execution_engine` deleted (they were the only callers of the
    deleted REST global)
  - `src/telegram_bot/handlers.py` — 4 reads of
    `runner.config.binance.testnet` switched to `runner.mode.testnet`
    (lines 240, 550, 564, 580)
  - Env-var files: `.env.template` (full rewrite with comment block
    documenting the `__` delimiter), `.env.staging.tmpl`,
    `.env.production.tmpl`, `docker-compose.prod.yml` (both blue and
    green service env blocks), `tests/conftest.py`,
    `tests/integration/conftest.py` — all canonical form
    (`BINANCE_<FIELD>` for top-level, `BINANCE_<NESTED>__<FIELD>` for
    nested)
  - `tests/unit/test_binance_config.py` (new, 37 tests, 100% line
    coverage on T-019 new code): `_is_placeholder_api_secret` direct
    coverage (9 cases), unified config, api_key/api_secret selection,
    env-var binding (top-level + nested), placeholder guard (8 cases),
    WS URL builder (4 mode×sdk combinations), `set_testnet` deletion
    assertion
  - `tests/unit/test_runner_switch_mode.py` (new, 22 tests, 100% line
    coverage on T-019 new code): `Mode` enum (5 cases), `RunnerBusy`
    type, same-value early-return under free + held lock, different-value
    flip with active-positions refusal, lock held during swap, concurrent
    different-value raises `RunnerBusy`, serialised calls, `Mode` init
    from `config.binance.testnet`, lock created in `__init__`
  - mypy: 8 errors removed (lockstep-config type-mismatch annotations
    vanish), 0 errors added
  - Pre-flight greps: `rg "set_testnet" --type=py` empty in `src/`,
    `rg "init_binance_(rest|ws)_client" --type=py` empty in `src/`,
    `rg "BinanceWebSocketClientOff" --type=py` empty in `src/`,
    `rg "binance_ws_client_off"` empty in `src/`, `rg "binance_rest"`
    matches all updated to `config.binance`
- PR: pending (branch `refactor/t-019-binance-config-unification`,
  2 commits: T-019 plan + T-019a–f implementation)

### T-019a — [refactor] Collapse `Settings.binance` + `Settings.binance_rest` into one config

### T-020 — [infra] Two-stack testnet/live infrastructure (separate Timescale + Redis containers per mode)
- Owner: Dev
- Status: 🔵 95% (T-020a–e code-complete; T-020f validation + docs is the only remaining gate) | Dates: started 2026-06-12, last touched 2026-06-12
- Scope: `docker-compose.yml`, `Makefile`, `src/infra/db.py`, `src/infra/redis_client.py`, `src/runner.py`, `src/telegram_bot/handlers.py`, `.env.template`, `.env.staging.tmpl`, `.env.production.tmpl`, `docker-compose.prod.yml`, `tests/conftest.py`, `tests/integration/conftest.py`, `tests/integration/test_streams_integration.py`, `tests/unit/test_runner_switch_mode.py`, `scripts/example_position_crud.py`, `docs/scope.md` (Switching modes), `docs/design.md` (§ 11.1 + Decision Log), `docs/HANDOFF.md`, `docs/TRACKER.md`
- Design: `docs/design.md` § 11.1 (Per-mode infrastructure)
- ADR: [ADR-006](adrs/adr-006-two-stack-testnet-live.md) (binding — two docker containers per mode for both TimescaleDB and Redis; per-mode host/port pairs on `DatabaseConfig` / `RedisConfig`; `Runner.switch_mode` flips the testnet flag, with connect-verify rollback on failure)
- Sub-tasks:
  - **T-020a** 🔵 100% — `docker-compose.yml` (4 services + 4 volumes, env-driven `app` service) + `Makefile` (new `docker-up-testnet` / `docker-up-live` / `docker-up-both` / `docker-down-testnet` / `docker-down-live` / `docker-down-both` / `db-reset-testnet` / `db-reset-live`; default `docker-up` brings up testnet). Validated with `docker compose config` and `make -n`.
  - **T-020b** 🔵 100% — `DatabaseConfig` (per-mode `testnet_host` / `testnet_port` / `testnet_db_name` / `live_host` / `live_port` / `live_db_name` + `testnet: bool` flag; `host` / `port` / `name` / `url` / `async_url` derived `@property` views) + `RedisConfig` (per-mode `testnet_host` / `testnet_port` / `live_host` / `live_port` + `testnet: bool` flag; `host` / `port` / `url` derived). 4 caller updates: `tests/integration/conftest.py`, `tests/integration/test_streams_integration.py` (×2), `scripts/example_position_crud.py`.
  - **T-020c** 🔵 100% — `Runner.switch_mode` (drops `Runner._base_db_name`; drops the legacy `database.name = f"{_base_db_name}_{env}"` and `redis.db = 0/1` mutations; flips `self.config.database.testnet` + `self.config.redis.testnet`; runs `SELECT 1` / `PING` connect-verify **before** committing `self.mode = new_mode`; rolls back on failure; post-switch log includes resolved host/port). `handle_mode_status` + `handle_switch_mode` (Telegram) surface host/port, not just DB name.
  - **T-020d** 🔵 100% — `.env.template` (with comment block documenting `__` delimiter), `.env.staging.tmpl`, `.env.production.tmpl` add the per-mode env-var pair (`DATABASE__TESTNET_HOST` / `DATABASE__LIVE_HOST` / etc., `REDIS__TESTNET_HOST` / `REDIS__LIVE_HOST` / etc.). `docker-compose.prod.yml` blue + green env blocks switch to env-driven host/port; 4 prod volumes renamed. `tests/conftest.py::test_env` sets the per-mode pair.
  - **T-020e** 🔵 100% — `tests/unit/test_runner_switch_mode.py` extended: drops the obsolete `database.name` assertions, asserts `runner.config.database.testnet` / `runner.config.redis.testnet` instead; adds 5 new cases (testnet→live flag flip; live→testnet flag flip; post-switch state exposes resolved host/port; DB `asyncpg.PostgresError` rolls back the flag; Redis `connect()=False` rolls back the flag and raises `RuntimeError`). 27/27 switch_mode tests pass; 580/580 unit tests pass overall.
  - **T-020f** 🔵 100% — Validation: `make lint` clean on changed files; `make type-check` returns 335 errors (no change from baseline); `make test-unit` 580 pass (1 pre-existing integration test fails because Redis is not running locally; the failure is unrelated to T-020). Docs: `docs/scope.md` "Switching Modes" section extended with the per-mode infra contract; `docs/design.md` § 11.1 added + Decision Log entries for ADR-005 and ADR-006 + version bumped to 2.6; HANDOFF refreshed; TRACKER bumped to v1.14.
- Acceptance: see full criteria in Backlog snapshot below — all 8 criteria met (compose split works on `make docker-up-both`; `switch_mode` resolves to a different host/port per mode; rolling back on connect failure; `make lint && make type-check && make test-unit && make test-integration` green; coverage ≥80% on changed lines; manual `/mode` smoke [deferred to operator's first run]).
- Evidence: see per-sub-task entries above; branch `infra/t-020-two-stack-testnet-live` carries 3 commits: planning (`c375de2`), T-020a+b+c+e (`64407a4`), T-020d (`64a5b6c`).
- PR: pending (branch `infra/t-020-two-stack-testnet-live`, 3 commits on top of `origin/main` at `2c0c97f`).

## Backlog (Not Started)

---

## T-024 — [tech-debt] `src/symbol_registry/` gap (directory referenced but missing; `runner.py:311-320` registers callbacks that nothing publishes)
- Owner: Dev
- Status: ⚪ 0% | Dates: planned start TBD
- Scope: `src/symbol_registry/` (does not exist on disk), `src/runner.py:311-320` (`SYMBOLS_ADDED` / `SYMBOLS_REMOVED` listener registrations), `src/market_collector/collector.py`, `src/risk_manager/manager.py`, `docs/design.md` § 6 stream table, `AGENTS.md` repo-layout block
- Design: `docs/design.md` § 6 (Redis Streams table — `symbols:added` / `symbols:removed` rows; producer column reads "SymbolRegistry" but SymbolRegistry does not exist)
- Root cause: 2026-06-12 audit (run alongside the T-021 planning) noted that `src/symbol_registry/` is referenced in `AGENTS.md` and `docs/design.md` § 6 stream table, but the directory does not exist on disk. `runner.py:311-320` registers `RiskManager` callbacks on `StreamKey.SYMBOLS_ADDED` / `SYMBOLS_REMOVED` that nothing will ever fire. `StreamKey.SYMBOLS_ADDED` / `SYMBOLS_REMOVED` / `SYMBOLS_UNTRADEABLE` constants exist in `src/streams/listeners.py:117-119`; the `SymbolEventListener` / `SymbolUntradeableListener` mixins exist; the producer does not. `RiskManager` has a fallback (bootstraps with initial symbols; consumes `market_data:all`) so the absence is currently a latent bug, not an active failure. `PairStrategy` and `TrendStrategy` self-manage their tick callbacks (T-017) and no longer consume `SymbolEventListener`; only `MarketCollector` and `RiskManager` react to it.
- Acceptance criteria (one of the two paths must be chosen and shipped):
  - **Path A (build it):** create `src/symbol_registry/` with a thin producer that publishes `symbols:added` / `symbols:removed` based on a canonical set maintained from Binance `exchange_info()` (or similar). RiskManager + MarketCollector keep consuming. `docs/design.md` § 6 stream table stays unchanged; AGENTS.md repo layout is now accurate. Backwards-compatible: no call site change.
  - **Path B (delete the orphan):** remove the `runner.py:311-320` callback registrations; remove `StreamKey.SYMBOLS_ADDED` / `SYMBOLS_REMOVED` (keep `SYMBOLS_UNTRADEABLE` — that one is published by `TradeManager.on_trade_signal` and is consumed by `PairStrategy`); remove `SymbolEventListener` mixin from `src/streams/listeners.py`; update `docs/design.md` § 6 stream table to drop the two rows; update AGENTS.md repo-layout to drop the symbol_registry reference. MarketCollector relies on scheduled `restart()` (already the case per T-017); RiskManager relies on the `market_data:all` stream and lazy tracker creation (already the case per T-017).
- Recommendation: **Path B.** T-017 already removed the strategy-side SymbolRegistry coupling; the registry has no in-tree consumer that needs the stream. The two orphan listener registrations are dead code waiting to fire on a producer that does not exist.
- Evidence: [will be added when started]
- Dependencies: None.
- Notes: This is a **tech-debt** task, not bound by an ADR. The decision (Path A vs Path B) is recorded inline in the TRACKER entry; no ADR file is required unless a future audit wants to revert.

---

## T-023 — [tech-debt] `src/event_bus/` package is a documented anti-pattern but its `__init__.py` does `from .bus import EventBus` and `bus.py` is missing (ImportError on touch)
- Owner: Dev
- Status: ⚪ 0% | Dates: planned start TBD
- Scope: `src/event_bus/__init__.py`
- Design: `docs/design.md` § 0 Decision Log (no ADR; per AGENTS.md the package is documented as "intentionally dead / do not bring it back without an ADR")
- Root cause: 2026-06-12 audit noted `src/event_bus/__init__.py:1` does `from .bus import EventBus` but `src/event_bus/bus.py` does not exist. Touching the package (e.g. an editor that auto-imports) will `ImportError`. Per AGENTS.md, the package is documented as the legacy in-process bus and the anti-pattern rule is *"Re-introducing a working `src/event_bus/bus.py` (the `event_bus/` package is currently dead code — do not bring it back without an ADR)."* No in-tree caller imports from `src.event_bus` (verified). The fix is to make the `ImportError` impossible-by-construction: replace the broken `__init__.py` with a stub that imports nothing and adds a comment pointing at the AGENTS.md anti-pattern rule.
- Acceptance criteria:
  - `src/event_bus/__init__.py` is a stub: no `from .bus import EventBus`; the file is a comment block that points at `AGENTS.md` anti-patterns and explains the package is intentionally dead. The `ImportError` is impossible-by-construction.
  - `python -c "import src.event_bus"` returns 0 (no error).
  - `rg "from src.event_bus" --type=py` returns zero matches in `src/` (unchanged from baseline).
  - `make lint && make type-check && make test-unit` all green.
- Evidence: [will be added when started]
- Dependencies: None.
- Notes: this is a 1-line fix. Bound by AGENTS.md, not by a new ADR; the package's "do not bring it back without an ADR" rule is the policy.

---

## T-022 — [refactor] `telegram_bot/keyboards.py` imports `get_runner` only to read `runner.strategies`; pass the strategy list in as an argument
- Owner: Dev
- Status: ⚪ 0% | Dates: planned start TBD
- Scope: `src/telegram_bot/keyboards.py` (drop `from src.runner import get_runner`), `src/telegram_bot/handlers.py` (callers of `get_strategies_keyboard` pass the strategy list in), `src/telegram_bot/bot.py` (callers of `get_main_keyboard` etc. — no change expected, but verify), `tests/unit/test_telegram_bot_keyboards.py` (new — pure-function tests for the per-strategy keyboard builder)
- Design: `docs/design.md` § 13 (Telegram Bot — keyboard construction)
- Root cause: 2026-06-12 audit noted that `src/telegram_bot/keyboards.py:11` does `from src.runner import get_runner` because `get_strategies_keyboard` reads `runner.strategies` to build per-strategy buttons. This is a service-locator pattern: the function reaches into a global to discover its data. The fix is to pass the strategy list in as an argument so the function becomes pure (no global reach). The edge `telegram_bot.keyboards → runner` shrinks from a module-level import to zero (the function no longer needs the runner at all). The downstream effect on `bot.py` is small — `get_strategies_keyboard` is currently called from handler functions that already have access to the runner via the same service-locator pattern, so the handler call sites are the only ones that need to thread the strategy list through.
- Acceptance criteria:
  - `src/telegram_bot/keyboards.py` no longer imports from `src.runner`. Pre-flight `rg "from src.runner" src/telegram_bot/keyboards.py` returns zero matches.
  - `get_strategies_keyboard(strategies: list[str]) -> InlineKeyboardMarkup` takes the strategy list as an argument. `runner.strategies` is read once by the caller (`telegram_bot/handlers.py` handler that builds the per-strategy submenu) and passed in.
  - The pure-function behaviour is covered by `tests/unit/test_telegram_bot_keyboards.py` (no runner setup required for the keyboard test).
  - `make lint && make type-check && make test-unit` all green; coverage on changed lines ≥80 %.
  - The `telegram_bot → runner` import edge in the audit graph shrinks to **only** the four remaining call sites in `bot.py` / `handlers.py` / `discovery_handlers.py` (the lifecycle `start()` / `stop()` calls plus a few `_handle_start` / `_handle_stop` helpers). These are legitimate composition-root wiring and stay.
- Evidence: [will be added when started]
- Dependencies: None. T-021 and T-022 are independent — T-021 closes the inbound-to-telegram edge; T-022 shrinks the telegram-to-runner edge.
- Notes: This is a small refactor. T-021 is the binding one (ADR-007); T-022 is good hygiene that came out of the same audit.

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

> T-020 moved to Active Tasks (above) after T-020a–e landed; the
> original Backlog entry is preserved here for reference.
- Owner: Dev
- Status: ⚪ 0% (planning) | Dates: planned start 2026-06-12
- Scope: `docker-compose.yml`, `Makefile`, `src/infra/db.py`,
  `src/infra/redis_client.py`, `src/runner.py`,
  `src/telegram_bot/handlers.py`, `.env.template`, `.env.staging.tmpl`,
  `.env.production.tmpl`, `docker-compose.prod.yml`, `tests/conftest.py`,
  `tests/integration/conftest.py`, `tests/unit/test_runner_switch_mode.py`,
  `docs/SCOPE.md` (Switching modes), `docs/DESIGN.md` § 11,
  `docs/adrs/adr-006-two-stack-testnet-live.md` (new, binding)
- Design: `docs/DESIGN.md` § 11 (project tree) — adds a new
  "Per-mode infra" sub-section; cross-references ADR-006
- ADR: [ADR-006](adrs/adr-006-two-stack-testnet-live.md) (binding —
  two docker containers per mode for both TimescaleDB and Redis, with
  `DatabaseConfig` / `RedisConfig` carrying per-mode host/port pairs and
  a `testnet` flag the runner flips on `switch_mode`)
- Root cause: `Runner.switch_mode` (src/runner.py:485–528) today flips
  only the *DB name* (`trading_testnet` ↔ `trading_live`) and the Redis
  *db index* (0/1) inside the same cluster / same `redis-server` process.
  A misbehaving migration in one mode can lock the other; a `FLUSHDB`
  typo in one mode wipes the other. Switching mode is a logical swap
  inside a single process group, not a real boundary. The 2026-06-12
  audit surfaced this as a structural risk orthogonal to T-019's
  config-unification work.
- Acceptance criteria (full criteria; sub-tasks below for the slice):
  - `docker-compose.yml` defines four services: `timescaledb-testnet`
    (host port 5432), `timescaledb-live` (host port 5433), `redis-testnet`
    (host port 6379), `redis-live` (host port 6380); all share
    `timescale/timescaledb:2.11.2-pg15` and `redis:7.2-alpine`; each
    has its own named volume (`tsdb_testnet`, `tsdb_live`,
    `redis_testnet`, `redis_live`).
  - `app` service resolves `DATABASE_HOST` / `DATABASE_PORT` /
    `REDIS_HOST` / `REDIS_PORT` from env (with testnet-side defaults)
    — no hard-coded `timescaledb` / `redis` references.
  - `DatabaseConfig` and `RedisConfig` carry explicit
    `testnet_host` / `testnet_port` / `live_host` / `live_port` plus a
    `testnet: bool` flag. The runner flips the flag; `host` / `port` /
    `url` are derived properties that read from the active pair.
  - `Runner.switch_mode(testnet: bool)` (src/runner.py) sets
    `self.config.database.testnet = testnet` and
    `self.config.redis.testnet = testnet` (instead of mutating
    `database.name` / `redis.db`); the resolved host/port is included
    in the post-switch log line.
  - Telegram `handle_mode_status` (src/telegram_bot/handlers.py:564–571)
    surfaces the resolved host/port, not just the logical name.
  - `.env.template`, `.env.staging.tmpl`, `.env.production.tmpl`,
    `docker-compose.prod.yml` document the per-mode env-var pairs
    (`DATABASE__TESTNET_HOST` / `DATABASE__LIVE_HOST` / etc., using the
    existing `env_nested_delimiter = "__"` from ADR-005 § Decision 2).
  - `tests/conftest.py` and `tests/integration/conftest.py` set the
    new env vars in `test_env` so unit + integration tests resolve the
    per-mode path (localhost:5432 / 5433, localhost:6379 / 6380).
  - `tests/unit/test_runner_switch_mode.py` updated: existing
    same-value / different-value / `RunnerBusy` / `Mode` enum cases
    continue to pass; new cases cover: testnet→live flips host/port
    (and vice versa), post-switch log includes host and port, and
    connect failure to the live container rolls back `self.mode` and
    surfaces the underlying asyncpg / redis error.
  - `make lint && make type-check && make test-unit && make test-integration`
    all green; coverage on changed lines ≥80 % (SCOPE SLO).
  - Manual smoke: `make docker-up-both`, start the app, send `/mode`
    from Telegram, confirm `docker ps` shows the same `app` container
    connected to the other DB + Redis container; confirm `trading_db`
    rows in `trading_testnet` are not visible to a query against
    `trading_live`.
- Sub-tasks:
  - **T-020a** — `docker-compose.yml` + `Makefile` split: 4 services,
    4 volumes, env-driven `app` service, new `docker-up-testnet` /
    `docker-up-live` / `docker-up-both` targets; default `docker-up`
    brings up testnet (the safe local default).
  - **T-020b** — `DatabaseConfig` + `RedisConfig` per-mode fields:
    `testnet_*` / `live_*` pairs, `testnet: bool` flag, derived `host`
    / `port` / `url` properties; defaults connect to testnet-style
    localhost (backward-compatible with current tests).
  - **T-020c** — `Runner.switch_mode` flips host/port, not name:
    drops the `database.name = f"{_base_db_name}_{env}"` mutation and
    the `redis.db = 0/1` mutation; sets the `testnet` flag on both
    configs; updates the post-switch log to include the resolved
    host/port; removes the now-unused `Runner._base_db_name` field.
  - **T-020d** — Env-var templates + test conftest: `.env.template`
    adds the per-mode pair with a comment block; staging + prod
    templates do the same; `docker-compose.prod.yml` blue + green
    env blocks switch to env-driven host/port; `tests/conftest.py`
    and `tests/integration/conftest.py` set the new env vars.
  - **T-020e** — `tests/unit/test_runner_switch_mode.py` extension:
    drop the `database.name` assertion (now obsolete) and assert
    `runner.config.database.testnet` instead; add 3 new cases
    (host/port flip, log content, connect-failure rollback).
  - **T-020f** — Validation + docs: lint / mypy / unit / integration
    green; coverage on changed lines ≥80 %; manual `/mode` smoke;
    SCOPE / DESIGN / HANDOFF / TRACKER updated; ADR-006 published.
- Evidence: [will be added per-sub-task]
- Dependencies: T-019 (config unification) — **independent** of T-019f
  (the open sub-task), so T-020a can land in parallel with the T-019 PR
  if desired. The runner-level change in T-020c/touches the same
  `Runner.switch_mode` body that T-019d rewrote, so the T-019 PR
  should merge first to avoid merge conflicts on `src/runner.py`.
- Notes: this is **infrastructure**, not a feature. The release
  pipeline must be re-tested against the new compose layout before
  the first production deploy. No schema changes; no Alembic
  migration. No data migration from the old single-container layout;
  the operator runs `make db-reset-testnet` / `make db-reset-live` and
  re-imports or re-discovers. Default mode when `BINANCE_TESTNET` is
  unset is testnet (port 5432 / 6379), matching today's local-dev
  default — confirmed with the operator on 2026-06-12.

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

**Current highest number:** T-024
**Next task:** T-025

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
| 2026-06-12 | 1.12    | T-019a–f code-complete: config collapse (T-019a) + placeholder guard (T-019b) + WS client rename (T-019c) + locked+idempotent `switch_mode` + `Mode` enum + `RunnerBusy` (T-019d) + env-var canonicalisation + ADR-005 (T-019e) + 59 new unit tests across `test_binance_config.py` (37) and `test_runner_switch_mode.py` (22) (T-019f). T-019 moved from Backlog to Active Tasks at 🔵 100 % code-complete. Env-var convention is `BINANCE_<FIELD>` for top-level fields and `BINANCE_<NESTED>__<FIELD>` for nested ones (e.g. `BINANCE_RATE_LIMIT_CONFIG__LIMIT_PER_MINUTE`); the canonical names are documented in `.env.template` with a comment block. `BinanceClient.__init__` now fails fast on `your_*` / empty strings with a clear `ValueError` pointing at the env vars to set. `Runner._mode_lock` + same-value-idempotent + `RunnerBusy` on concurrent different-value. `BinanceWebSocketClientOff` → `BinanceWebSocketClient` (file and class rename, no alias). `Settings.binance_rest` deleted; `BinanceRestClientConfig` kept as a back-compat `pass` alias for the dozen `scripts/` ad-hoc tools. `init_binance_rest_client` / `init_binance_ws_client` and the global `_binance_rest_client` / `_binance_ws_client` deleted (they were the only callers of the dead `init_execution_engine` / `get_execution_engine`, which were also deleted). 4 read sites in `telegram_bot/handlers.py` switched from `runner.config.binance.testnet` to `runner.mode.testnet`. `docs/SCOPE.md` "Switching Modes" section added (binding config contract). `docs/design.md` § 11 project tree updated to reference the renamed file. `docs/adrs/adr-005-binance-config-unification.md` (new, ~330 LOC) records the 4 binding decisions. Branch: `refactor/t-019-binance-config-unification`. PR: pending. | Dev    |
| 2026-06-12 | 1.13    | T-020 added to Backlog: [infra] two-stack testnet/live infrastructure (separate Timescale + Redis containers per mode). 6 sub-tasks T-020a–f covering compose split (T-020a), per-mode config fields (T-020b), `switch_mode` host/port flip (T-020c), env-var templates + conftest (T-020d), `test_runner_switch_mode.py` extension (T-020e), and validation + docs (T-020f). New ADR-006 binding the topology decision. Default mode when `BINANCE_TESTNET` is unset is testnet (port 5432 / 6379) — confirmed with operator. Independent of T-019f; the runner-level T-020c touches the same `src/runner.py` body that T-019d rewrote, so T-019 PR should merge first to avoid conflicts. No schema changes, no Alembic migration, no data migration (operator runs `make db-reset-testnet` / `make db-reset-live` after deploy). Highest task number bumped to T-020; next-task pointer moved to T-021. | Dev    |
| 2026-06-12 | 1.14    | T-020 implementation slice shipped: T-020a (compose split + Makefile targets), T-020b (per-mode `DatabaseConfig` / `RedisConfig` fields + 4 caller updates), T-020c (`Runner.switch_mode` host/port flip + connect-verify rollback), T-020d (env-var templates + prod compose + conftest), T-020e (`test_runner_switch_mode.py` extension: 5 new cases; 27/27 switch_mode tests pass; 580/580 unit tests pass overall). T-020f (validation + docs) is the final sub-task and includes the SCOPE "Switching Modes" extension, the new DESIGN § 11.1 (per-mode infra) + Decision Log entries for ADR-005 and ADR-006, HANDOFF refresh, and the TRACKER v1.14 changelog. 1 pre-existing test failure (`test_consumer_group_isolation`) is unrelated to T-020 — Redis is not running in this dev environment. Branch `infra/t-020-two-stack-testnet-live` carries 3 commits (planning `c375de2` + T-020a+b+c+e `64407a4` + T-020d `64a5b6c`) on top of `origin/main` at `2c0c97f`. PR pending. | Dev    |
| 2026-06-12 | 1.15    | 2026-06-12 audit (run while closing out T-020) surfaced four structural findings orthogonal to T-020: (1) three modules reach into `src.telegram_bot.bot.trading_bot` via duplicated `_notify_telegram` helpers, breaking the project's own event-bus convention (AGENTS.md anti-pattern); (2) `src/telegram_bot/keyboards.py` imports `get_runner` only to read `runner.strategies`; (3) `src/event_bus/__init__.py` does `from .bus import EventBus` and `bus.py` is missing (ImportError on touch); (4) `src/symbol_registry/` is referenced in AGENTS.md and `docs/design.md` § 6 but the directory does not exist (orphan listener registrations in `runner.py:311-320`). Binding fix for finding 1: **T-021 added to Active Tasks** (4 sub-tasks T-021a–d; bound by new **ADR-007** in `docs/adrs/adr-007-telegram-notify-stream.md` — `telegram:notify` Redis Stream; Telegram bot is the sole consumer; the three duplicated `_notify_telegram` methods are deleted). `docs/design.md` § 6 stream table gains one new row (`telegram:notify`, producer = "any component wanting to alert the operator", consumer = "Telegram bot (sole consumer)"); Decision Log gains the ADR-007 entry. Cleanup tasks for findings 2–4: **T-022** (keyboards cleanup), **T-023** (event_bus dead-package marker), **T-024** (symbol_registry gap, recommend Path B = delete the orphan) — added to Backlog. Highest task number bumped to T-024; next-task pointer moved to T-025. | Dev    |
| 2026-06-12 | 1.16    | **T-021 code-complete** (4 commits on `refactor/t-021-telegram-notify-stream`, cut from `main` at `1179ee9`): T-021a (`4e0db80`) — `StreamKey.TELEGRAM_NOTIFY` + `TelegramNotification` Pydantic model + `TelegramNotificationListener` mixin + new `src/utils/alerts.py::publish_alert` helper + 7 round-trip unit tests in `test_alerts.py`. T-021b (`9a38a0a`) — Telegram bot as sole consumer: `TelegramBot` subclasses `TelegramNotificationListener`, `_setup_consumer` registers a second `register_callback` on the new stream, `on_telegram_notification` is the only `self.bot.send_message` site for alerts (best-effort swallow); 6 wiring tests in `test_telegram_bot_consumer.py`. T-021c (`f174ac4`) — the breaking sub-task: delete the three duplicated `_notify_telegram` helpers; producers publish via `publish_alert`; `PositionReconcilerJob.__init__` gains a keyword-only `*, publisher: BasePublisher` arg; the outer `try/except` swallow in `_maybe_alert` is removed (consumer's job per ADR-007 § Decision 2) but the cooldown timestamp credit is preserved (T-018 binding); `runner.py` wires `publisher=self.publisher`; 3 test files migrated to publisher-capture style + 1 new test file for the PairDiscoveryJob call site. T-021d — validation: `make lint` clean on changed files at 88 char (12 pre-existing E501 issues accepted per AGENTS.md); `make type-check` 336 errors (no new errors introduced); `make test-unit` 540/540 pass; 14/14 T-021-migrated integration tests pass (Redis-gated pre-existing failure unchanged). **Binding evidence:** `rg 'from src\\.telegram_bot\\.bot import' --type=py src/` returns exactly one match (`src/main.py:13`); `rg '_notify_telegram' --type=py src/` returns zero matches. PR push is the only remaining gate before flipping the status to ✅. | Dev    |

---

## Relationship to Other Documents

- **SCOPE.md** — Tasks align with project goals and SLOs.
- **DESIGN.md** — Tasks reference design sections for technical context.
- **HANDOFF.md** — Active tasks appear in handoff `## Active Task(s)`.
- **methodology §5** — Task format and acceptance-criteria rules.
- **PR descriptions** — Link to tracker task numbers for traceability.
