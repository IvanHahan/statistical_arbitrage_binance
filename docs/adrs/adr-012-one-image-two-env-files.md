# ADR-012: One Image, Two Env Files — Compose-Time Mode Selection

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-20 |
| **Author** | Ivan Hahanov |
| **Supersedes** | ADR-011 § Decision 1 (two distinct images built from two separate Dockerfiles; "image is the identity") |
| **Superseded by** | — |

---

## Context

ADR-011 § D1 (accepted 2026-06-20) records the two-image model: the local `docker-compose.yml` defines two app services — `app-testnet` and `app-live` — each built from a separate Dockerfile that bakes the mode in as a build-time env var. The "image is the identity" principle: an operator who has only the testnet image cannot accidentally start a live container; `docker inspect trading_app_live` shows `Env.MODE=live` in the image metadata; `docker images` shows two distinct artifacts (`trading-engine:testnet-<sha>` and `trading-engine:live-<sha>`).

The 2026-06-20 implementation audit (T-034d planning) surfaced that this principle is **over-claimed for this project**: the two `trading-engine:*` images are byte-identical except for the `MODE` env var. The image carries no per-mode code, no per-mode dependencies, no per-mode config baked in. The "you cannot accidentally start a live container from the testnet image" claim is technically true but operationally a non-issue — the operator who is about to start a live container has to (a) pick the right env file (`.env.live` vs `.env.testnet`) and (b) pick the right compose profile. Picking the wrong image is one more thing to go wrong, but the failure mode (start live from testnet image) requires the operator to actively choose the wrong image *and* the wrong env file.

The simpler model is well-known: one image, two env files, compose-time selection. The `MODE=testnet|live` env var lives in the env file, not the image. `app-testnet` and `app-live` services in `docker-compose.yml` use `env_file: .env.testnet` and `env_file: .env.live` respectively, pointing at the same image tag. The trade-off is the "image is the identity" property is weakened — the env file becomes the identity, not the image — but for a project where the only thing that differs is `MODE`, the simpler model is strictly better.

### What is preserved from ADR-011

- D2 (no runtime mode switch): `Mode` enum / `RunnerBusy` / `_mode_lock` / `switch_mode` are deleted in T-034c. The static-guard test enforces the invariant. **Preserved unchanged.**
- D3 (per-mode `BinanceClientConfig` is one credential set): single `api_key` / `api_secret` field. **Preserved unchanged.**
- D4 (per-mode `DatabaseConfig` / `RedisConfig` is one host/port): single `host` / `port` / `name` fields. **Preserved unchanged.**
- D5 (per-mode `TelegramConfig` is one set per image): single `bot_token` / `api_id` / `api_hash` / `chat_id` fields, bound from the env file's `TELEGRAM_BOT_TOKEN` etc. **Preserved unchanged** (the `cf02820` 8 per-mode + `active()` design was already reverted in `c6549e5` to a 4 single-set design).
- D6 + D7 (Telegram UI drops mode indicator + switch button; `/mode` removed). **Preserved unchanged.**
- D8 (AGENTS.md anti-pattern rule). **Preserved and updated** to reference this ADR-012 instead of ADR-011 D1.
- ADR-006 § D1 (two-stack topology: 4 separate infra services). **Preserved unchanged.**

### What changes

- D1 ("two images, two Dockerfiles"): the two `app-*` services use the **same** image (`trading-engine:latest` or any tag), each with its own `env_file:` + `MODE` from the env file.
- The `Dockerfile` is **unchanged**. No `Dockerfile.testnet` or `Dockerfile.live`. The build target is a single `trading-engine:<sha>` artifact.
- The Makefile drops `make build-testnet` and `make build-live`; one `make build` produces the single image.
- The two `app-*` services differ only in `env_file:` and `ports:`. The per-mode DB / Redis / Telegram creds live in the env file, not in the compose `environment:` block.

---

## Decision

### D1. One image, two env files; compose-time mode selection

The local `docker-compose.yml` defines two app services — `app-testnet` and `app-live` — both using the same `trading-engine` image, each pointing at a different env file:

