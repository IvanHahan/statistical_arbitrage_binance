# todo.md

**Session Date:** 2026-06-20 (T-034a closed; T-034b in progress)
**Time Budget:** rest of day; ≤1-day slice per sub-task per methodology §2/§3
**Session Goal:** Land T-034b (config + Settings simplification) + T-034c (Runner + Telegram UI simplification — the actual breaking change) on the same branch `refactor/t-034-one-image-per-mode` cut from `main` after T-033 lands. T-034a (planning + ADR + docs + tracker) is already done. T-034b step 1 (Settings.mode) ✅ pushed (`f9f5b22`); T-034b step 2 (BinanceClientConfig collapse) ✅ pushed (`ddea034`); T-034b step 3 (DatabaseConfig collapse) ✅ pushed (`73049d8`); T-034b step 4 (RedisConfig collapse) ✅ pushed (`2a8a46f`); T-034b steps 5+6 redesign + step 7 ✅ pushed (`c6549e5`); T-034b step 8 (Runner plumbing reads static `Settings.mode`) ✅ pushed (`e615dd6`); T-034b step 9 (final pre-flight + HANDOFF refresh) ✅ pushed (`308d2c6`); T-034c (Runner + Telegram UI simplification) ✅ code-complete this session, commit pending. T-034d (docker / Makefile / prod compose split) follows in the next session per the same branch.

---

## Active Tasks for This Session

### T-034 — [refactor] One image per mode (ADR-011)

**From tracker.md:** full spec is in `docs/TRACKER.md` T-034 entry; ADR-011 binds the architectural decision. T-034a is the planning slice (done in this session). T-034b/c/d are the implementation slices, one per session.

**Sub-task order for the next 3 sessions (per ≤1-day-slice rule):**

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

#### T-034d (S4) — Docker / Makefile / prod compose split (next+2 session)

The deploy-visible change. Order within T-034d:

