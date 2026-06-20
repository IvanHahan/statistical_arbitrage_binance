# handoff.md (canonical schema v1.1)

## Context Snapshot
- T-034 (one image, two env files) is code-complete on `refactor/t-034-one-image-per-mode` (12 commits ahead of `023f470`), not yet PR'd because `gh` API access is blocked.
- T-033 (per-position close cooldown) is implemented and uncommitted on `main`.
- T-031/T-032/T-027 are code-complete on their branches and awaiting PR push.
- Quality gates are green on T-034: 730/730 unit, 48/48 integration + 1 skipped, no new lint/mypy issues.
- Operator must migrate local `.env` (`BINANCE_TESTNET_API_KEY` → `BINANCE_API_KEY`) and create a second Telegram bot before deploy.

## Active Task(s)
- **T-034 — One image, two env files (ADR-012)** — Acceptance: all subtasks done; single `trading-engine:<sha>` image; `app-testnet`/`app-live` with per-service `env_file`; no runtime switch; static-guard test passes; pre-flight greps clean.
- **T-033 — Per-position close cooldown** — Acceptance: defaults changed to 1 failure / 900 s; tests updated; integration green; commit + push pending.

## Decisions Made
- ADR-012 binds one image + two env files; ADR-011 § D1 is superseded, § D2-D8 remain binding.
- Config model collapsed to single direct fields (`BINANCE_API_KEY`, `DATABASE_HOST`, `REDIS_HOST`, 4-field `TelegramConfig`).
- Runtime mode switch deleted; `tests/unit/test_runner_no_switch_mode.py` enforces the invariant.
- Position reconciler nets per-symbol (ADR-010).
- Close cooldown is per-position ID and non-blocking.

## Changes Since Last Session
- `docker-compose.yml` + `docker-compose.prod.yml`: split into `app-testnet`/`app-live`, per-service `env_file`, per-mode migrations, drop nginx/per-mode double env block.
- `Makefile`: single `make build`, per-mode `docker-up-*` / `db-migrate-*` / `dev-start-*`.
- Env templates: deleted `.env.template`; added `.env.testnet.template` + `.env.live.template`.
- Tests: updated `tests/integration/test_docker_compose_config.py`, removed `tests/integration/conftest.py:20-25` back-compat fallback.
- Docs: added ADR-012, updated ADR-011 status, AGENTS, SCOPE, DESIGN, TRACKER, todo.
- Commit `c1895fb` (12 files, +602/-320) captures the T-034d code changes.

## Validation & Evidence
- Unit: 730/730 pass.
- Integration: 48/48 pass + 1 skipped; docker compose config tests 11 pass + 1 skip.
- `make type-check`: 281 pre-existing errors, 0 new in touched files.
- `make lint`: 0 new E501s in touched files.
- Pre-flight greps clean on `src/` for `switch_mode`, `Mode.TESTNET`, `Mode.LIVE`, `RunnerBusy`, `_mode_lock`, per-mode config fields, and legacy env-var names.
- Branch: `refactor/t-034-one-image-per-mode` 12 commits ahead of `023f470`.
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
| T-034 One image, two env files | ✅ 100% (branch, awaiting PR) |
| T-033 Close cooldown | ✅ done (uncommitted on `main`) |
| T-032 AvgPrice=0 recovery | ✅ code-complete, PR pending |
| T-031 Reconciler netting | ✅ code-complete, PR pending |
| T-027 Scheduler lifecycle | ✅ code-complete, PR pending |
| Overall | 🔵 95% (blocked on PRs/operator actions) |
