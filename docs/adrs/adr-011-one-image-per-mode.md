# ADR-011: One Image Per Mode — Static Mode Binding at Build Time, No Runtime Switch

| Field | Value |
|---|---|
| **Status** | Superseded by [ADR-012](adr-012-one-image-two-env-files.md) |
| **Date** | 2026-06-20 |
| **Author** | Ivan Hahanov |
| **Supersedes** | ADR-005 § Decision 4 (locked + idempotent `Runner.switch_mode`); ADR-006 § Decision 3 (`Runner.switch_mode` flips host/port via `testnet: bool` flag) and § Decision 4 (default mode is testnet when `BINANCE_TESTNET` is unset) |
| **Superseded by** | [ADR-012](adr-012-one-image-two-env-files.md) (one image, two env files; supersedes § D1 only — D2-D8 + ADR-006 § D1 topology are preserved) |

> **Note:** ADR-012 (this supersession) supersedes § D1 only — the two-image model. § D2 (no runtime mode switch), § D3 (single-set Binance creds), § D4 (single-set DB / Redis), § D5 (single-set Telegram), § D6 + D7 (Telegram UI cleanup), and § D8 (anti-pattern rule) remain binding. The D1 decision text below is left immutable per methodology §14 — the historical record of the original two-image decision is preserved for any future audit that needs to reconstruct the design history.

---

## Context

The current architecture is a single `trading_app` Docker image whose mode (testnet or live) is selected at runtime through two coordinated mechanisms:

1. The `BINANCE_TESTNET=true|false` environment variable selects which credential set the `BinanceClient` uses (`testnet_api_key` / `testnet_api_secret` vs `live_api_key` / `live_api_secret`).
2. The `Runner.switch_mode(testnet: bool)` method flips a `testnet: bool` flag on `DatabaseConfig` and `RedisConfig`; the derived `host` / `port` / `name` / `url` `@property` views on those configs then resolve to either the testnet or live container (ADR-006 § D1 topology).

The operator flips modes through the Telegram `/mode` command or the "🔄 Switch to …" persistent button, which calls `handle_switch_mode` → `Runner.switch_mode`. The runner is `asyncio.Lock`-guarded; a different-value concurrent call raises `RunnerBusy`. After T-019 (config unification) and T-020 (per-stack topology) the switch is race-free and the per-mode blast radius is bounded, but the model has accumulated three operator-visible problems that the 2026-06-20 planning audit surfaced.

### Problem 1 — accidental mode flips in production

The runtime switch is a power tool that is too easy to trigger. A single Telegram tap (or an `/mode` command from a misconfigured alerting integration) re-points the running process at the other exchange. If positions are open the switch is refused (the `position_manager.get_all_active_positions()` guard at `src/runner.py:603-609`), but if the operator has just closed everything, a single fat-finger flip routes the process to a different exchange with different credentials, different DB, different Redis, different audit trail, and a different Telegram bot for the next batch of alerts. The lock + idempotency + connect-verify mitigations (T-019d, T-020c) reduce the race window and the partial-failure risk; they do not reduce the blast radius of a malicious or accidental flip.

### Problem 2 — two Telegram bots, one chat

The operator wants **two** Telegram bots — one for the testnet deployment, one for the live deployment — each with its own bot token, API id/hash, and chat id. Today there is one `TelegramConfig` with `bot_token` / `api_id` / `api_hash` / `chat_id` (env_prefix `TELEGRAM_`). Both images would share the same bot in a single-image world; switching modes mid-flight would re-target the alerts at the same chat, mixing testnet and live alerts in the operator's view. There is no clean way to give each image its own bot while keeping a runtime switch — the switch would have to mutate the `pyrogram.Client` mid-flight, which is not a supported operation. `pyrogram.Client` cannot be re-targeted after construction; switching bots would require a `teardown` + `start` cycle on the bot, which is not implemented today and is fragile if added.

### Problem 3 — the runtime switch was a workaround for single-image limits

The original 2026-06-12 audit (T-019 + T-020) introduced the per-mode host/port pair (ADR-006) and the locked + idempotent `Runner.switch_mode` (ADR-005 § D4) precisely because the project shipped a single image. The constraints that motivated them (no container orchestration, no multi-stage compose, no per-mode deploy pipeline) have changed: the project's deploy surface has matured to the point where two images are operationally trivial. The switch is no longer paying for its complexity — the code surface it owns (`Mode` enum, `_mode_lock`, `RunnerBusy`, `switch_mode`, the Telegram UI) is now larger than the deploy-surface change required to delete it.

