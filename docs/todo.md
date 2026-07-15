# todo.md

**Session Date:** 2026-07-15
**Time Budget:** next working session
**Session Goal:** Resume T-045 Phase 0 (`EXCHANGE` config axis) against the post-ServiceRegistry tree; keep Binance path green.

**Branch:** `feature/ibkr-integration` (rebase onto current `main` before coding — `main` has T-046).
**Binding spec:** [ADR-019](docs/adrs/adr-19-multi-exchange-engine.md) + `docs/TRACKER.md` T-045.

---

## Guardrails
- No per-exchange image / `Dockerfile.ibkr`. Single `Dockerfile` only (ADR-012 + ADR-019).
- `EXCHANGE` is startup-only — no `switch_exchange`, no Telegram toggle (mirrors `MODE` / `dry_run`).
- Remap every ADR-019 path that still says `runner.py` / `trade_manager.py` / `portfolio_manager.py` / `market_collector/` / `PairDiscoveryJob` to the T-046 names before writing Phase 1 code.
- Pair stack is gone — do not gate on `"pairs_strategy" in config.strategies`; basket-only is the default, not a special IBKR rule.
- Confirm with user before commit / push / merge (`git-workflow`).

---

## Active Tasks for This Session

### T-045a — Phase 0 config axis (finish)

**From tracker:**
- Acceptance:
  - `Settings.exchange: Literal["binance","ibkr"]` + `_unify_exchange` validator
  - `IBKRClientConfig` on `Settings` (prefix `IBKR_`)
  - `EXCHANGE=binance` in `.env.testnet.template` / `.env.live.template`
  - AGENTS anti-pattern for runtime exchange switch (already present after docs refresh)
  - `make lint && make type-check && make test-unit` green

**Session-specific notes:**
- ADR-019 already on disk (`Proposed`).
- AGENTS multi-exchange anti-pattern was added in the 2026-07-15 docs refresh — tick that criterion when verifying.

**Expected progress:** land T-045a and stop at the Phase 1 planning remap.

---

### T-045b prep (if T-045a finishes early) — path remap only

Do **not** start the Protocol refactor until this checklist is written into TRACKER/ADR notes:

| ADR-019 / old name | Current (T-046) |
|---|---|
| `src/runner.py` | `src/services/application_builder.py` + `registry.py` |
| `trade_manager.py` | `src/services/trading_service.py` |
| `portfolio_manager.py` | `src/services/portfolio.py` |
| `market_collector/` | `src/services/market_collector_service.py` + `BinanceWebSocketClient` |
| `position_reconciler/job.py` | `src/jobs/position_reconciler.py` |
| `basket_discovery/job.py` | `src/jobs/basket_discovery.py` |
| `PairDiscoveryJob` gate | **N/A** — pair job deleted; skip |

---

## Session Priorities

**Must complete (P0):**
- T-045a config axis + tests green

**Should complete (P1):**
- Document Phase 1 consumer remap in TRACKER notes

**Could complete (P2):**
- Draft `tests/unit/test_no_runtime_exchange_switch.py` skeleton (lands fully in T-045g)

---

## Context for This Session

**What happened last session(s):**
- Large services refactor merged to `main` (T-046). Docs refreshed to 1.9.0 / design 3.0.
- T-045 IBKR ADR written earlier; work paused while refactor landed.

**Current blockers/dependencies:**
- Stale branches vs `main` — rebase `feature/ibkr-integration` before edits.
- ADR-019 still says Proposed and names deleted modules.

**Environment notes:**
- Safe local default: `make docker-up` (testnet).
- Dry-run: `EXECUTION__DRY_RUN` in env file (ADR-015).

---

## Success Criteria for This Session

- [ ] `feature/ibkr-integration` rebased on current `main`
- [ ] T-045a acceptance boxes checked in TRACKER
- [ ] Phase 1 path remap noted in TRACKER
- [ ] HANDOFF updated if work progresses past planning
- [ ] No commit unless user asks

---

## Notes & Reminders

- Methodology §6 DoD before marking ✅.
- Do not edit accepted ADRs; if ADR-019 Phase 1 consumer list must change, amend only while Status is `Proposed`, or supersede after Accept.
