# todo.md

**Session Date:** 2026-06-12
**Time Budget:** ~90 minutes
**Session Goal:** Bootstrap T-020 in the tracker and methodology chain (TRACKER entry + ADR-006 + todo + HANDOFF refresh). Implementation lands in follow-up sessions; this session is the planning + scope-locking slice.

---

## Purpose

This document contains the **session-specific subset** of tasks from
`tracker.md` that will be worked on in this session. The user explicitly
asked to start by "updating the tracker and creating a todo" — that
slice is what this file captures. The implementation sub-tasks
(T-020a–f) are out of scope for this session and will be picked up
in subsequent sessions per the methodology §3 ≤1-day-slice rule.

---

## Active Tasks for This Session

### T-020 — [infra] Two-stack testnet/live infrastructure (planning slice)

**From tracker.md:**
- Acceptance criteria:
  - TRACKER.md carries a T-020 entry in Backlog with sub-tasks a–f, full acceptance, root-cause narrative, dependency on T-019, and a v1.13 changelog row.
  - `docs/adrs/adr-006-two-stack-testnet-live.md` exists as a binding ADR (Status: Accepted, Date 2026-06-12, Author Ivan Hahanov) with the four-section structure (Context, Decision, Consequences, Alternatives Considered) and an explicit "any future topology change must supersede this ADR" rule per methodology §14.
  - HANDOFF.md's Active Task block is refreshed to T-020; Decisions Made gains an entry citing ADR-006; Risks & Unknowns gains three new entries (port collisions on 5433/6380, the localhost-only default that means prod must override, the `docker-down` ambiguity); Status Summary reflects T-020 as the new 🔵 entry.
  - `docs/todo.md` exists for this session and is the canonical session work order for the next agent that picks the slice up.

**Session-specific notes:**
- T-019 (config unification) is still in close-out (PR pending, branch `refactor/t-019-binance-config-unification`). T-020 is independent of T-019f (the open sub-task); the T-020c sub-task touches the same `src/runner.py` body that T-019d rewrote, so the T-019 PR should merge first to avoid conflicts on `Runner.switch_mode`. Do not start T-020c code changes in this session — they belong in a later session.
- The operator confirmed the default mode (when `BINANCE_TESTNET` is unset) is testnet — record this in the HANDOFF Decisions Made and in the ADR-006 § Decision 4.
- The "session ends with a canonical handoff.md" rule from methodology §3 applies even to a planning slice: HANDOFF must be refreshed before closing the session.
- The changelog row for TRACKER must be a single entry at v1.13 — do not split into multiple v1.13.x increments for sub-tasks that have not yet been implemented.

**Expected progress this session:**
- T-020 fully scoped and traceable (tracker + ADR + todo + handoff) — **this session**.
- T-020a–f implementation — **subsequent sessions**, one per ≤1-day slice. The natural ordering is T-020a (compose) → T-020b (config fields) → T-020c (runner flip) → T-020d (env vars + conftest) → T-020e (test extension) → T-020f (validation + docs). Some of these can be combined (T-020a+ b share the env-var shape; T-020d+e are tightly coupled); pick a sensible grouping when the implementation session starts.

---

## Session Priorities

**Must complete (P0):**
- TRACKER entry for T-020 (Backlog, full acceptance, v1.13 changelog, next-task pointer bumped to T-021) — *so the next session has a tracker to read.*
- ADR-006 (binding, four-section structure, cross-references to ADR-005 + T-019 + T-020) — *so the topology decision is documented before the code lands.*
- HANDOFF refresh (Active Task = T-020, Decisions Made cites ADR-006, Risks & Unknowns has 3 new entries, Status Summary reflects the new 🔵 entry) — *per methodology §3 + §4.*
- This todo.md — *so the next agent has a session work order.*

**Should complete (P1):**
- Nothing else. The implementation sub-tasks are not in scope for this session and explicitly deferred to follow-up sessions per the ≤1-day-slice rule.

**Could complete if time (P2):**
- Nothing. Over-scoping a planning session is a methodology §11 anti-pattern.

---

## Context for This Session

**What happened last session (from HANDOFF.md):**
- T-019 is code-complete (T-019a–f) and sitting in close-out: branch `refactor/t-019-binance-config-unification` is ready to push, PR not yet opened. ADR-005 is the binding ADR for the four decisions (config collapse, `env_nested_delimiter`, placeholder guard, locked + idempotent `switch_mode`).
- T-019f (unit tests) is the open sub-task; 59 new unit tests shipped across `test_binance_config.py` (37) and `test_runner_switch_mode.py` (22).
- 458/458 unit + 33/33 integration pass; 97 % line coverage on `src/position_reconciler/`.
- The user opened this session with: "I have a problem when switching between testnet and live. here's the log. looks like we need separate dbs for testnet and live. I'd like you to establish 2 docker timescale containers, one for live another for testnet and when switching modes, you would change container to use."