| Service | Image | Port | env_file | MODE |
|---|---|---|---|---|
| `app-testnet` | `trading-engine:latest` (or `<sha>`) | `8000` | `.env.testnet` | `testnet` |
| `app-live` | `trading-engine:latest` (same image) | `8001` | `.env.live` | `live` |

The `MODE` env var lives in the env file (not the image). The `app-testnet` service's `env_file: - .env.testnet` carries `MODE=testnet` + testnet creds + `DATABASE_HOST=timescaledb-testnet` + `REDIS_HOST=redis-testnet` + testnet Telegram creds. The `app-live` service's `env_file: - .env.live` carries `MODE=live` + live creds + `DATABASE_HOST=timescaledb-live` + `REDIS_HOST=redis-live` + live Telegram creds.

Both services run the same image artifact. The only differences are at runtime: env vars, port mapping, container name, network aliases.

The `app-*` service's `environment:` block (in compose) carries only the truly shared config (e.g. `LOG_LEVEL=INFO`, `PROMETHEUS_ENABLED=true`). The per-mode config (which DB / Redis / Telegram / Binance) lives in the env file.

The `app-testnet` and `app-live` containers share no DB cluster, no Redis process, no credentials, no Telegram bot, no chat. Testnet alerts and live alerts never interleave. The `env_file:` is the only thing that differs.

### D2. The `Dockerfile` is unchanged; no per-mode Dockerfiles

The single `Dockerfile` (at the repo root) is the build target. It produces the `trading-engine:<sha>` image. No `Dockerfile.testnet`, no `Dockerfile.live`, no `Dockerfile.base`. The build pipeline is one `docker build -t trading-engine:<sha> .` invocation.

### D3. Per-mode env templates

- `.env.testnet.template` is the per-image env file for the testnet deployment. It carries `MODE=testnet`, testnet Binance creds, `DATABASE_HOST=timescaledb-testnet` (default), testnet Telegram creds.
- `.env.live.template` is the per-image env file for the live deployment. It carries `MODE=live`, live Binance creds, `DATABASE_HOST=timescaledb-live` (default), live Telegram creds.
- The pre-T-034b `.env.template` (single template) is **deleted**; it is superseded by the two per-mode templates. The `.env.staging.tmpl` and `.env.production.tmpl` (already single-set per the T-034b rewrite) are unchanged.

### D4. Makefile

- `make build` produces the single `trading-engine:<sha>` image (replaces `make build-testnet` / `make build-live` from the previous plan).
- `make docker-up` → `make docker-up-testnet` (testnet default, the safe local default per ADR-006 § D4).
- `make docker-up-testnet` brings up `timescaledb-testnet` + `redis-testnet` + `migration-testnet` + `app-testnet`.
- `make docker-up-live` brings up `timescaledb-live` + `redis-live` + `migration-live` + `app-live`.
- `make docker-up-both` brings up both stacks.
- `make db-migrate-testnet` and `make db-migrate-live` (split from the single `make db-migrate` that ran both) — each migrates one DB.

### D5. `migration` service split

The single `migration` service in `docker-compose.yml` is split into `migration-testnet` and `migration-live` (one per mode). Each runs once before its `app-*` service starts, using `service_completed_successfully` to block startup. The `scripts/migrate.py` script already supports single-URL mode (it skips a database whose `ALEMBIC_<MODE>_URL` is unset), so no script change is needed.

### D6. `docker-compose.prod.yml`: blue/green → testnet/live; drop nginx

The `trading-engine-blue` and `trading-engine-green` services (per-mode canary) are replaced by `trading-engine-testnet` and `trading-engine-live` (per-mode deploy). The `nginx` load balancer is dropped — per `AGENTS.md` repo-layout note: "No nginx LB (blue/green canary pattern is less useful when the two images target different exchanges; per-mode canary in CI instead)". The `green` profile and `DEPLOYMENT_COLOR` labels are dropped. The per-mode double env vars (`BINANCE_TESTNET_API_KEY` etc.) are gone; each service uses single env vars from its `env_file:`.

