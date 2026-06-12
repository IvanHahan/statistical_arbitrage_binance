# todo.md

**Session Date:** 2026-06-12 (continued)
**Time Budget:** rest of day; ≤1-day slice per sub-task per methodology §2/§3
**Session Goal:** Land T-020a–f on `infra/t-020-two-stack-testnet-live` in ≤1-day slices per sub-task; this session does T-020a (compose + Makefile) and T-020b (per-mode config fields) as the first two slices. T-020c–f may bleed into follow-up sessions per methodology §3.

---

## Active Tasks for This Session

### T-020 — [infra] Two-stack testnet/live infrastructure (implementation)

**From tracker.md:** full spec is in `docs/TRACKER.md` T-020 entry; ADR-006
binds the topology; this todo is the per-sub-task order and acceptance
checklist for the implementation.

**Sub-task order for this session (per ≤1-day-slice rule):**

1. **T-020a — `docker-compose.yml` + `Makefile` split** (independent of code; do first)
   - 4 services in `docker-compose.yml`: `timescaledb-testnet` (5432), `timescaledb-live` (5433), `redis-testnet` (6379), `redis-live` (6380)
   - 4 named volumes: `tsdb_testnet`, `tsdb_live`, `redis_testnet`, `redis_live`
   - `app` service resolves `DATABASE_HOST` / `DATABASE_PORT` / `REDIS_HOST` / `REDIS_PORT` from env (testnet-side defaults), no hard-coded `timescaledb` / `redis` references
   - Both TimescaleDB containers use `POSTGRES_DB=trading_db` (host differs, not name)
   - New Makefile targets: `docker-up-testnet` / `docker-up-live` / `docker-up-both` / `docker-down-testnet` / `docker-down-live` / `docker-down-both` / `db-reset-testnet` / `db-reset-live`; default `make docker-up` brings up testnet
   - Validate with `docker compose config` (no actual container start needed for syntax check)
2. **T-020b — `DatabaseConfig` + `RedisConfig` per-mode fields** (depends on T-020a env-var shape; share commit)
   - `DatabaseConfig`: add `testnet_host` / `testnet_port` / `testnet_db_name` / `live_host` / `live_port` / `live_db_name` + `testnet: bool = True`; existing `host` / `port` / `name` / `url` / `async_url` become derived `@property` views
   - `RedisConfig`: add `testnet_host` / `testnet_port` / `live_host` / `live_port` + `testnet: bool = True`; existing `host` / `port` / `url` become derived `@property` views; keep `db` as-is (single logical db within a mode)
   - Env binding uses `env_nested_delimiter = "__"` (from ADR-005 § Decision 2) — `DATABASE__TESTNET_HOST`, `DATABASE__LIVE_HOST`, `REDIS__TESTNET_HOST`, `REDIS__LIVE_HOST`, etc.
   - Update 3 test call sites + 1 script call site that use the old kwarg shape: `tests/integration/conftest.py:90`, `tests/integration/test_streams_integration.py:64,420`, `scripts/example_position_crud.py:20`