**Current blockers/dependencies:**
- T-019 PR is the only thing blocking T-020c (the `Runner.switch_mode` body rewrite). T-020a (compose split) and T-020b (config fields) are independent and can start before T-019 merges.
- The user has not asked for a branch yet for T-020; the planning slice lives on whatever branch is current (likely `main` after the T-019 PR merges, or the existing T-019 branch if the user wants both tasks on the same branch — operator's call when the implementation session starts).

**Environment notes:**
- Local docker daemon assumed running; `docker compose version` should be v2.x (the `version: '3.9'` top-level key in `docker-compose.yml` is deprecated but still accepted).
- `.env` is gitignored, has both testnet and live Binance keys (the operator's local copy).
- `make docker-up` currently starts the single `timescaledb` + `redis` stack; will be replaced by `make docker-up-testnet` / `make docker-up-live` in T-020a.

---

## Success Criteria for This Session

By end of session, we should have:
- [x] TRACKER.md at v1.13 with T-020 in Backlog (full spec, sub-tasks a–f, v1.13 changelog row, next-task pointer = T-021)
- [x] `docs/adrs/adr-006-two-stack-testnet-live.md` published as a binding ADR (Accepted, 2026-06-12, Author Ivan Hahanov)
- [x] This `docs/todo.md` for the session
- [x] HANDOFF.md refreshed: Active Task = T-020, Decisions Made gains the ADR-006 entry + the testnet-default entry, Risks & Unknowns gains 3 new entries, Status Summary reflects the new 🔵 entry

If we don't complete everything:
- Minimum viable progress: TRACKER + ADR + HANDOFF. The todo.md is helpful but not blocking.
- What can safely carry over: nothing — this is a planning session, the implementation lives in the next session.

---

## Time Boxing

**Estimated breakdown:**
- TRACKER entry for T-020: ~15 min
- ADR-006: ~30 min
- This todo.md: ~5 min
- HANDOFF refresh: ~15 min
- Buffer for cross-doc consistency checks (methodology §3 end-of-session rule): ~15 min

**Total:** ~80 min, fits in the 90-min budget with margin.

---

## Notes & Reminders

**Before starting (done):**
- [x] Read HANDOFF.md (where we left off)
- [x] Read TRACKER.md (the current state of all tasks)
- [x] Confirm T-020 is the next task number (T-019 is the current highest; T-020 is the next slot, per the tracker footer)
- [x] Load methodology skill for §3 (session protocol), §4 (handoff schema), §5 (tasks), §6 (DoD), §14 (ADRs)

**During session:**
- [x] Update TRACKER.md atomically (single edit per location) so the v1.13 changelog row + the next-task pointer bump land together
- [x] Cross-check ADR-006 against ADR-005 for consistency (env-var delimiter is `__`, `Runner.switch_mode` is the same body, etc.)
- [x] Cross-check HANDOFF.md against TRACKER.md: the T-020 entry in HANDOFF.Active Task must exist in TRACKER.Backlog with the same acceptance criteria (methodology §3 cross-doc consistency check)
- [x] Flag any new risks or decisions in HANDOFF.md (per methodology §4 Risks & Unknowns is required even for planning sessions)

**After session:**
- [x] Generate Closing Report (per methodology §12) — paste into HANDOFF.md or note in chat
- [x] HANDOFF.md updated using the canonical 8-heading schema (§4)
- [x] TRACKER.md updated with T-020 evidence (the planning-slice evidence is: TRACKER entry + ADR + todo + handoff — all four landing in this commit)
- [x] No code changes in this session; nothing to commit beyond the docs.

---

## Relationship to Other Documents

- **tracker.md** — T-020 lives in Backlog. Sub-tasks T-020a–f are the implementation slices, one per ≤1-day session.
- **handoff.md** — Active Task points at T-020. Decisions Made cites ADR-006. Risks & Unknowns has the 3 new entries.
- **design.md** — T-020e (the docs sub-task) updates § 11 (project tree) to reference the per-mode container topology and cross-references ADR-006.
- **scope.md** — T-020e extends the "Switching Modes" section (added in T-019e) to document the new container topology.
- **methodology §3, §4, §5, §6, §14** — §3 session protocol, §4 handoff schema (8 headings exactly), §5 task format (T-XXX, status, acceptance), §6 DoD gates (all must be true before ✅), §14 ADRs (immutable once accepted, supersede with a new ADR).

---

## Anti-Patterns to Avoid in This Session

- ❌ **Implementing T-020a in this session.** The user asked for tracker + todo first; the implementation lives in the next session per the ≤1-day-slice rule.
- ❌ **Splitting the v1.13 changelog into v1.13.0 / v1.13.1 rows for sub-tasks that have not landed.** The changelog row is one entry for the planning slice; sub-task rows will land as the sub-tasks land.
- ❌ **Editing ADR-005.** This session creates ADR-006; ADR-005 stays as-is per methodology §14.
- ❌ **Skipping the Closing Report / HANDOFF refresh** because "this was just a planning session." Per methodology §3, every session — including planning — ends with a canonical handoff.

---

## Changelog

| Date | Changes | Author |
|------|---------|--------|
| 2026-06-12 | Initial todo.md for T-020 planning slice | Dev |