### D7. AGENTS.md anti-pattern rule updates

The existing anti-pattern rule that references ADR-011 D1 (bypassing the two-image model) is updated to reference this ADR-012:

> Bypassing the one-image two-env-files model by re-introducing `Runner.switch_mode` or a runtime mode flag (testnet/live, `Mode.TESTNET` / `Mode.LIVE`, `RunnerBusy`, `Runner._mode_lock`, `/mode` command, `handle_switch_mode` / `handle_mode_status` handlers, `_get_mode_label` keyboard helper, `[🧪 Testnet | 🔄 Switch to …]` keyboard row, per-mode `testnet_*` / `live_*` config pairs on `BinanceClientConfig` / `DatabaseConfig` / `RedisConfig`, per-mode `Dockerfile.testnet` / `Dockerfile.live`, the per-mode `DATABASE__TESTNET_*` / `DATABASE__LIVE_*` / `REDIS__TESTNET_*` / `REDIS__LIVE_*` / `BINANCE_TESTNET_*` / `BINANCE_LIVE_*` env vars, or the per-mode `build-testnet` / `build-live` Makefile targets) is forbidden. The one-image two-env-files model is binding under [ADR-012](docs/adrs/adr-012-one-image-two-env-files.md); the static-guard test `tests/unit/test_runner_no_switch_mode.py` enforces the no-runtime-switch invariant. Re-introducing the runtime mode switch or the per-mode double env vars requires a new ADR that supersedes ADR-011 + ADR-012.

---

## Consequence roll-up

| Today (pre-T-034d) | After ADR-012 + T-034d |
|---|---|
| 1 `trading_app` image, runtime `MODE` switch via `Runner.switch_mode` | 1 `trading-engine` image, env-file-driven `MODE`, no runtime switch |
| `Dockerfile` (single, shared) | Same — unchanged |
| `docker-compose.yml`: single `app:` service with per-mode `DATABASE__*` env block | `app-testnet:` + `app-live:` services, each with `env_file:` + single env vars |
| `docker-compose.yml`: single `migration:` service migrating both DBs | `migration-testnet:` + `migration-live:` services, one per mode |
| `.env.template` (single template) | `.env.testnet.template` + `.env.live.template` (per-image) |
| `make build-testnet` + `make build-live` (per-image build) | `make build` (single image) |
| `docker-compose.prod.yml`: `trading-engine-blue` + `trading-engine-green` + `nginx` LB | `trading-engine-testnet` + `trading-engine-live`, no nginx |
| `trading-engine:testnet-<sha>` + `trading-engine:live-<sha>` images | Single `trading-engine:<sha>` image used by both services |
| Per-mode double env vars (`BINANCE_TESTNET_API_KEY` etc.) in compose | Single env vars (`BINANCE_API_KEY` etc.) per service, from env file |

---

## Alternatives considered

### Keep ADR-011 D1 (two images, separate Dockerfiles)
- Pro: stronger "image is the identity" — `docker images` shows two distinct artifacts; the testnet image cannot start a live container.
- Con: the two images are byte-identical except for `MODE`. The "two images" surface adds complexity (two Dockerfiles, two build targets, two image tags) for no real safety benefit. The operator who is about to start a live container has to pick the right env file anyway; the wrong image is a corner case, not a real failure mode. **Rejected.**

### Multi-stage single Dockerfile (`ARG MODE`, `--target testnet|live`)
- Pro: one Dockerfile, two distinct image artifacts. Slightly less duplication than two separate Dockerfiles.
- Con: still produces two distinct images; the same complexity as the two-image model. Doesn't address the operator's instinct that "one image, two env files is simpler". **Rejected.**

### One image, runtime `MODE` switch (the pre-ADR-011 model)
- Pro: the simplest model — one image, one env file, runtime flag.
- Con: ADR-011 D2 already bound the no-runtime-switch invariant. The whole point of T-034 was to delete the runtime switch. **Rejected.**