3. **T-020c — `Runner.switch_mode` flips host/port, not name** (depends on T-019 PR merge to avoid `src/runner.py` conflicts; **MUST verify T-019 PR #56 is merged on `main` first**)
   - Drop `self._base_db_name = config.database.name` from `Runner.__init__`
   - Drop the two mutation lines in `switch_mode` (lines 496–498): `database.name = f"{_base_db_name}_{env}"` and `redis.db = 0/1`
   - Replace with `self.config.database.testnet = testnet` and `self.config.redis.testnet = testnet`
   - Move `self.mode = new_mode` AFTER the new connection is verified alive (SELECT 1 / PING round-trip); rollback on failure
   - Post-switch log includes resolved host/port
   - Update `handle_mode_status` (handlers.py:564–571) to surface host/port
4. **T-020d — Env-var templates + test conftest**
   - `.env.template` adds per-mode env-var pairs with comment block
   - `.env.staging.tmpl` + `.env.production.tmpl` add the same with mode-appropriate defaults
   - `docker-compose.prod.yml` blue + green env blocks switch to env-driven host/port (or keep `DATABASE_URL` and document the override)
   - `tests/conftest.py` + `tests/integration/conftest.py` set the new env vars in `test_env`
5. **T-020e — `tests/unit/test_runner_switch_mode.py` extension**
   - Drop the `database.name` assertion (lines 232–266 obsolete)
   - Assert `runner.config.database.testnet` / `runner.config.redis.testnet` instead
   - Add 3 new cases: host/port flip, log content, connect-failure rollback
6. **T-020f — Validation + docs**
   - `make lint && make type-check && make test-unit && make test-integration` all green
   - Coverage ≥80% on changed lines
   - SCOPE.md "Switching Modes" section extension
   - DESIGN.md § 11 (project tree) per-mode infra sub-section
   - HANDOFF.md refresh
   - TRACKER.md v1.14

**Acceptance (full criteria; from TRACKER.md T-020):**
- `docker-compose.yml` defines 4 services with correct host ports + 4 volumes
- `app` service env-driven (no hard-coded service names)
- `DatabaseConfig` + `RedisConfig` carry per-mode pairs + `testnet: bool` flag; `host` / `port` / `url` derived
- `Runner.switch_mode` flips the flag (not name/index); connect failure rolls back
- `handle_mode_status` surfaces host/port
- Env templates + conftest set per-mode vars
- `test_runner_switch_mode.py` extended with 3 new cases
- `make lint && make type-check && make test-unit && make test-integration` all green
- Coverage ≥80% on changed lines
- Manual smoke (operator): `make docker-up-both`, start app, `/mode` from Telegram, confirm `docker ps` shows the container switch

**Session-specific notes:**
- T-019 PR #56 already merged to `main` (verified: `2c0c97f` is the merge commit); T-020c is unblocked.
- Branch: `infra/t-020-two-stack-testnet-live` (already created off `origin/main` at `2c0c97f`; T-020a–e ship on this branch, T-020f is the merge commit on green).
- Existing `DatabaseConfig`/`RedisConfig` callers using old kwargs: 3 test sites + 1 script site. They all need to be updated to the new shape OR use a thin back-compat shim that maps old kwargs to testnet-side per-mode fields. **Decision (operator confirm needed):** update the 4 call sites to the new shape (clean, but breaks the "BinanceRestClientConfig" back-compat pattern that T-019 used). Alternative: keep `host` / `port` / `name` as primary fields and add per-mode fields as the "advanced" surface. ADR-006 § Decision 2 chose the derived-property approach; back-compat shim contradicts the decision. **Default plan: update the 4 call sites; flag this as a breaking change in the commit message + HANDOFF Risks.**
- The new `testnet: bool` field is mutable on a config object; runner is the only legitimate writer. Code-review hygiene: any read site that does `cfg.testnet = False` outside the runner is a bug. Document in HANDOFF.
- Connect-failure rollback changes the contract of `switch_mode`: it can now raise (the underlying `asyncpg.PostgresError` or `redis.exceptions.ConnectionError`) on the path that previously silently returned `True`. Telegram handler at `handlers.py:602` already catches `Exception` and replies with the error string; no change needed there. Unit tests must cover the rollback case.

**Expected progress this session:**
- T-020a ✅ (compose + Makefile) — first commit
- T-020b ✅ (config fields) — second commit
- T-020c ✅ (runner flip) — third commit, **if** time permits; otherwise T-020c + d + e + f = next session
- T-020d ⏸ carry-over
- T-020e ⏸ carry-over
- T-020f ⏸ carry-over

---

## Session Priorities

**Must complete (P0):**
- T-020a — `docker-compose.yml` split + `Makefile` targets. Validated with `docker compose config`. **Time-box: 30 min.**
- T-020b — `DatabaseConfig` + `RedisConfig` per-mode fields + update 4 callers. Unit tests still green. **Time-box: 45 min.**

**Should complete (P1):**
- T-020c — `Runner.switch_mode` host/port flip + rollback + log + handlers update. Unit tests still green. **Time-box: 60 min.**

**Could complete if time (P2):**
- T-020d — env templates + conftest. **Time-box: 30 min.**
- T-020e — test extension. **Time-box: 30 min.**
- T-020f — validation + docs. **Time-box: 45 min.**

**Anti-patterns to avoid (per methodology §11):**
- ❌ Bundling T-020a + b + c into one commit (mixed scope; per git-workflow skill: "Mixing refactor + feature in the same commit").
- ❌ Skipping the connect-failure rollback test "because it's hard to mock" (it's the new safety contract; a test that doesn't exercise it is a test that doesn't catch a regression).
- ❌ Leaving the `db` field on `RedisConfig` as a multi-mode knob (it's a within-mode logical db, not a cross-mode identifier; the topology decision in ADR-006 already rules out cross-mode db-index splits).
- ❌ Editing ADR-006 mid-session to back-rationalize a code change (methodology §14 violation; if a design decision needs to change, write a new ADR that supersedes).

---

## Context for This Session

**What happened last session (planning slice):**
- T-020 planning slice shipped: TRACKER v1.13 + ADR-006 + todo + HANDOFF. No code changes.
- T-019 PR #56 merged to `main` (commit `2c0c97f`); T-020c is unblocked.
- `infra/t-020-two-stack-testnet-live` branch created from `origin/main`, T-020 planning commit `c375de2` pushed, PR not yet opened.

**Current blockers/dependencies:**
- None for T-020a + b. T-020c is unblocked by the T-019 PR merge.

**Environment notes:**
- Local docker daemon assumed running; `docker compose version` should be v2.x.
- Branch is at `c375de2` (planning commit) on top of `origin/main` (`2c0c97f`).
- `tests/conftest.py:31-40` currently sets `DATABASE_HOST=localhost` + `DATABASE_NAME=test_trading_db` + `BINANCE_TESTNET=true`. T-020d adds the per-mode pair.

---

## Success Criteria for This Session

By end of session, we should have:
- [ ] T-020a commit on branch: `docker-compose.yml` with 4 services + 4 volumes, `Makefile` with new targets, `docker compose config` exits 0
- [ ] T-020b commit on branch: `DatabaseConfig` + `RedisConfig` per-mode fields, 4 callers updated, all unit tests pass
- [ ] T-020c commit on branch: `Runner.switch_mode` host/port flip, rollback on connect failure, `handle_mode_status` updated, all unit tests pass
- [ ] `make lint && make type-check && make test-unit` all green at session end

If we don't complete everything:
- Minimum viable progress: T-020a + T-020b land; T-020c is next session's first task. T-020d + e + f are follow-up sessions.

---

## Time Boxing

**Estimated breakdown:**
- T-020a (compose + Makefile): ~30 min
- T-020b (config fields): ~45 min
- T-020c (runner flip + handlers): ~60 min
- T-020d (env templates + conftest): ~30 min
- T-020e (test extension): ~30 min
- T-020f (validation + docs): ~45 min
- Buffer for cross-doc consistency + commit/push: ~30 min

**Total:** ~270 min (~4.5 hours). Realistic: T-020a + b + c in this session; T-020d + e + f in follow-up sessions.

---

## Notes & Reminders

**Before starting (done):**
- [x] Read HANDOFF, TRACKER, ADR-006, todo, compose, Makefile, configs, conftest, switch_mode test, runner, handlers, env templates
- [x] Confirmed T-019 PR #56 is merged on `main` (`2c0c97f`)
- [x] Confirmed branch `infra/t-020-two-stack-testnet-live` is at `c375de2` on top of `origin/main`
- [x] Identified the 4 call sites that need updating for the new config shape

**During session:**
- [ ] T-020a commit: `infra(t-020a): split docker-compose into per-mode stacks`
- [ ] T-020b commit: `infra(t-020b): per-mode host/port pairs on DatabaseConfig + RedisConfig`
- [ ] T-020c commit: `refactor(t-020c): Runner.switch_mode flips host/port, not name`
- [ ] Update HANDOFF.md inline as sub-tasks land; final refresh at session end
- [ ] Track evidence per sub-task in this todo + the PR description

**After session:**
- [ ] Generate Closing Report (methodology §12)
- [ ] HANDOFF.md updated with T-020a–c evidence
- [ ] TRACKER.md updated (T-020 status bumped; sub-tasks a–c marked 🔵, d–f still ⚪)
- [ ] Push branch to origin; open / refresh the PR

---

## Relationship to Other Documents

- **tracker.md** — T-020 status, sub-tasks a–f, v1.14 changelog row (T-020a–c)
- **handoff.md** — Active Task = T-020, Decisions Made cites ADR-006, Risks has the 4 new entries
- **design.md** — T-020f updates § 11 (project tree) with per-mode infra sub-section
- **scope.md** — T-020f extends "Switching Modes" section
- **methodology §3, §4, §5, §6, §14** — session protocol, handoff schema, task format, DoD gates, ADRs

---

## Changelog

| Date       | Changes                                                                                                          | Author |
|------------|-------------------------------------------------------------------------------------------------------------------|--------|
| 2026-06-12 | Initial todo.md for T-020 planning slice (committed in `c375de2`)                                                | Dev    |
| 2026-06-12 | Implementation-session todo: T-020a → b → c (this session); T-020d → e → f (follow-up sessions per ≤1-day rule)  | Dev    |