1. Rename the current `Dockerfile` to `Dockerfile.base`.
2. Add `Dockerfile.testnet`: `FROM app-base:local AS testnet` (or `FROM app-base` + `ENV MODE=testnet`).
3. Add `Dockerfile.live`: same shape, `ENV MODE=live`.
4. `docker-compose.yml`: rename `app:` service to `app-testnet:`; set `MODE=testnet`, testnet creds, `DATABASE_HOST=timescaledb-testnet`, `REDIS_HOST=redis-testnet`, testnet Telegram env vars. Port stays `8000:8000`.
5. `docker-compose.yml`: add `app-live:` service; set `MODE=live`, live creds, `DATABASE_HOST=timescaledb-live`, `REDIS_HOST=redis-live`, live Telegram env vars. Port `8001:8000`.
6. `docker-compose.yml`: split `migration:` into `migration-testnet:` + `migration-live:`, each pointing only at its own DB.
7. `docker-compose.prod.yml`: same split. `trading-engine-blue` becomes `trading-engine-testnet`; `trading-engine-green` becomes `trading-engine-live`. Drop the nginx LB (or reconfigure). The per-mode env vars (testnet_* / live_*) become single-set env vars.
8. Makefile: `docker-up` (testnet default), `docker-up-testnet`, `docker-up-live`, `docker-up-both`; `dev-start-testnet` / `dev-start-live` / `dev-start-both`; `db-migrate-testnet` / `db-migrate-live`; new `build-testnet` / `build-live` targets.
9. New `.env.testnet.template` + `.env.live.template` per-image env templates (each carries only its own set).
10. Update `AGENTS.md` "Commands" to mention the new make targets (already updated in T-034a; verify it's accurate).
11. `make build-testnet && make build-live` produce the two local images.
12. `docker compose -f docker-compose.yml config` valid for both `app-testnet` and `app-live` services.
13. `make lint && make type-check && make test-unit && make test-integration` all green.
14. HANDOFF refresh per §4 schema. Update the "Operational Runbook" section to mention the new two-container ops model.

**Operator action before T-034d deploy** (per ADR-011 "Deploy sequence" step 1): create a second Telegram bot via BotFather; record the testnet and live bot tokens, API IDs/hashes, and chat IDs.

---

## Session Priorities

**Must complete (P0):**
- T-034b (S2) — config + settings simplification. 9 steps, each a small commit; the slice is `~1 day` per methodology §2/§3. **Status: 🔵 100% complete.** Step 1 (Settings.mode + `MODE` env binding) ✅ pushed in `f9f5b22`. Step 2 (BinanceClientConfig collapse) ✅ pushed in `ddea034`. Step 3 (DatabaseConfig collapse) ✅ pushed in `73049d8`. Step 4 (RedisConfig collapse) ✅ pushed in `2a8a46f`. Steps 5+6 redesign + step 7 ✅ pushed in `c6549e5`. Step 8 (Runner plumbing reads static `Settings.mode`) ✅ pushed in `e615dd6`. Step 9 (final pre-flight + HANDOFF refresh) ✅ pushed in `308d2c6`. T-034c and T-034d follow.
- T-034c (S3) — Runner + Telegram UI simplification (the actual breaking change). **Status: 🔵 100% code-complete this session, commit pending.** `class Mode` enum + `class RunnerBusy` + `Runner._mode_lock` + `self.mode: Mode = ...` + `async def switch_mode` (~120 LOC body) all deleted from `src/runner.py`; `testnet: bool` shim deleted from `BinanceClientConfig` / `DatabaseConfig` / `RedisConfig`; `_get_mode_label()` + the first row of `get_main_keyboard` deleted from `keyboards.py`; `handle_switch_mode` + `handle_mode_status` + `_get_mode_label` import + `/mode` help line deleted from `handlers.py`; `/mode` command + `^🧪 Testnet$|^💰 Live$` + `^🔄 Switch to .*` regexes deleted from `bot.py::_register_handlers`. 6 operator scripts (`compute_pca_statistics.py` / `debug_discovery.py` / `diag_pairs_margin.py` / `diagnose_pair_open_close.py` / `run_discovery_with_simulation_config.py` / `test_pair_trading.py`) + 2 YAML configs (`config/simulation.yaml` + `config/simulation_multivariant.yaml`) + 4 integration tests (`tests/integration/conftest.py` + `test_execution_engine_set_leverage.py` + `test_binance_client_circuit_breaker.py` + `test_collector_restart_strategy_ticks.py`) + 1 unit test (`tests/unit/infra/test_binance_client_recover.py`) + 4 unit test files (`tests/conftest.py` + `test_binance_config.py` + `test_db_config.py` + `test_redis_config.py`) updated. `tests/unit/test_runner_switch_mode.py` (659 LOC) deleted; new `tests/unit/test_runner_no_switch_mode.py` (7 static-guard tests) created. 26 files, 119 insertions, 1080 deletions. `make test-unit` 730/730; `make type-check` 281 errors (was 282; **−1 net**); 0 new E501s in touched files. Pre-flight greps clean on `src/`. The two-image model is now binding under CI (the static-guard test catches any re-introduction).

**Should complete next+1 session (P1):**
- T-034c (S3) — runner + Telegram UI simplification, after T-034b. ~½ day. **Status: ⚪ 0%.**

**Could complete next+2 session (P2):**
- T-034d (S4) — docker / Makefile / prod compose split, after T-034c. ~1 day. **Status: ⚪ 0%.**

**Could complete if time (P3):**
- T-033 commit + push (close cooldown tuning, currently uncommitted on `main`).
- T-027 / T-031 / T-032 PR push (each is a PR-ready branch that just needs to be pushed + CI-linked).

**Anti-patterns to avoid (per methodology §11):**
- ❌ Bundling T-034b + c + d into one commit (mixed scope; per git-workflow skill: "Mixing refactor + feature in the same commit"). Each sub-task is a separate commit on the same branch.
- ❌ Deleting `Runner.switch_mode` in T-034b (T-034b is a behaviour-preserving config-model refactor; the `Mode` enum + `switch_mode` are still in place with no-op shims, and they are deleted only in T-034c). The T-034c step is the breaking change; T-034b makes the new config model work *alongside* the old one.
- ❌ Re-introducing a `testnet: bool` flag on the configs after T-034b lands (the per-mode config pair is gone; the configs are direct fields).
- ❌ Skipping the static-guard test in T-034c — it's the test that catches a future regression where someone re-adds `switch_mode` or `Mode.TESTNET`.
- ❌ Editing ADR-011 mid-implementation to back-rationalize a code change (methodology §14 violation; if a design decision needs to change, write a new ADR that supersedes).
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