---

## Decision

### D1. Two app images, statically configured for one mode each

The local `docker-compose.yml` defines two app services — `app-testnet` and `app-live` — each built from a separate Dockerfile that bakes the mode in as a build-time / start-time environment variable:

| Image | Service | Container name | Host port | Mode | Telegram bot |
|---|---|---|---|---|---|
| `trading-engine:testnet-<sha>` | `app-testnet` | `trading_app_testnet` | `8000` | testnet | testnet bot |
| `trading-engine:live-<sha>` | `app-live` | `trading_app_live` | `8001` | live | live bot |

The image is the identity. An operator reading `docker ps` sees which mode each container is configured for; an operator reading `docker inspect trading_app_live` sees `Env.MODE=live` in the image metadata; an operator who has only the testnet image cannot accidentally start a live container.

The `MODE=testnet|live` env var is the single switch. It is read once at process start (`Settings.__init__`) and never mutated. The runner has no internal "current mode" property because there is no mode flip to track. Default is `testnet` when `MODE` is unset, preserving ADR-006 § D4's safe-local-default principle as a build-time default rather than a runtime flag.

### D2. The runtime mode switch is deleted outright

The following are deleted:
- `src/runner.py::Mode` enum and the `Mode.from_testnet` / `Mode.testnet` / `Mode.db_suffix` accessors.
- `src/runner.py::RunnerBusy` exception.
- `src/runner.py::Runner._mode_lock` and the `Runner._mode_lock.locked()` / `async with` blocks.
- `src/runner.py::Runner.switch_mode(testnet: bool) -> bool` method (the whole ~120 LOC body, `src/runner.py:573-696`).
- `src/telegram_bot/handlers.py::handle_switch_mode` and `handle_mode_status`.
- `src/telegram_bot/handlers.py::handle_help`'s `/mode` line.
- `src/telegram_bot/keyboards.py::_get_mode_label` and the mode indicator row in `get_main_keyboard`.
- `src/telegram_bot/bot.py` registrations for `filters.command("mode")` and the `^🔄 Switch to .*` and `^🧪 Testnet$|^💰 Live$` regex handlers.
- `tests/unit/test_runner_switch_mode.py` (~600 LOC) — the testnet/live switch coverage is no longer required.

The "switch" workflow becomes: stop the container for the old mode, build the new image, start the new container. The operator may have both running simultaneously for cross-validation; the cross-mode flip is a `docker compose restart`, not an in-process state mutation.

A static-guard test (`tests/unit/test_runner_no_switch_mode.py`, added in T-034c) asserts that `src/runner.py` does not contain the strings `"switch_mode"`, `"Mode.TESTNET"`, `"Mode.LIVE"`, or `"RunnerBusy"`. Re-introducing them requires either deleting the test (caught by code review) or superseding ADR-011 with a new ADR (per methodology §14).

### D3. Per-mode `BinanceClientConfig` is one credential set, not a pair

`BinanceClientConfig` collapses to a single set of credential fields: `api_key` / `api_secret` (no longer derived `@property` views; direct fields). The `testnet_api_key` / `testnet_api_secret` / `live_api_key` / `live_api_secret` fields are deleted from the config schema.

The active credential set is bound from env at process start:
- `BINANCE_API_KEY` / `BINANCE_API_SECRET` (the canonical names; `env_prefix = "binance_"`).
- The previous T-019e names (`BINANCE_TESTNET_API_KEY` / `BINANCE_LIVE_API_KEY` / etc.) are no longer recognised — clean break, consistent with the T-019e design intent that the old names be removed on the next major config refresh.

The `BinanceClient` no longer carries a `testnet: bool` flag; the WS URL builder reads the mode from `Settings.binance` (or from a sibling mode-singleton). The `testnet=False` kwarg that is currently threaded through `BinanceClient.__init__` is removed; the construction site is `BinanceClient(self.config.binance)` and the WS URL is `BinanceClientConfig.ws_url` (a new property that returns `wss://testnet.binancefuture.com/ws/...` or `wss://fstream.binance.com/ws/...` based on the static `Settings.mode`).

### D4. Per-mode `DatabaseConfig` and `RedisConfig` are one host/port, not a pair

