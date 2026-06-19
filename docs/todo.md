# todo.md

**Session Date:** 2026-06-19
**Time Budget:** rest of day; ≤1-day slice per sub-task per methodology §2/§3
**Session Goal:** Ship T-033a planning docs (✅ done); next sessions implement T-033b–i. This todo is the per-sub-task order and acceptance checklist for building the two-process Binance + IBKR architecture.

---

## Active Tasks for This Session

### T-033 — [feature] Multi-exchange support: Binance + IBKR as two independent processes

**From tracker.md:** full spec is in `docs/TRACKER.md` T-033 entry; ADR-011 binds the architectural decision; this todo is the per-sub-task order and acceptance checklist for the implementation.

**Sub-task order for next sessions (per ≤1-day-slice rule):**

1. **T-033b — Docker Compose: per-exchange-mode infrastructure + two app services** (PR-worthy; commit 1)
   - Update `docker-compose.yml`:
     - Rename `app` → `app-binance`.
     - Add `app-ibkr` service on port 8001 with `CONFIG_PATH=config/ibkr.yaml` and `EXCHANGE=ibkr`.
     - Add IBKR TimescaleDB services: `timescaledb-ibkr-paper` (5434), `timescaledb-ibkr-live` (5435).
     - Add IBKR Redis services: `redis-ibkr-paper` (6381), `redis-ibkr-live` (6382).
     - Add `ibkr-gateway-paper` (4002) and `ibkr-gateway-live` (4001) services using a community IB Gateway image.
     - Update `migration` service env vars to run Alembic against all 4 DB URLs.
     - Add `depends_on` / healthchecks so both apps wait for migration + their own exchange infra.
   - Update `Makefile`:
     - Add `docker-up-binance`, `docker-up-ibkr`, `docker-up-all`.
     - Keep `docker-up` as infra-only default (no apps).
   - Acceptance:
     - `docker-compose config` validates.
     - `make docker-up-all` brings up all infra + both apps.
     - `curl http://localhost:8000/health` and `http://localhost:8001/health` respond.
     - No port collisions between Binance and IBKR services.

2. **T-033c — Configuration: per-exchange YAMLs + env selector + IBKR section** (PR-worthy; commit 2)
   - Create `config/binance.yaml` from current `config/simulation.yaml` (or rename if unused).
   - Create `config/ibkr.yaml` with:
     - `ibkr` config block: `paper: bool`, gateway host/port, credentials via env, stock universe.
     - Strategy config for a stock pair strategy.
   - Update `src/utils/config.py`:
     - Add `Settings.ibkr: IbkrClientConfig`.
     - Add `EXCHANGE` env var binding so `create_app` can select config path.
     - Keep `Settings.binance` unchanged for Binance process.
   - Update `.env.template` with IBKR env vars and per-service Telegram vars.
   - Acceptance:
     - `Settings.from_yaml("config/binance.yaml")` and `from_yaml("config/ibkr.yaml")` both load.
     - Env vars bind to the correct exchange config block.
     - `BINANCE_TESTNET_API_KEY` guard still rejects placeholders; IBKR placeholders rejected too.

3. **T-033d — FastAPI factory: remove import-time `init_runner` side effects** (PR-worthy; commit 3)
   - Refactor `src/main.py`:
     - Remove module-level `init_runner(settings)` / `get_runner()` side effects.
     - Add `def create_app(exchange: str, config_path: str) -> FastAPI`.
     - Load config, configure logging, create app, init runner inside factory.
     - Keep startup/shutdown event handlers, but retrieve runner from a per-process singleton.
   - Update `Dockerfile` CMD? No — command lives in `docker-compose.yml` service `command`.
   - Update `docker-compose.yml` `app-binance` / `app-ibkr` commands to use `create_app` factory.
   - Update tests that import `main` to use the factory or a fixture.
   - Acceptance:
     - `uvicorn "src.main:create_app('binance', 'config/binance.yaml')" --host 0.0.0.0 --port 8000` boots.
     - Same for IBKR.
     - Importing `src.main` no longer instantiates a real Runner/Telegram client.

4. **T-033e — Runner exchange abstraction + Binance adapter conformance** (PR-worthy; commit 4)
   - Introduce protocols in `src/infra/exchange/`:
     - `ExchangeClient` protocol with order/account/market methods.
     - `ExchangeWebSocketClient` protocol with subscribe/unsubscribe/connection methods.
   - Refactor `src/runner.py`:
     - Remove direct `BinanceClient` / `BinanceWebSocketClient` construction.
     - Add exchange factory that picks adapter by `config.exchange` / exchange config block.
     - Ensure `Runner` constructs Binance bot exactly as before.
   - Make `BinanceClient` / `BinanceWebSocketClient` explicitly implement the protocols (no behaviour change).
   - Update any direct type annotations in execution/strategies to use `ExchangeClient`.
   - Add unit tests asserting the factory picks Binance adapter for `exchange=binance`.
   - Acceptance:
     - `make test-unit` passes for Binance path.
     - `mypy src` shows no new errors from the abstraction.
     - `BinanceClient` integration tests still pass.

