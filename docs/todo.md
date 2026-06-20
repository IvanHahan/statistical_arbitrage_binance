# todo.md

**Session Date:** 2026-06-20 (T-034d closed; T-034 ✅ 100%)
**Time Budget:** T-034 complete; next session is post-T-034 (T-033 + PR push + operator actions).
**Session Goal:** T-034 ✅ 100% (T-034a ✅ docs; T-034b ✅ 8 commits; T-034c ✅ 1 commit `7399567`; T-034d ✅ 2 commits `104ffee` + `c1895fb` this session). **T-034d shipped**: ADR-012 (one image, two env files; supersedes ADR-011 § D1 only) + ADR-011 Status field edit + AGENTS.md + scope.md + design.md v2.9 + TRACKER.md v1.37 + HANDOFF.md + todo.md v3.0 (docs commit `104ffee`); `docker-compose.yml` + `docker-compose.prod.yml` split into `app-testnet` + `app-live` (per-service `env_file:`); `migration` service split into per-mode; nginx LB dropped; per-mode double env block dropped; `green` profile + `DEPLOYMENT_COLOR` labels dropped; Makefile per-mode targets + `make build` (single image); `.env.template` deleted; `.env.testnet.template` + `.env.live.template` created; `tests/integration/test_docker_compose_config.py` updated (new `_app_services` + `_service_env` helpers + 2 new tests; 11 passed + 1 skipped); `tests/integration/conftest.py` back-compat fallback removed; 3 integration test docstrings + `tests/conftest.py:33` comment updated.

---

## Active Tasks for This Session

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
- T-034d (S4) — One image, two env files (the deploy-visible half of ADR-012). **Status: 🔵 in progress this session.** Per ADR-012 § D1 + D2 (one image, two env files; supersedes ADR-011 § D1 only — D2-D8 preserved): single `trading-engine:<sha>` image used by both `app-testnet` and `app-live` services; per-service `env_file:` (`.env.testnet` / `.env.live`); `Dockerfile` is unchanged (no per-mode Dockerfile); `make build` produces the single image (no `build-testnet` / `build-live`); `migration` service split into `migration-testnet` + `migration-live` (one per mode); `docker-compose.prod.yml` blue/green → testnet/live, drop nginx LB, drop per-mode double env vars. Steps: (1) `docker-compose.yml` rename `app:` → `app-testnet:` + add `app-live:` + per-service `env_file:`; (2) split `migration:` into per-mode; (3) `docker-compose.prod.yml` same split + drop nginx + drop per-mode double env block + drop `green` profile; (4) Makefile `make build` + per-mode `docker-up-*` + `db-migrate-testnet` / `db-migrate-live` + `dev-start-*`; (5) delete `.env.template` + create `.env.testnet.template` + `.env.live.template`; (6) `tests/integration/test_docker_compose_config.py` update `_app_services` helper + `test_per_mode_db_hosts_present`; (7) remove `tests/integration/conftest.py:20-25` back-compat fallback; (8) update 3 integration test docstrings + `tests/conftest.py:33` comment; (9) HANDOFF refresh per §4. Validation: `make test-unit` 730/730 unchanged; `make test-integration` 48/48 + 1 skipped unchanged + the docker_compose_config tests pass; `make type-check` 281 errors unchanged; `make lint` 0 new errors; `docker compose -f docker-compose.yml config` valid for both `app-testnet` and `app-live` services.