`DatabaseConfig` collapses to a single `host` / `port` / `name` set. The `testnet_host` / `testnet_port` / `testnet_db_name` / `live_host` / `live_port` / `live_db_name` / `testnet: bool` fields are deleted. Env binding: `DATABASE_HOST` / `DATABASE_PORT` / `DATABASE_NAME` (no `__TESTNET` / `__LIVE` suffix).

`RedisConfig` collapses to a single `host` / `port` set. The `testnet_host` / `testnet_port` / `live_host` / `live_port` / `testnet: bool` fields are deleted. Env binding: `REDIS_HOST` / `REDIS_PORT`.

The `url` property on each config stays (formats the asyncpg / redis URL with the password; cheap to keep and used by tests).

The two-stack **topology** from ADR-006 § D1 is preserved — `timescaledb-testnet` + `redis-testnet` and `timescaledb-live` + `redis-live` remain four separate Docker services. The change is only that each app image points at *one* of those stacks rather than carrying a flag that selects at runtime.

### D5. Per-mode Telegram config: `TELEGRAM_TESTNET_*` + `TELEGRAM_LIVE_*`

`TelegramConfig` (`src/utils/config.py`) gains two parallel credential sets:
- `testnet_bot_token`, `testnet_api_id`, `testnet_api_hash`, `testnet_chat_id`.
- `live_bot_token`, `live_api_id`, `live_api_hash`, `live_chat_id`.