5. **T-033f — IBKR adapter: `IbkrClient` + `IbkrWebSocketClient` implementing protocols** (PR-worthy; commit 5)
   - Create `src/infra/exchange/ibkr_client.py`:
     - Implement `ExchangeClient` methods using `ib_insync` connection to gateway.
     - Handle stock symbology, no leverage, fractional/share sizing, market hours.
   - Create `src/infra/exchange/ibkr_ws_client.py`:
     - Implement `ExchangeWebSocketClient` by subscribing to IB Gateway market data.
   - Add `src/infra/exchange/ibkr_client_config.py` for `IbkrClientConfig`.
   - Add unit tests with mocked gateway (≥85% coverage on adapter code).
   - Add an integration test that boots `app-ibkr` against a paper gateway (or mocked).
   - Acceptance:
     - `IbkrClient` passes protocol conformance tests.
     - Unit coverage ≥85% on `src/infra/exchange/ibkr_*`.
     - `app-ibkr` health endpoint is healthy when gateway is reachable.

6. **T-033g — Telegram bot per-process wiring** (PR-worthy; commit 6)
   - Refactor `src/telegram_bot/bot.py`:
     - Replace module-level lazy `trading_bot` with explicit `create_telegram_bot(config: TelegramConfig)` factory.
     - Ensure `main.py` passes per-process Telegram config.
   - Update `src/main.py` factory to construct bot for each app service.
   - Update `docker-compose.yml` to inject per-service `TELEGRAM_BOT_TOKEN`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `TELEGRAM_CHAT_ID`.
   - Add unit tests that two bot instances do not share state.
   - Acceptance:
     - Each process starts its own Telegram bot with its own token.
     - Messages from Binance bot do not appear on IBKR bot and vice versa.
     - Existing Telegram tests still pass.

7. **T-033h — Migration service targets all four DBs** (PR-worthy; commit 7)
   - Update `scripts/migrate.py` (or migration service command) to accept/run against all four DB URLs.
   - Update `docker-compose.yml` `migration` service env vars:
     - `ALEMBIC_BINANCE_TESTNET_URL`, `ALEMBIC_BINANCE_LIVE_URL`, `ALEMBIC_IBKR_PAPER_URL`, `ALEMBIC_IBKR_LIVE_URL`.
   - Ensure migration runs once before `app-binance` and `app-ibkr` start.
   - Acceptance:
     - `docker-compose up migration` succeeds when all four DBs are healthy.
     - A migration failure blocks both apps (local-dev coupling per ADR-011).

8. **T-033i — Validation + docs refresh + PR merge** (commit 8; merge commit on green)
   - Run `make lint && make type-check && make test-unit`.
   - Run `make test-integration` for touched modules (`src/infra/exchange/`, `src/runner.py`, `src/main.py`, `src/telegram_bot/`).
   - Confirm coverage ≥85% on new IBKR adapter code.
   - Update `docs/HANDOFF.md` and `docs/TRACKER.md` as sub-tasks complete.
   - Acceptance:
     - All quality gates green.
     - Both bots can start side-by-side without Redis/Postgres collisions.
     - Binance bot can still switch testnet/live without affecting IBKR bot.

**Acceptance (full criteria; from TRACKER.md T-033):**
- [ ] ADR-011 accepted and listed in `docs/DESIGN.md` § 0.
- [ ] `docker-compose up -d` starts all infra, migration, `app-binance`, and `app-ibkr`.
- [ ] `http://localhost:8000/health` and `http://localhost:8001/health` both report healthy.
- [ ] Each Telegram bot responds only on its own exchange.
- [ ] Binance bot can switch testnet/live without affecting the IBKR bot.
- [ ] `make lint && make type-check && make test-unit` remain green.
- [ ] New IBKR adapter code reaches ≥85% test coverage.

**Session-specific notes:**
- T-033a is ✅ done (ADR-011 + DESIGN/TRACKER/HANDOFF/SCOPE updates committed to `feature/t-033-multi-exchange-docs`).
- T-033b is the natural first implementation slice — it establishes the compose topology and lets the later slices boot.
- T-033c and T-033d are independent after T-033b; T-033e depends on T-033d; T-033f depends on T-033e; T-033g depends on T-033d; T-033h depends on T-033b.
- Branch for implementation: `feature/t-033-multi-exchange` (cut from `main` after the docs branch is merged, or rebase on `main` if docs branch is still open).
- Keep each sub-task as one commit; the full T-033 is one PR or a PR per sub-task depending on review preference.

