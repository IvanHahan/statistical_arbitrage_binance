# handoff.md (canonical schema v1.1)

## Context Snapshot
- `main` includes the **ServiceRegistry refactor** (merge `refactor/services`, `5727190` + follow-ups): `Runner` deleted; FastAPI boots via `build_service_registry` → `ServiceRegistry.start_all()` / `stop_all()`.
- **Pair trading stack is gone** from `src/` (`PairsStrategy`, `PairDiscoveryJob`, pair_manager). Primary live strategy is **basket** (`BasketStrategyService`, ADR-016/017) with multi-instance discovery jobs.
- Position path: `PositionCRUD` (`src/data_operations/positions.py`); risk closes: `PositionMonitorService`; signal pipeline: `TradingService`.
- Dry-run (ADR-015), spread-based SL/max-holding (ADR-018), and ADR-018 D7 basket invalidation on monitor SL/timeout closes are **in-tree on `main`** (monitor stamps `triggered_by=position_monitor`; basket expires on invalidating reasons).
- **T-045 (IBKR / ADR-019)** is the active feature track — ADR written (`Proposed`); `EXCHANGE` config axis + code not on `main`. Consumer path names in ADR-019 / old todo still mention `runner.py` / `trade_manager.py` — remap to builder + services before coding Phase 1.
- App / docs package version bumped to **1.9.0** with this docs refresh.

## Active Task(s)
- **T-045 — Multi-exchange support — IBKR backend (ADR-019)** — Acceptance: Phase 0 `Settings.exchange` + `IBKRClientConfig` + AGENTS anti-pattern; Phase 1 `BaseExchangeClient` / `MarketDataFeed` with Binance behaviour-identical green gate (paths remapped to post-T-046 tree); then Phases 2–4 per tracker. Status: 🔵 Phase 0 (ADR ✅; config/code pending).

## Decisions Made
- **ServiceRegistry replaces Runner** (T-046): composition root = `application_builder.build_service_registry`; strategies are `manually_started` Services; Telegram uses `get_service_registry()` only (link: `docs/design.md` §1–§2).
- **Basket-primary, pair stack removed** from runtime: historical pair ADRs (001–014) remain immutable records; do not resurrect without a superseding ADR (link: `docs/scope.md` Vision / In Scope).
- **Pause semantics post-Runner:** `BaseStrategy.run_full` / `run_exit_only` + full shut via `disarm_and_stop` / `stop_listening` (ADR-014 intent retained; dispatcher is registry helpers, not `Runner.set_pause_level`).
- **ADR-019** remains Proposed until Phase 0–4 land; Phase 1 must retarget consumers listed in the ADR to current modules (link: `docs/adrs/adr-19-multi-exchange-engine.md`).

## Changes Since Last Session
- Docs destructive refresh after large refactor (this session): `AGENTS.md`, `docs/design.md` → 3.0, `docs/scope.md` → 1.5, `docs/TRACKER.md` → 1.52, `docs/HANDOFF.md`, `docs/todo.md`.
- Tracker: T-046 ✅ (ServiceRegistry refactor) recorded; duplicate T-045 risk-close entry renumbered to **T-048** ✅; T-045 kept for IBKR.
- Version bump: `pyproject.toml` / FastAPI app metadata **1.8.12 → 1.9.0**.

## Validation & Evidence
- Architecture verified against tree: no `src/runner.py`; `src/main.py` uses builder + registry; services inventory matches AGENTS layout.
- ADRs not rewritten (accepted ADRs immutable per methodology §14); ADR-019 left Proposed.
- Unit/lint not re-run for this docs-only pass — evidence is filesystem + commit `5727190` merge history.

## Risks & Unknowns
- **ADR-019 path drift** — Phase 1 todo/ADR still name `runner.py`, `portfolio_manager.py`, `market_collector/`, `PairDiscoveryJob`. Remap before implementing or the green gate will miss the real consumers. Owner: Dev — review: next T-045 session.
- **Feature branches** `feature/t-046-telegram-close-confirmations`, `feature/t-047-trading-lock-on-risk-close`, older pre-merge branches may be stale vs `main` after T-046 — rebase or drop before reuse.
- **Security incident follow-up** (2026-06-14) — rotate DB password + Binance testnet keys + remove exposed `ports:` from compose if still present. Owner: operator.
- **T-010 observability** still backlog; no `/metrics` on `main.py` today.

## Next Steps
1. Resume **T-045a**: add `Settings.exchange` + `IBKRClientConfig` + env template `EXCHANGE=binance` + confirm AGENTS anti-pattern (already drafted this refresh).
2. Before **T-045b**: rewrite Phase 1 consumer list against `application_builder` / `TradingService` / `MarketCollectorService` / `PositionReconcilerJob` / `BasketDiscoveryJob` (no Runner, no pair job).
3. Operator cleanup: prune or rebase stale feature branches against post-refactor `main`.

## Status Summary
- 🔵 — T-045 ~15% (ADR only); T-046 ✅; docs refresh complete for 1.9.0