A new `mode: Literal["testnet", "live"]` field binds from the `MODE` env var (default `"testnet"` per ADR-006 § D4's safe-local-default principle, now expressed at build time).

A new `TelegramConfig.active() -> ActiveTelegramCreds` (a small named tuple / `BaseModel` with `bot_token`, `api_id`, `api_hash`, `chat_id`) returns the 4-tuple for the active mode. The `TelegramBot` constructor reads `config.active()` and passes the result to `pyrogram.Client(...)` and to `send_message(chat_id=...)`.

The two Telegram bots are independent. Each image registers its own bot with BotFather; each image's `TelegramConfig` carries only its own bot's token. There is no shared chat; testnet alerts and live alerts do not mix. The existing `TelegramConfig.bot_token` / `api_id` / `api_hash` / `chat_id` fields are removed (clean break, mirroring D3).

### D6. Telegram UI removes the mode indicator and the switch button

The persistent reply keyboard (`get_main_keyboard()` in `src/telegram_bot/keyboards.py`) becomes mode-agnostic. The `testnet: bool` argument is removed from the function signature. The `[🧪 Testnet | 🔄 Switch to …]` row is removed entirely.

The keyboard becomes (for both images):
```
[📊 Positions, 📋 Strategies]
[🔍 Discover Pairs, 📈 Statistics]
[📡 Status, ▶️ Start All]
[⏸️ Pause All, ❌ Close All]
[❓ Help]
```

`/mode` is no longer a recognised command. The mode indicator button (`🧪 Testnet` / `💰 Live` in the keyboard, which was a no-op status read) is removed.

### D7. Help text removes the `/mode` line

`handle_help` in `src/telegram_bot/handlers.py` drops the `"/mode - Switch between testnet and live trading\n"` line from `help_text`. No replacement — the new model has no equivalent command. The `handle_help` block's other lines are unchanged.

### D8. No new anti-pattern rule needed beyond what exists

The whole point of the two-image model is to make the runtime switch structurally hard to re-introduce. The static-guard test (D2) catches accidental re-import. The `AGENTS.md` anti-patterns block gains one new rule: *"Bypassing the two-image model by re-introducing `Runner.switch_mode` or a runtime mode flag requires a new ADR that supersedes ADR-011."* (Added in T-034a.)

---

## Consequence roll-up

| Today | After ADR-011 |
|---|---|
| 1 `trading_app` image, env-driven, runtime switch | 2 images (`trading-app-testnet`, `trading-app-live`), static config per image |
| `Runner.switch_mode(testnet: bool) -> bool` | Deleted |
| `Mode.TESTNET` / `Mode.LIVE`, `Mode.from_testnet`, `Mode.testnet`, `Mode.db_suffix` | Deleted (enum file removed) |
| `Runner._mode_lock: asyncio.Lock` | Deleted |
| `RunnerBusy(Exception)` | Deleted |
| `BINANCE_TESTNET=true\|false` env (selects credential set at runtime) | Replaced by `MODE=testnet\|live` at process start; the *selected* credential set is what binds |
| `BINANCE_TESTNET_API_KEY` / `BINANCE_LIVE_API_KEY` etc. (always loaded, one is used) | Single set: `BINANCE_API_KEY` / `BINANCE_API_SECRET` |
| `DATABASE__TESTNET_HOST` / `DATABASE__LIVE_HOST` envs | Single `DATABASE_HOST` env |
| `REDIS__TESTNET_HOST` / `REDIS__LIVE_HOST` envs | Single `REDIS_HOST` env |
| `Settings.binance.testnet: bool` flag (flipped at runtime) | Removed |
| `Settings.database.testnet: bool` flag | Removed |
| `Settings.redis.testnet: bool` flag | Removed |
| `DatabaseConfig.host` / `port` / `name` as derived `@property` views | `host` / `port` direct fields; `name` / `url` stay as derived views (cheap) |
| `RedisConfig.host` / `port` / `url` | Same — `host` / `port` direct; `url` derived |
| `get_main_keyboard(testnet: bool)` | `get_main_keyboard()` — no arg; mode-agnostic |
| `/mode` command | Deleted |
| `handle_switch_mode` handler | Deleted |
| `handle_mode_status` handler | Deleted |
| `_get_mode_label(testnet: bool)` | Deleted |
| `Settings.telegram.bot_token` etc. (one set) | `Settings.telegram.testnet_bot_token` / `live_bot_token` (two sets); the `TelegramBot` constructor reads `config.active()` |
| 1 Telegram bot in 1 chat | 2 Telegram bots in 2 chats |

---

## Why this is in scope

ADR-005 and ADR-006 were accepted in 2026-06-12 (T-019, T-020) to fix four independent defects in the original single-image design (SCOPE § "Switching Modes"). Two of those defects — the lockstep mutation risk and the per-container blast radius — are still real and are addressed by the per-mode topology (ADR-006 § D1) and the config unification (ADR-005 § D1, § D2, § D3), which are *preserved* by ADR-011. The other two — the lockstep runtime mutation (ADR-005 § D4) and the host/port flag flip (ADR-006 § D3) — were operational mitigations *for* the single-image model. With the project moving to a two-image model, those mitigations are no longer needed and become the source of operator-visible risk (problems 1 and 2 in Context).

The change is also strictly cheaper than the runtime switch: ~750 LOC of code deleted (Mode, RunnerBusy, switch_mode body, the test file, the Telegram UI), ~280 LOC of docker / config / docs added. The net diff is a smaller, simpler code surface.

---

## What supersedes what (precise)

ADR-005 § Decision 4 (locked + idempotent `switch_mode` + `RunnerBusy` + `runner.mode` enum property) is **superseded** by ADR-011 D2. The remainder of ADR-005 (D1: collapse `Settings.binance` + `Settings.binance_rest`; D2: `BINANCE_<FIELD>` env-var convention; D3: placeholder guard) is **preserved** and continues to bind. The T-019e env-var convention (`BINANCE_TESTNET_API_KEY` shape) is replaced by the simpler `BINANCE_API_KEY` shape in T-034b; this is a clean break, not a back-compat alias.

ADR-006 § Decision 1 (two-stack topology) is **preserved** unchanged. ADR-006 § Decision 2 (per-mode host/port pair on configs) is **preserved in spirit but amended in shape** by ADR-011 D4: the per-mode pair on `DatabaseConfig` and `RedisConfig` is collapsed to a single direct field; the topology itself (four Docker services) stays. ADR-006 § Decision 3 (runner flips the `testnet: bool` flag) and § Decision 4 (default mode is testnet) are **superseded** by ADR-011 D1 / D4 — the topology stays, the runtime flip is gone, the testnet default moves from a runtime flag to a build-time `MODE` env var.

ADR-007 (Telegram `telegram:notify` stream) is **preserved unchanged**. The two bots consume the same stream shape; only the receiving bot identity differs.

ADR-008 / ADR-009 (scheduler / pair discovery) are **preserved unchanged**. They do not reference mode.

ADR-010 (reconciler netting) is **preserved unchanged**. It does not reference mode.

---

## Alternatives considered

### Keep the runtime switch, add a second Telegram bot to the `Mode` enum
- Pro: smaller change (the `Mode` enum grows a `telegram_token` / `telegram_chat_id` field; `switch_mode` re-creates the `pyrogram.Client`).
- Con: re-creating a `pyrogram.Client` mid-process is not a supported operation; we would have to teardown and rebuild the `TelegramBot` instance on every switch. This adds more code than it saves and the failure modes (in-flight `send_message` calls dropped; stream consumer rebound mid-tick) are operator-visible. Rejected.

### One image, two compose files (compose-testnet.yml + compose-live.yml)
- Pro: the docker surface is unchanged.
- Con: doesn't solve Problem 1 (the runtime switch is still in the code; one bot token still shared). The two-compose-files approach is a stop-gap; the operator explicitly asked for two images. Rejected.

### One image, runtime mode read from a config file (no env, no `switch_mode`)
- Pro: removes the in-process switch.
- Con: requires the operator to mount a different config file for testnet vs live, which is the same problem as env vars with extra steps. The image-vs-image distinction is the right one. Rejected.

### Cloud-managed per-mode (RDS / ElastiCache) instead of local docker-compose
- Pro: production-grade.
- Con: out of scope for this change; the project's local docker-compose is the deploy target. Re-introducing this consideration is a future ADR. Rejected for now.

### Keep the `testnet_*` / `live_*` credential pairs, with the unused set ignored
- Pro: back-compat with existing `.env` files; no operator action on existing `.env` beyond setting `MODE`.
- Con: the four fields in `BinanceClientConfig` exist for no reason; the dead set confuses readers; a future contributor could plausibly wire the unused set back into the path.
- The plan default in T-034b is to **delete the four fields** (clean break, D3). The implementation slice can choose to keep the fields as a back-compat shim if the operator has operators in the field who can't update their `.env` files on the same day. The ADR is silent on which; either satisfies the "no runtime switch" invariant.

---

## Deploy sequence (operator-visible, binding for T-034d)

1. **Pre-deploy (operator).** Create the second Telegram bot via BotFather. Record the testnet and live bot tokens, API IDs/hashes, and chat IDs. **Do not** rotate the existing live bot — the live image will keep using the same token; the new live bot identity is a separate concern (or, if the operator prefers, the same BotFather bot can be re-used across images since the `TELEGRAM_TESTNET_*` and `TELEGRAM_LIVE_*` env vars are independent — but in practice the operator wants two separate bots so testnet and live alerts do not interleave in the same chat).
2. **Pre-deploy (operator).** Confirm no open live positions (or accept that the live container will go down briefly during the image swap; positions live in the DB, the image restart just reconnects to the same positions).
3. **Branch + PR.** `refactor/t-034-one-image-per-mode` is cut from `origin/main` at current HEAD after T-033 lands. Conventional commits, atomic per sub-task. PR is reviewed per methodology §10.
4. **Build images.** `make build-testnet` and `make build-live` produce two local images: `trading-engine:testnet-<sha>` and `trading-engine:live-<sha>`. Push to the registry.
5. **Testnet deploy.** `make docker-up-testnet` brings up `timescaledb-testnet`, `redis-testnet`, `migration-testnet`, `app-testnet`. Verify: `curl http://localhost:8000/health` returns 200, the testnet Telegram bot responds to `/ping`. The testnet DB data is unchanged (the container is the same as before, just with a different image name and a different `/mode` button — which is now absent).
6. **Live deploy.** `make docker-up-live` brings up `timescaledb-live`, `redis-live`, `migration-live`, `app-live`. Verify: `curl http://localhost:8001/health` returns 200, the live Telegram bot responds to `/ping`. The live DB data is unchanged.
7. **Cutover the old `trading_app` container.** `docker stop trading_app && docker rm trading_app`. The single-app mode is retired.
8. **Runbook update.** Update the operator runbook (HANDOFF "Operational Runbook" section) to reflect the new two-container ops model: `docker logs trading_app_testnet` for testnet, `docker logs trading_app_live` for live, separate restart policies (`unless-stopped` for testnet, `always` for live), separate Telegram chats.

### Rollback
- If the new `app-testnet` image fails on deploy: re-tag the previous `trading-engine:main-<sha>` as `trading-engine:testnet-<sha>` and re-deploy with the old `Dockerfile`. The infra (`timescaledb-testnet`, `redis-testnet`) is untouched.
- If the new `app-live` image fails on deploy: **the live container goes back to the previous image** (re-tag + redeploy with old Dockerfile pointing at the live stack). The live DB is untouched throughout.

---

## Open question (deferred to T-034b)

The plan default is to **delete** the per-mode `testnet_*` / `live_*` credential pairs in `BinanceClientConfig` (D3). An alternative is to **keep** them (for back-compat with existing `.env` files) and have the active image ignore the inactive set. The implementation slice T-034b will surface this choice to the operator; the ADR is silent on it (either satisfies the "no runtime switch" invariant).