---

## Session Priorities

**Must complete (P0):**
- T-033a planning slice: ADR-011 + DESIGN/TRACKER/HANDOFF/SCOPE refresh. **Status: ✅ done this session.**

**Should complete next session (P1):**
- T-033b (docker-compose topology). **Time-box: 60 min.**
- T-033c (config per exchange). **Time-box: 60 min.**

**Could complete next session (P2):**
- T-033d (FastAPI factory). **Time-box: 45 min.**
- T-033e (runner exchange abstraction). **Time-box: 90 min.**

**Could complete if time (P3):**
- T-033f (IBKR adapter). **Time-box: 120 min.**

**Anti-patterns to avoid (per methodology §11):**
- ❌ Bundling compose + config + factory into one commit (mixed scope).
- ❌ Keeping the module-level `trading_bot` global while claiming per-process bots.
- ❌ Reaching into `PairsStrategy` or other strategy internals from the IBKR adapter.
- ❌ Editing ADR-011 mid-implementation to back-rationalize a code change — write a new ADR if a decision changes.
- ❌ Skipping integration tests because "the IBKR gateway is hard to run" — mock the gateway or add a health-only integration test.

---

## Context for This Session

**What happened last session:**
- Operator decided on two independent processes (Binance + IBKR) in one project, each with its own Telegram bot.
- ADR-011 created and pushed to `feature/t-033-multi-exchange-docs`.
- TRACKER T-033 added with 9 sub-tasks.

**Current blockers/dependencies:**
- None for T-033b onward. The Binance side is stable; T-019/T-020/T-021/T-025/T-026/T-027/T-031 are merged or in final PR state.
- IBKR gateway container image choice should be confirmed before T-033b (default: `ghcr.io/gnzsnz/ib-gateway:stable`).

**Environment notes:**
- Local docker daemon assumed running.
- Branch state: docs updates on `feature/t-033-multi-exchange-docs`; implementation branch not yet cut.

---

## Success Criteria for This Session

By end of this planning session, we should have:
- [x] ADR-011 created and accepted.
- [x] TRACKER T-033 with 9 sub-tasks.
- [x] DESIGN.md § 0 Decision Log updated.
- [x] SCOPE.md updated to reflect IBKR in scope.
- [x] HANDOFF.md refreshed with T-033.
- [x] This `docs/todo.md` created with granular sub-task order.

---

## Time Boxing

**Estimated breakdown (implementation sessions):**
- T-033b (docker-compose): ~60 min
- T-033c (config): ~60 min
- T-033d (FastAPI factory): ~45 min
- T-033e (runner abstraction): ~90 min
- T-033f (IBKR adapter): ~120 min
- T-033g (Telegram per-process): ~60 min
- T-033h (migrations): ~30 min
- T-033i (validation + docs): ~60 min
- Buffer for cross-doc consistency + commit/push: ~30 min
- **Total:** ~555 min (~9 hours). Realistic split across 2–3 sessions.

---

## Notes & Reminders

**Before starting implementation:**
- [ ] Confirm IB Gateway image choice with operator.
- [ ] Decide whether T-033 is one PR or one PR per sub-task.
- [ ] Rebase/branch from latest `main`.

**During implementation:**
- [ ] Run `make lint && make type-check && make test-unit` after each sub-task.
- [ ] Keep ADR-011 immutable; if a design decision changes, write ADR-012.

**After implementation:**
- [ ] Update TRACKER T-033 sub-task statuses and evidence.
- [ ] Refresh HANDOFF.md per methodology §4.
- [ ] Open PR(s) and link CI run + coverage %.

---

## Relationship to Other Documents

- **tracker.md** — T-033 status (⚪ 0% overall; T-033a ✅), sub-tasks a–i.
- **handoff.md** — Active Task = T-033, Decisions Made cites ADR-011.
- **design.md** — § 0 Decision Log lists ADR-011.
- **adrs/adr-011-two-independent-trading-processes.md** — Binding ADR (methodology §14).
- **methodology §3, §4, §5, §6, §11, §14** — session protocol, handoff schema, task format, DoD gates, anti-patterns, ADRs.

---

## Changelog

| Date       | Version | Changes                                                                                                          | Author |
|------------|---------|-------------------------------------------------------------------------------------------------------------------|--------|
| 2026-06-19 | 1.0     | Initial todo.md for T-033 planning + implementation slices; ADR-011 and tracker tasks already done               | Dev    |
