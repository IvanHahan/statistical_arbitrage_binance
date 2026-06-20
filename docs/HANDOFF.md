# handoff.md (canonical schema v1.1)

## Context Snapshot
- T-034 (one image, two env files) is code-complete on `refactor/t-034-one-image-per-mode` (13 commits ahead of `023f470`), not yet PR'd because `gh` API access is blocked.
- **T-035 (unify Settings.mode with BinanceClientConfig.mode) is code-complete on the same branch this session (commit `4cc2811`)**. Triggered by the operator's review of the simulation YAMLs: the top-level `binance: {mode: testnet}` and `redis: {host/port/db}` blocks were silently overriding the per-image env file's `MODE` env var (`Settings.mode`). The binance client reads `self.config.mode` to select the testnet vs mainnet endpoint, so a YAML override of `mode` would connect the runner to the wrong exchange while `Settings.mode` said the right thing. The T-035 fix: dropped the YAML override blocks; added a `model_validator(mode="after")` on `Settings` (`_unify_binance_mode` in `src/utils/config.py`) that overrides `Settings.binance.mode = Settings.mode` regardless of what the YAML or a stray `BINANCE_MODE` env var would say; the `BinanceClientConfig` docstring is updated to document the unification.
- T-033 (per-position close cooldown) is implemented and uncommitted on `main`.
- T-031/T-032/T-027 are code-complete on their branches and awaiting PR push.
- Quality gates are green on T-034 + T-035: 742/742 unit (was 730 pre-T-035; +12 from new tests: 3 `TestBinanceModeUnification` + 8 `TestSimulationYamlNoDeploymentOverrides` + 1 `test_BINANCE_MODE_env_var_still_binds`), 48/48 integration + 1 skipped, no new lint/mypy issues.
- Operator must migrate local `.env` (`BINANCE_TESTNET_API_KEY` → `BINANCE_API_KEY`) and create a second Telegram bot before deploy.

## Active Task(s)
- **T-035 — Unify Settings.mode with BinanceClientConfig.mode (✅ 100% this session, commit `4cc2811`)** — Acceptance: dropped `binance: {mode: testnet}` + `redis: {host/port/db}` blocks from both simulation YAMLs (the env file is the source of truth per ADR-012 § D1); `Settings._unify_binance_mode` model validator overrides `Settings.binance.mode = Settings.mode` regardless of YAML or `BINANCE_MODE` env var; new `tests/unit/test_simulation_yaml.py` regression test enforces the YAML-no-override invariant; `tests/unit/test_settings.py::TestBinanceModeUnification` covers the env var + YAML + idempotency cases. See `docs/HANDOFF.md` Context Snapshot for full scope.
- **T-034 — One image, two env files (ADR-012)** — Acceptance: all subtasks done; single `trading-engine:<sha>` image; `app-testnet`/`app-live` with per-service `env_file`; no runtime switch; static-guard test passes; pre-flight greps clean.
- **T-033 — Per-position close cooldown** — Acceptance: defaults changed to 1 failure / 900 s; tests updated; integration green; commit + push pending.

## Decisions Made
- **T-035 — `Settings.mode` is the single source of truth for the per-image exchange mode; the Settings-level model validator (`_unify_binance_mode`) overrides `Settings.binance.mode` to match** (T-035, 2026-06-20). The two-`mode`-values-can-drift bug was that a stray `binance.mode` field in the simulation YAML (or a stray `BINANCE_MODE` env var) would silently override the per-image `MODE` env var and connect the runner to the wrong exchange. The model validator runs after pydantic's env-var binding + the YAML merge, so it overrides both sources. The `BinanceClientConfig.mode` field is kept (the binance client reads `self.config.mode` to select the testnet vs mainnet endpoint); the unification is at the Settings level, not the config level. ADR-012 § D1 binds the env file as the source of truth; the T-035 fix enforces this with a model validator + a static regression test. Re-introducing a `binance: {mode: ...}` or `redis: {host: ...}` block in the simulation YAML would be caught by `tests/unit/test_simulation_yaml.py` (the first line of defence) and by the `_unify_binance_mode` validator (the second line of defence at runtime).
- ADR-012 binds one image + two env files; ADR-011 § D1 is superseded, § D2-D8 remain binding.
- Config model collapsed to single direct fields (`BINANCE_API_KEY`, `DATABASE_HOST`, `REDIS_HOST`, 4-field `TelegramConfig`).
- Runtime mode switch deleted; `tests/unit/test_runner_no_switch_mode.py` enforces the invariant.
- Position reconciler nets per-symbol (ADR-010).
- Close cooldown is per-position ID and non-blocking.

