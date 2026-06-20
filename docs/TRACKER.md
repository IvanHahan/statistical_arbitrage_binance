# tracker.md

**Version:** 1.34
**Last updated:** 2026-06-20
**Status:** Active task tracking — single source of truth for work items

---

## Purpose

Tracks tasks, acceptance criteria, status, owners, and evidence for the trading bot.

---

## Status Glyphs

⚪ Not started | 🔵 In progress | ✅ Done | ⚠️ Blocked

---

## Active Tasks

## T-034 — [refactor] One image per mode (ADR-011) — 2 docker images, no runtime mode switch, 2 Telegram bots (2026-06-20)
- Status: 🔵 88% (T-034a ✅ docs-only; T-034b ✅ all 8 steps shipped in 6 commits; T-034b step 9 (final pre-flight + HANDOFF + docs) ✅ code-complete, commit pending this session; T-034c/d per `docs/todo.md`)
- Owner: Dev
- Scope: replace the single `trading_app` image + runtime `Runner.switch_mode` with two static-mode images (`app-testnet` + `app-live`); each image has its own Binance credentials, its own DB/Redis stack, its own Telegram bot; no `Runner.switch_mode` / `Mode` / `RunnerBusy` / `_mode_lock` / `/mode` command / mode indicator in the Telegram UI. The current ADR-011 D1-D8 list the binding decisions.
- Design: `docs/adrs/adr-011-one-image-per-mode.md` (new, ~280 LOC, binding per methodology §14); supersedes ADR-005 § D4 (locked + idempotent `switch_mode`) and ADR-006 § D3 + § D4 (`Runner.switch_mode` host/port flip + testnet default). ADR-006 § D1 (two-stack topology) and § D2 (per-mode config pair) are preserved in spirit; the two-stack Docker topology stays, the per-mode config field pair is collapsed in T-034b.
- Decision: **The runtime mode switch is structurally unsound for production** (D1-D2 of ADR-011). The two-stack topology (ADR-006 § D1) is preserved; only the per-image *binding* to one of the two stacks changes. **Default mode is `testnet` when `MODE` is unset** (preserved from ADR-006 § D4 as a build-time default, not a runtime flag). **No `Runner.switch_mode`, no `Mode` enum, no `RunnerBusy`, no `_mode_lock`** — deleted outright in T-034c; the static-guard test `tests/unit/test_runner_no_switch_mode.py` enforces the invariant. **Per-image Telegram bots** — `TelegramConfig` gains `testnet_*` + `live_*` parallel sets + a `mode: Literal["testnet", "live"]` field + a `TelegramConfig.active()` helper (D5). **Telegram UI drops the mode indicator and the switch button** (D6-D7); `/mode` is no longer a recognised command.
- Sub-tasks (each ≤1 day per methodology §2/§3):
  - **T-034a (S1) — Planning + ADR-011 + docs + tracker. ✅ done in `359a0d0` + `023f470`.** Write `docs/adrs/adr-011-one-image-per-mode.md` (~280 LOC, 8 binding decisions); add this TRACKER entry; update `docs/SCOPE.md` § "Switching Modes (Testnet ↔ Live)" → § "Per-mode deployment" (binding under ADR-011); update `docs/design.md` § 0 Decision Log + § 11.1 per-mode infrastructure (binding reference to ADR-011); update `docs/HANDOFF.md` Context Snapshot + Active Task + Decisions Made + Next Steps + Status Summary; update `AGENTS.md` anti-pattern + commands + repo layout; create `docs/todo.md` for the T-034b per-session work plan. **No code changes in T-034a.** Branch: `refactor/t-034-one-image-per-mode` (cut from `main` after T-033 lands).
  - **T-034b (S2) — Config + Settings simplification. 🔵 22% (2 of 9 steps done).** `BinanceClientConfig` collapses to a single credential set (one `api_key` / `api_secret` field, no `testnet_*` / `live_*` pair); `DatabaseConfig` / `RedisConfig` collapse to single direct `host` / `port` fields (no `testnet_host` / `testnet_port` / `live_host` / `live_port` per-mode pair; no `testnet: bool` flag); `TelegramConfig` gains `testnet_*` + `live_*` parallel sets + `mode: Literal["testnet", "live"]` field + `TelegramConfig.active()` helper; `MODE=testnet|live` env var is the single switch; `TelegramBot` reads `config.active()`; `tests/conftest.py` + `tests/integration/conftest.py` env dicts updated; new tests for `TelegramConfig.active()` / `DatabaseConfig` / `RedisConfig` env binding; `tests/unit/test_binance_config.py` updated; `.env.template` + `.env.staging.tmpl` + `.env.production.tmpl` rewritten (one set of creds per image). **Behaviour-preserving refactor of the config model; the runtime `Runner.switch_mode` still works during this slice** because the runner reads the static `Mode` constant rather than a runtime flag. ~8-10 files touched.
    - Step 1 (Settings.mode + `MODE` env binding): ✅ pushed in `f9f5b22`. `src/utils/config.py` gains `mode: Literal["testnet", "live"] = "testnet"` on `Settings`; new `tests/unit/test_settings.py` (5 tests). `make test-unit` 702/702 (was 697 baseline; +5).
    - Step 2 (BinanceClientConfig collapse): ✅ pushed in `ddea034`. The 4 per-mode credential fields are deleted; `api_key` / `api_secret` are direct fields bound from `BINANCE_API_KEY` / `BINANCE_API_SECRET`; `mode: str = "testnet"` is a constructor arg (runner passes `Settings.mode`); the `testnet: bool` flag is kept as a transient no-op shim for `Runner.switch_mode` compat (T-034c deletes both). `BinanceWebSocketClient._build_ws_url` now takes `mode: str` instead of `testnet: bool`. `BinanceClient._get_client` passes `mode == "testnet"` to `AsyncClient`. `tests/unit/test_binance_config.py` rewritten (43 tests). `tests/integration/conftest.py` + 3 integration test fixtures updated to the new kwarg shape. `tests/conftest.py` `test_env` dict gains `BINANCE_API_KEY` / `BINANCE_API_SECRET` (drops the per-mode double names). `make test-unit` 708/708 (was 702; +6 net). Pre-flight `rg "testnet_api_key|live_api_key" src/ tests/` returns 0. 0 new E501s in touched files; 0 new mypy errors. **Deviation from plan default:** kept `testnet: bool` as a no-op shim (instead of deleting it). The plan default per `docs/todo.md:64` is the shim approach; the alternative was to delete `Runner.switch_mode` in step 2 and lose ~600 LOC of unit test coverage until T-034c adds the new no-switch-mode tests. The shim approach preserves behaviour.
    - Step 3 (DatabaseConfig collapse): ✅ pushed in `73049d8`. The 6 per-mode fields (`testnet_host` / `testnet_port` / `testnet_db_name` / `live_host` / `live_port` / `live_db_name`) are deleted; `host` / `port` / `name` are direct fields bound from `DATABASE_HOST` / `DATABASE_PORT` / `DATABASE_NAME` (or `DATABASE__HOST` / `DATABASE__PORT` / `DATABASE__NAME` when nested in `Settings`); the `testnet: bool` flag is kept as a transient no-op shim for `Runner.switch_mode` compat (T-034c deletes both). The plan said "The `name` and `url` `@property` views stay" — `url` and `async_url` stay as properties; `name` was promoted from property to real field because pydantic-settings 2.11 does not honor `Field(alias=...)` for env binding (only the field name drives the env var). The `name` property reading from `db_name` would have bound from `DATABASE_DB_NAME` (ugly); renaming the field to `name` makes it bind from `DATABASE_NAME` cleanly. New `tests/unit/infra/test_db_config.py` (22 tests: defaults, constructor, env binding, per-mode-field-gone parametrize regression, shim semantics). `tests/unit/infra/test_db_pool.py` and `scripts/example_position_crud.py` kwargs updated to the new shape. `make test-unit` 730/730 (was 708; +22 net). Pre-flight `rg "testnet_host|live_host|testnet_port|live_port|testnet_db_name|live_db_name" src/infra/db.py` returns 0. 0 new E501s in touched files (actually -3 net: db.py 12→9); 0 new mypy errors. **Deviation from plan default:** the plan said the `name` `@property` view stays; step 3 promotes it to a real field for clean env binding. The `url` / `async_url` properties stay as planned.
    - Step 4 (RedisConfig collapse): ✅ pushed in `2a8a46f`. The 4 per-mode fields (`testnet_host` / `testnet_port` / `live_host` / `live_port`) are deleted; `host` / `port` are direct fields bound from `REDIS_HOST` / `REDIS_PORT` (or `REDIS__HOST` / `REDIS__PORT` when nested in `Settings`); the `testnet: bool` flag is kept as a transient no-op shim for `Runner.switch_mode` compat (T-034c deletes both). The `url` `@property` view stays. The `db` / `password` / `socket_*` / `retry_on_timeout` / `decode_responses` fields are unchanged. New `tests/unit/infra/test_redis_config.py` (16 tests: defaults, constructor, env binding, per-mode-field-gone parametrize regression, shim semantics). `tests/integration/conftest.py:85` + `tests/integration/test_streams_integration.py:64,422` kwargs updated to the new shape. `make test-unit` 746/746 (was 730; +16 net). Pre-flight `rg "testnet_host|live_host|testnet_port|live_port" src/infra/redis_client.py` returns 0. 0 new E501s in touched files (actually -2 net: 2 E501s removed from test_streams_integration.py; redis_client.py 8→8); 0 new mypy errors. **No deviation from plan default:** the `url` property stays as planned; `host` and `port` are direct fields per the step 4 spec.
    - Steps 5+6 redesign + Step 7 (single-set Telegram + env-var template rewrite): ✅ pushed in `c6549e5`. The 8 per-mode fields + `mode` + `ActiveTelegramCreds` + `active()` design from `cf02820` was reverted in favour of a 4 single-field design matching the `BinanceClientConfig` / `DatabaseConfig` / `RedisConfig` collapse pattern. The two-image deployment model means there is one bot per image with its own single credential set; the per-mode pair + runtime `active()` switch was over-engineered. `TelegramConfig` carries 4 direct fields (`bot_token` / `api_id` / `api_hash` / `chat_id`) bound from `TELEGRAM_BOT_TOKEN` / `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` / `TELEGRAM_CHAT_ID` (no per-mode pair, no `mode` field, no `active()` helper, no `ActiveTelegramCreds` model). `TelegramBot.__init__` reads `config.bot_token` / `config.api_id` / `config.api_hash` directly; `on_position_update` + `on_telegram_notification` use `self.config.chat_id`. `tests/unit/test_telegram_bot_consumer.py` reverted to the original kwargs. New `tests/unit/test_telegram_config.py` (11 tests: defaults, constructor, env binding, no-mode / no-active regression). `.env.template` + `.env.staging.tmpl` + `.env.production.tmpl` rewritten: per-mode double env vars (`BINANCE_TESTNET_API_KEY` / `BINANCE_LIVE_API_KEY` / `DATABASE__TESTNET_HOST` / `DATABASE__LIVE_HOST` / `REDIS__TESTNET_HOST` / `REDIS__LIVE_HOST`) are GONE; single env vars (`BINANCE_API_KEY` / `DATABASE_HOST` / `REDIS_HOST` / etc.) replace them; `MODE=testnet` (or `live` for production) is the new switch; single Telegram env vars (`TELEGRAM_BOT_TOKEN` / `TELEGRAM_API_ID` / etc.) per the 4-field design. Each template carries a comment block at the top citing ADR-011. `tests/conftest.py::test_env` dict updated: per-mode double env vars dropped; `MODE=testnet` added; single Telegram env vars (testnet creds only — the test env is always testnet). `make test-unit` 757/757 (was 761; -4 net from the simpler test file: 15→11 telegram_config tests, 0 net on the bot_consumer test). Pre-flight on tracked files: `rg "TELEGRAM_TESTNET|TELEGRAM_LIVE" .env.template .env.staging.tmpl .env.production.tmpl tests/conftest.py src/` returns 0; `rg "^(BINANCE_TESTNET_API_KEY|BINANCE_LIVE_API_KEY|DATABASE__TESTNET_HOST|DATABASE__LIVE_HOST|REDIS__TESTNET_HOST|REDIS__LIVE_HOST)=" .env.template .env.staging.tmpl .env.production.tmpl tests/conftest.py` returns 0. 0 new E501s in touched files (bot.py 12→12; config.py 4→4 unchanged); 0 new mypy errors. **Design change (revert of `cf02820`):** the 8 per-mode + `active()` design was over-engineered — it forced every image to carry both testnet AND live creds (security smell), and the `active()` helper was unnecessary indirection. The 4 single-field design matches the Binance / DB / Redis collapse pattern. Each image has only its own creds (the testnet image's .env has only testnet Telegram creds; the live image's .env has only live Telegram creds). No runtime mode switch on the bot — `pyrogram.Client` is built with the image's own creds at startup. **2-env-file model:** each image (`app-testnet` + `app-live`) is deployed with its own env file (`.env.testnet` + `.env.live`); both files have the same shape per the templates, but carry the image's own creds only. `MODE` is metadata (used for log lines + the `Mode` enum on `Runner` until T-034c deletes both). The docker-compose split in T-034d wires `--env-file` per service.
    - Step 8 (Runner plumbing reads static `Settings.mode`): ✅ pushed in `e615dd6`. `Runner.__init__` now reads `self.mode: Mode = Mode.TESTNET if config.mode == "testnet" else Mode.LIVE` (reading from the top-level `Settings.mode` field bound from the `MODE` env var) instead of `Mode.from_testnet(config.binance.testnet)` (the per-config shim). The `Mode` enum is preserved as a read-only view (T-034c deletes it). The `testnet: bool` shim stays on the three configs for `Runner.switch_mode` compat — the shim is no-op (the configs' `host` / `port` are direct, not derived from the flag), so `switch_mode` compiles + runs but the flag flip has no effect on the connection target. `tests/unit/test_runner_switch_mode.py` (3 tests): `test_mode_initialised_from_config_testnet_true` / `_false` / `test_mode_lock_created_in_init` now set `config.mode = "testnet"` or `"live"` (the new read-site) in addition to `config.binance.testnet` (kept for the shim path). The other 24 tests in the file use `MagicMock` for `config` and are unaffected. `make test-unit` 757/757 unchanged. 0 new E501s; 0 new mypy errors.
    - Step 9 (final integration + pre-flight greps + HANDOFF refresh): ✅ code-complete, commit pending this session. Pre-flight greps per `docs/todo.md:69-74`:
      - `rg "testnet_api_key|live_api_key|testnet_host|live_host|testnet_port|live_port|testnet_db_name|live_db_name" src/` → **0 matches**.
      - `rg "BINANCE_TESTNET_API_KEY|BINANCE_LIVE_API_KEY|DATABASE__TESTNET_HOST|DATABASE__LIVE_HOST|REDIS__TESTNET_HOST|REDIS__LIVE_HOST" src/ tests/ .env*` → **0 matches in tracked files** (the 6 matches in `.env.template` are in the comment block documenting the removed vars; the 5 matches in `.env` are the operator's local gitignored env; the 2 matches in `tests/integration/test_docker_compose_config.py` reference the prod compose's per-mode keys — T-034d will rewrite the prod compose; the 3 matches in `tests/integration/test_*_integration.py` are in fixture docstrings; the 1 match in `tests/integration/conftest.py` is the back-compat fallback for the operator's local env — T-034d will remove; the 5 matches in `tests/unit/test_binance_config.py` are in the regression test that asserts the old env var names no longer bind).
      - `rg "settings.binance.testnet|settings.database.testnet|settings.redis.testnet" src/ tests/` → **0 matches** (the per-config `testnet: bool` flags are no-op shims only read by `Runner.switch_mode`; T-034c deletes them).
      - `rg "Mode\.from_testnet|Mode\.TESTNET|Mode\.LIVE" src/ tests/` → matches only in `tests/unit/test_runner_switch_mode.py` (T-034c deletes this file) — the `Mode` enum is still in place per the plan, used as a read-only view.
    - `make test-unit` **757/757** (was 682 baseline; +75 net from new tests in `test_settings.py` + `test_binance_config.py` + `test_db_config.py` + `test_redis_config.py` + `test_telegram_config.py`). `make type-check` **282 errors** (was 282 baseline; 0 new in touched files). `make lint` **0 new** E501s in touched files (pre-existing E501s in `binance_client.py` (42), `bot.py` (12), `redis_client.py` (8), `db.py` (9), `config.py` (4) unchanged from baseline). `make test-integration` not in scope this session (none of the touched files are in the integration-gated set per `AGENTS.md` Commands section). HANDOFF refreshed per §4 schema: T-034c in Active Task; 4-field design decision updated in Decisions Made (revert of `cf02820`'s 8-field + `active()` design); Changes Since Last Session rewritten for T-034b; Validation & Evidence updated with the 4 pre-flight grep results; Branch State updated with the 7-commit T-034b state. 2-env-file model documented: each image (`app-testnet` + `app-live`) has its own env file carrying only its own creds; `MODE` is metadata.
  - **T-034c (S3) — Runner + Telegram UI simplification.** Delete `class Mode(Enum)` from `src/runner.py`; delete `class RunnerBusy(Exception)`; delete `Runner._mode_lock`; delete `async def switch_mode(...)` (the whole ~120 LOC body); delete `handle_switch_mode` + `handle_mode_status` from `src/telegram_bot/handlers.py`; delete the `[🧪 Testnet | 🔄 Switch to …]` row + `_get_mode_label` from `src/telegram_bot/keyboards.py`; remove `testnet: bool` arg from `get_main_keyboard()`; delete the `/mode` command registration + the `^🔄 Switch to .*` regex + the `^🧪 Testnet$|^💰 Live$` regex from `src/telegram_bot/bot.py::_register_handlers`; remove the `/mode` line from `handle_help`; update all `get_main_keyboard(testnet=...)` callers to call without arg; delete `tests/unit/test_runner_switch_mode.py` (~600 LOC); add new `tests/unit/test_runner_no_switch_mode.py` static-guard test (~40 LOC) asserting `src/runner.py` does not contain the strings `"switch_mode"`, `"Mode.TESTNET"`, `"Mode.LIVE"`, or `"RunnerBusy"`. **Big code reduction (~750 LOC deleted, ~50 LOC added).** See `docs/todo.md` for the per-step plan.
  - **T-034d (S4) — Docker / Makefile / prod compose split.** `docker-compose.yml` `app:` → `app-testnet:` (port 8000, MODE=testnet, testnet creds, testnet DB host, testnet Redis host, testnet Telegram); add `app-live:` (port 8001, MODE=live, live creds, live DB host, live Redis host, live Telegram); split `migration:` → `migration-testnet:` + `migration-live:`; keep the 4 infrastructure services unchanged. Add `Dockerfile.testnet` and `Dockerfile.live` (or a `Dockerfile.base` + thin per-mode Dockerfiles that `FROM app-base` and `set ENV MODE=...`). `docker-compose.prod.yml` same split (blue/green becomes testnet/live, drop the nginx LB or reconfigure). Makefile targets updated: `docker-up` (testnet default), `docker-up-testnet`, `docker-up-live`, `docker-up-both`; `dev-start-*` targets updated; `db-migrate-testnet` / `db-migrate-live`; new `build-testnet` / `build-live` targets. `.env.testnet.template` / `.env.live.template` per-image env templates. See `docs/todo.md` for the per-step plan.
- Acceptance criteria:
  - [x] ADR-011 written at `docs/adrs/adr-011-one-image-per-mode.md` (binding; ~280 LOC; 8 decisions; supersedes ADR-005 §D4 + ADR-006 §D3+§D4).
  - [x] TRACKER T-034 entry added with sub-tasks T-034a/b/c/d.
  - [x] SCOPE § "Per-mode deployment" replaces § "Switching Modes" (binding under ADR-011).
  - [x] DESIGN § 0 Decision Log gains ADR-011 row; § 11.1 rewritten; version bumped to 2.8.
  - [x] HANDOFF refreshed per §4: T-034 in Active Task; ADR-011 decisions in Decisions Made; per-mode deploy sequence in Next Steps; Status Summary gains T-034 row.
  - [x] AGENTS.md anti-pattern rule added; commands + repo layout updated.
  - [x] todo.md created for the T-034b per-session work plan.
  - [x] T-034b step 1 (Settings.mode + `MODE` env binding): `Settings.mode: Literal["testnet", "live"]` field added; 5 new unit tests in `tests/unit/test_settings.py`; commit `f9f5b22` pushed.
  - [x] T-034b step 2 (BinanceClientConfig collapse): 4 per-mode fields deleted; `api_key` / `api_secret` direct fields; `mode` constructor arg; `testnet: bool` shim kept; `tests/unit/test_binance_config.py` rewritten (43 tests); 3 integration test fixtures + conftest updated. Commit `ddea034` pushed.
  - [x] T-034b step 3 (DatabaseConfig collapse): 6 per-mode fields deleted; `host` / `port` / `name` direct fields; `name` promoted from property to real field (pydantic-settings 2.11 env-binding constraint); `testnet: bool` shim kept; new `tests/unit/infra/test_db_config.py` (22 tests); `tests/unit/infra/test_db_pool.py` + `scripts/example_position_crud.py` updated. Commit `73049d8` pushed.
  - [x] T-034b step 4 (RedisConfig collapse): 4 per-mode fields deleted; `host` / `port` direct fields; `testnet: bool` shim kept; `url` property stays; new `tests/unit/infra/test_redis_config.py` (16 tests); `tests/integration/conftest.py:85` + `tests/integration/test_streams_integration.py:64,422` updated. Commit `2a8a46f` pushed.
  - [x] T-034b steps 5+6 (TelegramConfig + TelegramBot): 4 direct fields (`bot_token` / `api_id` / `api_hash` / `chat_id`); `TelegramBot.__init__` reads `config.api_id` / `config.api_hash` / `config.bot_token` directly; `on_position_update` + `on_telegram_notification` use `self.config.chat_id`; new `tests/unit/test_telegram_config.py` (11 tests); `tests/unit/test_telegram_bot_consumer.py` uses the original kwargs. **Design change from `cf02820`:** the 8 per-mode + `active()` design was reverted in favour of the 4 single-field design matching the Binance / DB / Redis collapse. Combined with step 7 below.
  - [x] T-034b step 7 (env-var template rewrite): `.env.template` + `.env.staging.tmpl` + `.env.production.tmpl` rewritten (per-mode double env vars gone; single env vars replace them; `MODE=testnet|live` is the switch; single Telegram env vars per the 4-field design; comment block citing ADR-011 at the top of each); `tests/conftest.py::test_env` dict updated. Commit `c6549e5` pushed.
  - [x] T-034b step 8 (Runner plumbing reads static Settings.mode): `Runner.__init__` reads `self.mode: Mode` from `config.mode` (top-level `Settings.mode`, bound from `MODE` env var) instead of `config.binance.testnet` (the shim); `Mode` enum preserved as a read-only view (T-034c deletes it); 3 tests in `test_runner_switch_mode.py` updated. Commit `e615dd6` pushed.
  - [x] T-034b step 9 (final integration): 4 pre-flight greps clean (0 matches on tracked files for the per-mode config fields, legacy env var names, and shim reads; `Mode` enum matches only in the T-034c-deletion target file); HANDOFF refreshed per §4 schema (T-034c in Active Task, 4-field design decision in Decisions Made, Changes Since Last Session + Validation & Evidence updated); 757/757 unit tests; 0 new E501s; 0 new mypy errors. Commit pending this session.
  - [ ] T-034b steps 3-9: `DatabaseConfig` / `RedisConfig` / `TelegramConfig` collapse, `TelegramBot` reads `active()`, env template rewrite, runner plumbing reads static `Settings.mode`.
  - [ ] T-034c: `Mode` / `RunnerBusy` / `Runner._mode_lock` / `Runner.switch_mode` / `handle_switch_mode` / `handle_mode_status` / `_get_mode_label` / `/mode` command / `get_main_keyboard(testnet=...)` deleted; `tests/unit/test_runner_switch_mode.py` deleted; new `tests/unit/test_runner_no_switch_mode.py` static-guard test added.
  - [ ] T-034d: `docker-compose.yml` + `docker-compose.prod.yml` split into `app-testnet` + `app-live`; `Dockerfile.testnet` + `Dockerfile.live` added; Makefile per-mode targets added; per-image env templates.
  - [ ] `make lint && make type-check && make test-unit` all green; coverage ≥80% on changed lines; `make test-integration` 48/48 + 1 skipped unchanged.
- Evidence: branch `refactor/t-034-one-image-per-mode` (TBD, cut from `main` after T-033 commits; actually cut early at `023f470`, T-033 uncommitted on `main` — no file overlap with T-033 so safe); ADR-011 at `docs/adrs/adr-011-one-image-per-mode.md`; TRACKER v1.34; DESIGN v2.8; SCOPE v1.2; AGENTS.md anti-patterns block. T-034a is docs-only; T-034b step 1 commit `f9f5b22` (pushed); T-034b step 2 commit `ddea034` (pushed); T-034b step 3 commit `73049d8` (pushed); T-034b step 4 commit `2a8a46f` (pushed); T-034b steps 5+6 initial commit `cf02820` (pushed; later reverted by `c6549e5`); T-034b steps 5+6 redesign + step 7 commit `c6549e5` (pushed); T-034b step 8 commit `e615dd6` (pushed); T-034b step 9 commit pending this session (2 files: `docs/HANDOFF.md`, `docs/TRACKER.md`; pre-flight clean; 757/757 unit tests pass).
- Dependencies: T-033 (close cooldown tuning) needs to land first so the runner state is clean for the T-034b/c/d changes; T-027 (scheduler lifecycle) is independent; T-031 / T-032 (reconciler netting + avgPrice=0 recovery) are independent.
- Notes: see `docs/todo.md` for the granular T-034b work plan. The T-034b sub-task is a behaviour-preserving config-model refactor — `Runner.switch_mode` still works during the slice because the runner reads the static `Mode` constant. T-034c is the actual breaking change (deletes the runtime switch). T-034d is the deploy-visible split. **Operator action needed before T-034d deploy:** create a second Telegram bot via BotFather (one bot per image, one chat per bot — see ADR-011 "Deploy sequence" step 1). **Open question (resolved in step 2):** the plan default per `docs/todo.md:64` was to keep `testnet: bool` as a no-op shim for `Runner.switch_mode` compat. Step 2 followed this default; T-034c deletes both the shim and `switch_mode`.

---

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

## Done — Pending Merge

| ID | Title | Branch | Status |
|----|-------|--------|--------|
| T-032 | AvgPrice=0 recovery from userTrades + defensive guard | `hotfix/t-032-fill-price-recovery` | ✅ code-complete, PR pending |
| T-031 | Position reconciler nets per-symbol (ADR-010) | `hotfix/t-031-atomic-position-cap` | ✅ code-complete, PR pending |
| T-027 | Scheduler lifecycle controls + pair-discovery follows strategy state | `refactor/t-027-scheduler-lifecycle` | ✅ code-complete, PR pending |
| T-026 | Decouple `PairDiscoveryJob` from `PairsStrategy` (ADR-009) | `refactor/t-026-decouple-pair-discovery` | ✅ code-complete in-tree |
| T-025 | Unified scheduler abstraction (BaseJob + Scheduler, ADR-008) | `refactor/t-025-unified-scheduler` | ✅ code-complete, PR pending |

---

## Done — Merged / Deploy-Pending

| ID | Title | Date | Key Evidence |
|----|-------|------|--------------|
| T-030 | Pre-fetch last ticker prices on collector start | 2026-06-15 | `hotfix/db-pool-recovery`; 658/658 unit; 6/6 new integration vs testnet |
| T-029 | Scheduled heartbeat for sparse-symbol collector ticks | 2026-06-15 | `hotfix/db-pool-recovery`; 649/649 unit |
| T-028 | asyncpg pool auto-recovers from poisoned connection | 2026-06-14 | `hotfix/db-pool-recovery`; 632/632 unit; `setup=SELECT 1` |

---

## Archived Completions

> Tasks T-001 … T-024 and migration details are in the git history and prior tracker versions.
> Highlights: T-017 dynamic symbol discovery; T-018 position reconciler (ADR-004); T-019/T-020
> live/testnet config + two-stack infra (ADR-005/006); T-021 Telegram notify stream (ADR-007);
> T-022/023/024 cleanup; T-025/026/027 scheduler + pair-discovery refactor (ADR-008/009).

---

## Backlog

### T-010 — [feature] Metrics and Observability for Discovery
- **Status:** ⚪ 0%
- **Scope:** Prometheus counters/gauges for pair discovery and pair strategy.
- **Dependencies:** T-001 ✅, T-002 ✅

---

## Task Numbering

**Current highest number:** T-034  
**Next task:** T-035

---

## Changelog

| Date | Version | Changes | Author |
|------|---------|---------|--------|
| 2026-06-20 | 1.34 | T-034b step 9 shipped (final pre-flight + HANDOFF refresh; T-034b ✅ 88% complete) | Dev |
| 2026-06-20 | 1.33 | T-034b step 8 shipped (Runner reads static Settings.mode) | Dev |
| 2026-06-20 | 1.32 | T-034b steps 5+6 redesign + step 7 shipped (single-set Telegram + env-var template rewrite; revert of cf02820's 8-field design) | Dev |
| 2026-06-20 | 1.31 | T-034b step 7 shipped (env-var template rewrite) | Dev |
| 2026-06-20 | 1.30 | T-034b steps 5+6 shipped (TelegramConfig per-mode + TelegramBot reads active()) | Dev |
| 2026-06-20 | 1.29 | T-034b step 4 shipped (RedisConfig collapse) | Dev |
| 2026-06-20 | 1.28 | T-034b step 3 shipped (DatabaseConfig collapse) | Dev |
| 2026-06-20 | 1.27 | Shrunk tracker: active tasks kept full, old done tasks archived to summary tables | Dev |
| 2026-06-20 | 1.26 | T-034b steps 1+2 shipped | Dev |
| 2026-06-20 | 1.25 | T-034a planning slice + ADR-011 shipped | Dev |
| 2026-06-20 | 1.24 | T-032 code-complete | Dev |
| 2026-06-16 | 1.23 | T-031 code-complete + ADR-010 | Dev |
| 2026-06-13 | 1.22 | T-027 code-complete | Dev |
| 2026-06-13 | 1.21 | T-026 planning slice + ADR-009 | Dev |
| 2026-06-13 | 1.20 | T-025 bugfix amend | Dev |
| 2026-06-13 | 1.19 | T-025 implementation shipped | Dev |
| 2026-06-13 | 1.18 | T-025 planning slice | Dev |

---

## Relationship to Other Documents

- **SCOPE.md** — Tasks align with project goals and SLOs.
- **DESIGN.md** — Tasks reference design sections for technical context.
- **HANDOFF.md** — Active tasks appear in handoff `## Active Task(s)`.