**Done (✅):**
- T-034a (S1) — planning + ADR-011 + docs + tracker (docs-only). ✅ shipped in `359a0d0` + `023f470`.
- T-034b (S2) — config + Settings simplification. **✅ 8 commits pushed.** `f9f5b22` (Settings.mode), `ddea034` (BinanceClientConfig), `73049d8` (DatabaseConfig), `2a8a46f` (RedisConfig), `cf02820` (initial 8 per-mode Telegram design — later reverted), `c6549e5` (4 single-set Telegram + env template rewrite), `e615dd6` (Runner reads static Settings.mode), `308d2c6` (final pre-flight + HANDOFF refresh).
- T-034c (S3) — Runner + Telegram UI simplification. **✅ 1 commit pushed in `7399567`.** `class Mode` enum + `class RunnerBusy` + `Runner._mode_lock` + `self.mode: Mode = ...` + `async def switch_mode` (~120 LOC body) all deleted from `src/runner.py`; `testnet: bool` shim deleted from `BinanceClientConfig` / `DatabaseConfig` / `RedisConfig`; `_get_mode_label()` + the first row of `get_main_keyboard` deleted from `keyboards.py`; `handle_switch_mode` + `handle_mode_status` + `_get_mode_label` import + `/mode` help line deleted from `handlers.py`; `/mode` command + `^🧪 Testnet$|^💰 Live$` + `^🔄 Switch to .*` regexes deleted from `bot.py::_register_handlers`. 6 operator scripts + 2 YAML configs + 4 integration tests + 5 unit test files updated. `tests/unit/test_runner_switch_mode.py` (659 LOC) deleted; new `tests/unit/test_runner_no_switch_mode.py` (7 static-guard tests) created. 26 files, 119 insertions, 1080 deletions. `make test-unit` 730/730; `make type-check` 281 errors (was 282; **−1 net**); 0 new E501s in touched files. Pre-flight greps clean on `src/`.

**Could complete if time (P3):**
- T-033 commit + push (close cooldown tuning, currently uncommitted on `main`).
- T-027 / T-031 / T-032 PR push (each is a PR-ready branch that just needs to be pushed + CI-linked).

**Anti-patterns to avoid (per methodology §11):**
- ❌ Bundling T-034d (compose + Makefile + env + tests) into one mega-commit. Per git-workflow skill: "Mixing refactor + feature in the same commit". T-034d is split into 2 commits: docs (ADR-012 + ADR-011 status + AGENTS + scope + design + todo + tracker + handoff) + code (compose + Makefile + env templates + tests).
- ❌ Editing ADR-011 D1's decision text instead of writing ADR-012 (methodology §14 violation; the only mutable part of a superseded ADR is the Status field). The operator initially proposed editing ADR-011 directly; the methodology SSOT forbids it. ADR-012 was written instead; the supersession is mechanical (Status field edit only on ADR-011).
- ❌ Re-introducing per-mode `Dockerfile.testnet` / `Dockerfile.live` / per-mode `build-testnet` / `build-live` Makefile targets. The one-image two-env-files model is binding under ADR-012.
- ❌ Re-introducing a `testnet: bool` flag on the configs (the per-mode config pair is gone; the configs are direct fields per ADR-011 § D3/D4/D5).
- ❌ Skipping the static-guard test in `tests/unit/test_runner_no_switch_mode.py` — it enforces the no-runtime-switch invariant that ADR-011 § D2 binds.
- ❌ Skipping the back-compat fallback removal at `tests/integration/conftest.py:20-25` — the operator's local `.env` migration is part of T-034d (step 9 of the new plan).
- ❌ Opening the PR before T-034d lands (T-034a is docs-only; T-034b/c/d are the code commits; the PR-worthy commits are T-034c + T-034d combined, or 3 separate PRs if the operator prefers).

---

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

## Relationship to Other Documents

- **tracker.md** — T-034 status (🔵 0%), sub-tasks a–d, v1.25 changelog row
- **handoff.md** — Active Task = T-034, Decisions Made cites ADR-011, Next Steps reprioritised with T-034b at the top, Status Summary gains T-034 row
- **scope.md** — "Per-mode deployment" replaces "Switching Modes (Testnet ↔ Live)" (binding under ADR-011)
- **design.md** — § 0 Decision Log gains ADR-011 row; § 11.1 rewritten; version bumped to 2.8
- **adrs/adr-011-one-image-per-mode.md** — Binding ADR (methodology §14); supersedes ADR-005 § D4 + ADR-006 § D3 + § D4
- **AGENTS.md** — new anti-pattern rule forbids re-introducing the runtime mode switch; commands updated; repo layout updated
- **methodology §3, §4, §5, §6, §14** — session protocol, handoff schema, task format, DoD gates, ADRs

---

## Changelog

| Date       | Version | Changes                                                                                                          | Author |
|------------|---------|-------------------------------------------------------------------------------------------------------------------|--------|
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