## Changes Since Last Session
- **T-035 (this session)**: dropped `binance: {mode: testnet}` and `redis: {host/port/db}` blocks from both simulation YAMLs (the env file is the source of truth per ADR-012 § D1); added `Settings._unify_binance_mode` model validator that overrides `Settings.binance.mode = Settings.mode` regardless of YAML or `BINANCE_MODE` env var; updated `BinanceClientConfig` docstring to document the unification (the field is kept; the `BINANCE_MODE` env var still binds; the per-image `MODE` env var wins via the Settings-level unification); new `tests/unit/test_simulation_yaml.py` (8 tests: NO top-level `binance:` / `redis:` / `database:` / `telegram:` blocks in either simulation YAML); `tests/unit/test_settings.py::TestBinanceModeUnification` (3 tests: BINANCE_MODE env var overridden by MODE; YAML `binance.mode` overridden by MODE env var; idempotent across repeated construction); `tests/unit/test_binance_config.py::TestModeField::test_BINANCE_MODE_env_var_still_binds` documents that BINANCE_MODE still binds (the field is kept; the unification is at the Settings level). Commit `4cc2811` (7 files, +276/-10) captures the T-035 changes.
- `docker-compose.yml` + `docker-compose.prod.yml`: split into `app-testnet`/`app-live`, per-service `env_file`, per-mode migrations, drop nginx/per-mode double env block.
- `Makefile`: single `make build`, per-mode `docker-up-*` / `db-migrate-*` / `dev-start-*`.
- Env templates: deleted `.env.template`; added `.env.testnet.template` + `.env.live.template`.
- Tests: updated `tests/integration/test_docker_compose_config.py`, removed `tests/integration/conftest.py:20-25` back-compat fallback.
- Docs: added ADR-012, updated ADR-011 status, AGENTS, SCOPE, DESIGN, TRACKER, todo.
- Commit `c1895fb` (12 files, +602/-320) captures the T-034d code changes.

## Validation & Evidence
- Unit: 742/742 pass (was 730 pre-T-035; +12 from new tests: 3 `TestBinanceModeUnification` + 8 `TestSimulationYamlNoDeploymentOverrides` + 1 `test_BINANCE_MODE_env_var_still_binds`).
- Integration: 48/48 pass + 1 skipped; docker compose config tests 11 pass + 1 skip.
- `make type-check`: 281 pre-existing errors, 0 new in touched files.
- `make lint`: 0 new E501s in touched files.
- Pre-flight greps clean on `src/` for `switch_mode`, `Mode.TESTNET`, `Mode.LIVE`, `RunnerBusy`, `_mode_lock`, per-mode config fields, and legacy env-var names.
- Branch: `refactor/t-034-one-image-per-mode` 13 commits ahead of `023f470`.
- Jira sync: not configured for this project.

## Risks & Unknowns
- 2026-06-14 security incident: DB/Redis ports were exposed; iptables mitigation is in place. Operator still needs to rotate DB password + Binance testnet keys, remove `ports:` from dev compose, audit DB roles, and verify no rogue processes. Owner: Operator. Review: before next deploy.
- T-033 is uncommitted on `main`; it should land before T-034 merges to keep ordering clean. Owner: Dev. Review: next session.
- PR pushes for T-027/T-031/T-032/T-034 are blocked on GitHub CLI/API access. Owner: Operator. Review: next session.

## Next Steps
1. Commit + push T-033 on `main`, open PR, link CI.
2. Push PRs for T-027, T-031, T-032.
3. Operator: migrate local `.env` and create the second Telegram bot.
4. Open T-034 PR once `gh` access is restored.

## Status Summary
| Task | Status |
|---|---|
| T-035 Unify Settings.mode with BinanceClientConfig.mode | ✅ 100% (this session, commit `4cc2811`) |
| T-034 One image, two env files | ✅ 100% (branch, awaiting PR) |
| T-033 Close cooldown | ✅ done (uncommitted on `main`) |
| T-032 AvgPrice=0 recovery | ✅ code-complete, PR pending |
| T-031 Reconciler netting | ✅ code-complete, PR pending |
| T-027 Scheduler lifecycle | ✅ code-complete, PR pending |
| Overall | 🔵 95% (blocked on PRs/operator actions) |
