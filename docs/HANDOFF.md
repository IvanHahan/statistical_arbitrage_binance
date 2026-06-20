# handoff.md (canonical schema v1.1)

## Context Snapshot
- T-034 (one image, two env files) is code-complete on `refactor/t-034-one-image-per-mode` and merged to `main` (PR #83, commit `c7a6499`); T-035 (Settings.mode unification) and T-036 (migration startup race hotfix) shipped in the same merge wave.
- T-033 (per-position close cooldown) is committed on `main` (commit `3a72aba`).
- **T-037 (manual pair invalidation + 48h default expiry; ADR-013) is in progress on `feature/t-037-manual-pair-invalidation` (cut from `main` at `c7a6499`)**. T-037a (docs-only slice) is complete this session; T-037b..f are planned.
- T-031 / T-032 / T-027 are code-complete on their branches and awaiting PR push.
- Quality gates are green on T-037a (no code touched, so the baseline `make test-unit` / `make type-check` / `make lint` results are unchanged).
- Operator must migrate local `.env` (`BINANCE_TESTNET_API_KEY` → `BINANCE_API_KEY`) and create a second Telegram bot before deploy (still pending; surfaced by `trading_app_live` startup with `ValueError: invalid literal for int() with base 10: 'your_live_telegram_api_id'` — see Risks & Unknowns).

## Active Task(s)
- **T-037 — Manual pair invalidation (Telegram) + 48h default expiry (🔵 in progress, T-037a ✅ this session, T-037b..f planned)** — per [ADR-013](docs/adrs/adr-013-manual-pair-invalidation.md) D1-D4: (1) `📋 Pairs` submenu under Status + per-active-pair `🚫 Invalidate` button with two-tap `✅ Confirm | ❌ Cancel`; (2) `crud.invalidate_pair` (soft delete: `obsolete=true`) + new `pairs:invalidate` Redis-stream event; (3) `PairInvalidateListener` mixin on `PairsStrategy` mirrors the existing `on_symbols_untradeable` cleanup pattern (OBSOLETE in memory + hard-delete when no open positions); (4) `DiscoveryConfig.default_expiry_hours: float = 48.0` replaces the `lookback_days * expiry_factor` formula; (5) new Alembic migration `007_add_obsolete_to_discovered_pairs.py` adds `obsolete` column + partial index. T-037a captured the docs slice this session.
- **T-034 (✅ 100% merged)** — One image, two env files; PR #83.
- **T-035 (✅ 100% merged)** — Unify `Settings.mode` with `BinanceClientConfig.mode`; commit `4cc2811`.
- **T-036 (✅ 100% merged)** — Migration container race against TimescaleDB startup; commit `cd6332c`.
- **T-033 (✅ done on main, commit `3a72aba`)** — Per-position close cooldown; 1 failure → 15 min skip.

## Decisions Made
- **T-037 — D1 Telegram UI is a new submenu row, not a top-level button** (T-037, 2026-06-20). The `Status` submenu already groups read-only + per-action views (Collector / Strategy / Risk / Scheduler); `📋 Pairs` is the natural fifth row. Top-level keyboard space is preserved. Mirrors the operator's mental model from the existing submenus.
- **T-037 — D2 48h is flat hours, not a `lookback_days` multiplier** (T-037, 2026-06-20). `DiscoveryConfig.default_expiry_hours: float = 48.0` is the new binding field; `expiry_factor` is removed from the model + both simulation YAMLs. The new formula `expires_at = discovered_at + timedelta(hours=default_expiry_hours)` is an absolute cap, independent of the analysis `lookback_days` knob. A future operator who tunes `lookback_days` for analysis reasons (e.g. 90d for a low-volatility regime) does not silently change pair expiry to 90d. The median pair half-life in the last 7 days of runs is ~12h, so 48h is a much better fit than the current 18d default.
- **T-037 — D3 Bot → DB → event bus → strategy listener (not bot → strategy direct)** (T-037, 2026-06-20). The bot does not reach into the strategy's internal `_pairs` dict (AGENTS.md anti-pattern #2 + the listener-mixin pattern). The flow is: `handle_invalidate_confirm_callback` → `crud.invalidate_pair` (soft delete: `UPDATE … SET obsolete=true, expires_at=now() WHERE …`) → publish `pairs:invalidate` (new `StreamKey.PAIRS_INVALIDATE` constant) → `PairsStrategy.on_pairs_invalidated` (new `PairInvalidateListener` mixin) flips the in-memory state to OBSOLETE and calls `crud.delete_pair` (hard-delete path) when no open positions exist. **ADR-009 D1 preserved**: the job never reaches into the strategy; the new flow is symmetric with the existing `on_symbols_untradeable` cleanup pattern.
- **T-037 — D4 Two-tap confirm pattern (matches the existing position-close flow)** (T-037, 2026-06-20). The first tap replaces the keyboard row with `✅ Confirm | ❌ Cancel`; the second tap fires the action and edits the message text. Mirrors `_handle_close_position_callback`'s shape; no new operator-mental-model. Single-tap was rejected because the cost of a fat-finger misclick is ~15 min of lost trading on a pair the operator liked; the extra tap is cheap.
- **T-037 — Soft delete (`obsolete = true`), not hard delete, for invalidation** (T-037, 2026-06-20). The `obsolete` column + `get_inactive_pairs` give the operator a queryable audit trail ("which pairs did I invalidate last week?"). The migration is zero-downtime (additive, default `false` so existing rows are unaffected). Hard delete is reserved for the strategy's exit-only cleanup (`on_position_closed` / `on_pairs_invalidated` / `on_symbols_untradeable`) once the last open position closes — the bot must NOT call `crud.delete_pair` directly (AGENTS.md anti-pattern rule, new in T-037a).
- **T-037 — No auto re-trigger of pair discovery on invalidation** (T-037, 2026-06-20). The auto-discovery job's `_should_run` DB gate returns `False` when any active pair exists in the DB; after invalidation the (now-obsolete) pair is excluded by the new `get_active_pairs` filter `AND obsolete = false`, so the job *would* re-run on its next scheduled tick (default 900s). The bot does NOT additionally call `scheduler.run_job_now("pair_discovery")` on invalidate — the operator pressed the button intentionally; the next scheduled tick is fine. Documented in the ADR's D3 consequences.
- **T-036 / T-035 / T-034** decisions (carried forward from prior sessions, now in `main`): retry transient DB errors in `scripts/migrate.py` (not in the compose healthcheck); `Settings.mode` is the single source of truth for the per-image exchange mode; one image + two env files is the binding deploy model; no runtime mode switch; `tests/unit/test_runner_no_switch_mode.py` enforces the invariant.

## Changes Since Last Session
- **T-037a (this session)**: new `docs/adrs/adr-013-manual-pair-invalidation.md` (~340 LOC, 4 binding decisions D1-D4 + 6 alternatives considered + compliance section + references); `docs/SCOPE.md` § "In Scope" gains a pair-lifecycle + manual-invalidation bullet (after the existing pair-discovery bullet); `docs/design.md` § 0 Decision Log gains the ADR-013 row + § 2 PairDiscoveryEngine replaces the `expiry_factor` formula mention with a Pair Expiry paragraph (`default_expiry_hours` 48h) and a new Pair Lifecycle paragraph (manual + auto invalidation, soft delete, lazy hard-delete); § 6 (Stream Events) gains the new `pairs:invalidate` event payload section (with payload example); `docs/TRACKER.md` version bump 1.38→1.39 + T-037 entry with sub-tasks T-037a-f + T-037 row in Status Summary + new changelog row; `AGENTS.md` anti-pattern block gains two new rules (no `crud.delete_pair` from the Telegram bot; no `expiry_factor` re-introduction on `DiscoveryConfig`). Branch `feature/t-037-manual-pair-invalidation` cut from `main` at `c7a6499`. **No code changes in T-037a.**
- T-034 / T-035 / T-036 (previous sessions, now in `main`): `refactor/t-034-one-image-per-mode` 13 commits + `hotfix/migration-startup-race` 1 commit + T-035 fix commit `4cc2811`; PR #83 merged `c7a6499` on 2026-06-20.

## Validation & Evidence
- Unit: 770/770 pass (unchanged — T-037a is docs-only, baseline preserved).
- Integration: docker compose config tests 11 pass + 1 skip (unchanged).
- `make type-check`: 281 pre-existing errors (unchanged — no code touched).
- `make lint`: 0 new E501s in T-037a-touched files (no code touched).
- T-037a static-guard: docs cross-references resolve (ADR-013 → TRACKER T-037 → SCOPE / DESIGN / AGENTS); no broken links.
- Branch: `feature/t-037-manual-pair-invalidation` at `c7a6499` (no commits yet — T-037a commit pending).
- Jira sync: not configured for this project.

## Risks & Unknowns
- **Operator's `.env.live` still has placeholder Telegram credentials** (`your_live_telegram_api_id` surfaced by `trading_app_live` startup with `ValueError: invalid literal for int()`). This is the second of the two pre-deploy operator actions (T-034d Risks: "Operator must migrate local `.env` and create the second Telegram bot"). The testnet app is unaffected because `.env.testnet` already has real Telegram creds. Owner: Operator. Review: before the T-034 deploy (which is now in `main` and ready to deploy).
- 2026-06-14 security incident: DB/Redis ports were exposed; iptables mitigation is in place. Operator still needs to rotate DB password + Binance testnet keys, remove `ports:` from dev compose, audit DB roles, and verify no rogue processes. Owner: Operator. Review: before next deploy.
- PR pushes for T-027 / T-031 / T-032 are blocked on GitHub CLI/API access (T-034/T-035/T-036 are now in `main` via PR #83; the T-027/T-031/T-032 PRs pre-date the API block and need to be re-pushed). Owner: Operator. Review: next session.
- **T-037b will be a breaking change for any operator with `expiry_factor: <n>` in an out-of-repo simulation YAML** (T-037 ADR-013 D2 + AGENTS.md anti-pattern rule). The key is silently dropped by pydantic's YAML load; the operator sees no error. The static-guard test in T-037b's `tests/unit/test_simulation_yaml.py` catches future regressions in the in-repo YAMLs; out-of-repo YAMLs are the operator's responsibility. Mitigation: log a warning in the YAML load (out of scope for T-037b). Owner: Dev. Review: T-037b commit.
- **T-037b migration `007` runs on both `app-testnet` and `app-live` at compose start** (existing per-mode `migration-testnet` + `migration-live` services handle this). The migration is zero-downtime (additive: `ADD COLUMN obsolete BOOLEAN NOT NULL DEFAULT FALSE` + new partial index). No backfill of `expires_at` for existing rows — old rows keep their old expiry. The operator who wants consistent re-expiry on rollout can run a one-off SQL (`UPDATE discovered_pairs SET expires_at = discovered_at + interval '48 hours' WHERE expires_at > discovered_at + interval '7 days'`) from `scripts/`. Owner: Operator. Review: T-037b deploy.

## Next Steps
1. T-037a: commit the docs slice on `feature/t-037-manual-pair-invalidation` (this session's pending commit).
2. T-037b: Alembic migration `007_add_obsolete_to_discovered_pairs.py` + `DiscoveryConfig.default_expiry_hours` + engine update + both simulation YAMLs. Run `make test-unit` + `make type-check` + `make lint`.
3. T-037c: `crud.invalidate_pair` + `crud.get_inactive_pairs` + `save_pairs` scoped delete + unit + integration tests.
4. T-037d: `StreamKey.PAIRS_INVALIDATE` + `PairInvalidateListener` + `PairsStrategy.on_pairs_invalidated` + `Runner._register_all_callbacks` registration + tests.
5. T-037e: Telegram UI (`BTN_STATUS_PAIRS` + `get_pairs_keyboard` + `get_invalidate_confirm_keyboard` + 3 callbacks) + tests.
6. T-037f: pre-flight greps + HANDOFF + TRACKER; prepare PR.

## Status Summary
| Task | Status |
|---|---|
| T-037 Manual pair invalidation + 48h default expiry | 🔵 15% (T-037a docs-only ✅ this session; T-037b..f planned) |
| T-036 Migration startup race (T-034 regression) | ✅ 100% (merged to main via PR #83) |
| T-035 Unify Settings.mode with BinanceClientConfig.mode | ✅ 100% (merged to main) |
| T-034 One image, two env files | ✅ 100% (merged to main) |
| T-033 Close cooldown | ✅ 100% (committed on main) |
| T-032 AvgPrice=0 recovery | ✅ code-complete, PR pending |
| T-031 Reconciler netting | ✅ code-complete, PR pending |
| T-027 Scheduler lifecycle | ✅ code-complete, PR pending |
| Overall | 🔵 90% (T-034/T-035/T-036 merged; T-037 in progress; PR pushes for T-027/T-031/T-032 still blocked) |