### Two env files, two images, but the `MODE` env var is still in the image
- Pro: backwards-compat with the ADR-011 D1 model.
- Con: the operator explicitly asked for "one image, two env files" with `MODE` from the env file. The image is identical, so the model is just "one image". **Rejected.**

---

## What supersedes what (precise)

ADR-011 § Decision 1 (two distinct images built from two separate Dockerfiles; "image is the identity" claim) is **superseded** by this ADR-012 § D1 + D2. The rest of ADR-011 (D2 no-runtime-switch; D3 single-set Binance creds; D4 single-set DB / Redis; D5 single-set Telegram; D6 + D7 Telegram UI cleanup; D8 anti-pattern rule) is **preserved unchanged**. The mechanical edit to ADR-011 (this session) is the Status field only: `Accepted` → `Superseded by ADR-012`. D1's decision text is left immutable per methodology §14 — the historical record of the original two-image decision is preserved for any future audit that needs to reconstruct the design history.

ADR-005 § D1 + D2 + D3 (config unification, env-var convention, placeholder guard) is **preserved unchanged** by ADR-011 and this ADR-012.

ADR-006 § D1 (two-stack topology: 4 separate infra services) is **preserved unchanged** by ADR-011 and this ADR-012. The per-mode `testnet_host` / `live_host` config fields are gone (per ADR-011 D4 + T-034b step 3); the per-image env files now point at the right infra service (`timescaledb-testnet` vs `timescaledb-live`) at compose time.

ADR-007 (Telegram `telegram:notify` stream) is **preserved unchanged**. The two bots consume the same stream shape; only the receiving bot identity differs.

ADR-008 / ADR-009 / ADR-010 (scheduler / pair discovery / reconciler netting) are **preserved unchanged**. They do not reference mode or image.

---

## Deploy sequence (operator-visible, binding for T-034d)

1. **Pre-deploy (operator).** Create the second Telegram bot via BotFather. Record the testnet and live bot tokens, API IDs/hashes, and chat IDs. Each env file carries only its own bot's creds.
2. **Pre-deploy (operator).** Confirm no open live positions (or accept that the live container will go down briefly during the swap; positions live in the DB, the image restart just reconnects to the same positions).
3. **Branch + PR.** `refactor/t-034-one-image-per-mode` is cut from `origin/main` at current HEAD. T-034a + T-034b + T-034c + T-034d land in 4 PR-worthy commits. PR is reviewed per methodology §10.
4. **Build image.** `make build` produces the single local image `trading-engine:<sha>`. Push to the registry.
5. **Testnet deploy.** `make docker-up-testnet` brings up `timescaledb-testnet`, `redis-testnet`, `migration-testnet`, `app-testnet`. Verify: `curl http://localhost:8000/health` returns 200, the testnet Telegram bot responds to `/ping`. The testnet DB data is unchanged.
6. **Live deploy.** `make docker-up-live` brings up `timescaledb-live`, `redis-live`, `migration-live`, `app-live`. Verify: `curl http://localhost:8001/health` returns 200, the live Telegram bot responds to `/ping`. The live DB data is unchanged.
7. **Cutover the old `trading_app` container.** `docker stop trading_app && docker rm trading_app`. The single-app mode is retired.
8. **Runbook update.** Update the operator runbook (HANDOFF "Operational Runbook" section) to reflect the new two-container ops model: `docker logs trading_app_testnet` for testnet, `docker logs trading_app_live` for live, separate restart policies, separate Telegram chats.

### Rollback
- If the new `app-testnet` service fails on deploy: re-tag the previous `trading-engine:<sha>` as the local image, `docker compose restart app-testnet`. The infra (`timescaledb-testnet`, `redis-testnet`) is untouched.
- If the new `app-live` service fails on deploy: **the live container goes back to the previous image** (re-tag + redeploy). The live DB is untouched throughout.
- If the `MODE` env var in the env file is wrong (e.g. the live env file accidentally has `MODE=testnet`): the container will connect to the testnet DB / Redis / Binance. **The blast radius is exactly the same as a wrong per-image env var in the two-image model** — the env file is the identity, not the image. The operator must verify `MODE` in the env file matches the intended service.
