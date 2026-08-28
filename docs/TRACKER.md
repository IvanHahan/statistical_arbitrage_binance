# tracker.md

**Version:** 1.53
**Last updated:** 2026-08-26
**Status:** Active task tracking — single source of truth for work items

---

## Purpose

Tracks tasks, acceptance criteria, status, owners, and evidence for the trading bot.
Done tasks are kept compact here (one line + evidence); full design lives in the ADR
files (`docs/adrs/`) and git history.

---

## Status Glyphs

⚪ Not started | 🔵 In progress | ✅ Done | ⚠️ Blocked | ❌ Cancelled

---

## Active Tasks

## T-047 — [feature] TradingAgents agent strategy pipeline (ADR-020)
- Status: 🔵 ~95% (in-process path on branch; PR/merge pending) | Dates: filed 2026-08-26
- Owner: Dev
- Branch: `feature/tradingagents-agent-strategy`
- Scope: ScreenerJob → in-process analyzer (`to_thread` → `propagate`) →
  AgentStrategy → Signals on Binance; `agent_crypto` + `agent_equity`;
  BaseStrategy/TickListener split. Binding: [ADR-020](docs/adrs/adr-020-tradingagents-agent-strategy.md) (Proposed).
- Acceptance criteria:
  - ADR-020 on disk; `AGENT_DECISIONS` reliable delivery; no Redis sidecar
  - `BaseStrategy` no longer subclasses `TickListener`; Trend/LLM/Basket still tick-driven
  - `ScreenerJob` + `AgentStrategy` wired in builder; YAML + `analysis_dry_run`
  - `tradingagents` pip dep; analyzer only from ScreenerJob via `asyncio.to_thread`
  - Unit tests (analyzer + decision→signal); lint on changed files green
  - AGENTS anti-pattern: no `propagate` on ticks / collectors / TradingService
- Evidence: branch `feature/tradingagents-agent-strategy`; unit tests `test_agent_*`.
- Dependencies: none (IBKR out of scope)
- Notes: equity trades only when `symbol_map` yields Binance symbol.

## T-045 — [feature] Multi-exchange support — IBKR backend (ADR-019)
- Status: 🔵 Phase 0 (~15%; ADR-019 ✅; config axis pending) | Dates: filed 2026-07-02, last touched 2026-07-15
- Owner: Dev
- Branch: `feature/ibkr-integration` (rebase onto post-T-046 `main` before coding)
- Scope: second exchange backend (IBKR futures, basket-only) via startup-only
  `EXCHANGE=binance|ibkr` — sibling of `MODE` in the one-image-N-env-files model.
  Binding: [ADR-019](docs/adrs/adr-19-multi-exchange-engine.md) (Status: Proposed).
- Design: ADR-019 phases 0–4. **Path remap required (T-046):** every ADR/todo reference to
  `runner.py` / `trade_manager.py` / `portfolio_manager.py` / `market_collector/` /
  `PairDiscoveryJob` must target the ServiceRegistry tree (see HANDOFF + todo.md map).
  Pair job gate is obsolete — pair stack deleted on `main`.
- Sub-tasks:
  - **T-045a (Phase 0)** — `Settings.exchange` + `_unify_exchange` + `IBKRClientConfig` +
    env templates `EXCHANGE=binance` + AGENTS anti-pattern. ADR ✅; code pending.
  - **T-045b (Phase 1)** — `BaseExchangeClient` / `FuturesExchangeClient` / `MarketDataFeed`;
    retype consumers in current modules; Binance behaviour-identical green gate.
  - **T-045c–e (Phase 2)** — `IBKRClient` / feed / execution engine / builder dispatch.
  - **T-045f (Phase 3)** — compose profile `ibkr`, gateway sidecars, dedicated DB/Redis, env templates.
  - **T-045g–h (Phase 4)** — dry-run inheritance, static guards, integration marker `ibkr`, docs.
- Acceptance criteria: see ADR-019 + prior tracker v1.51 narrative (unchanged intent; paths remapped).
- Evidence: ADR-019 on disk. Code not started on current `main`.
- Dependencies: T-046 ✅ (must build on ServiceRegistry tree).
- Notes: continuous-vs-front-month futures mapping remains the main design risk (isolate in `IBKRClient`).

## T-039 — [feature] Dry-run mode (ADR-015)
- Status: ✅ on `main` (core behaviour landed via merge; static-guard / final docs polish optional)
- Owner: Dev
- Scope: global `ExecutionConfig.dry_run` from `EXECUTION__DRY_RUN`; live data, no orders;
  startup-only. See [ADR-015](docs/adrs/adr-015-dry-run.md).
- Notes: leftover branch `feature/t-039-dry-run` may be stale vs T-046 — do not merge blindly.
  Optional follow-ups (old T-039e/f static-guard naming) can ride with T-045g if still missing.

---

## Backlog

### T-010 — [feature] Metrics and Observability
- Status: ⚪ 0%
- Scope: Prometheus counters/gauges for discovery + strategy (pair-scoped wording is obsolete —
  retarget to basket discovery + basket strategy). `main.py` currently exposes `/health` +
  `/health/live` only (no `/metrics`).
- Dependencies: none hard

### Local feature branches not yet tracker-filed
- `feature/t-046-telegram-close-confirmations` — **do not confuse with T-046 below** (Services
  refactor already claimed T-046). Renumber or file as T-049+ before work.
- `feature/t-047-trading-lock-on-risk-close` — file as T-050+ if still needed post-refactor.

---

## Done — Merged (recent)

| ID | Title | ADR / note | Evidence |
|----|-------|------------|----------|
| T-046 | ServiceRegistry refactor — delete Runner; services as lifecycle unit | Composition root `application_builder`; merge `refactor/services` (`5727190`) + follow-ups | On `main` 2026-07-15; telegram/registry wiring; position CRUD; basket as `BasketStrategyService` |
| T-048 | Monitor closes invalidate basket (ADR-018 D7) | [ADR-018 D7](docs/adrs/adr-018-spread-based-stop-loss.md) | In-tree: `triggered_by=position_monitor` + `BasketStrategyService.on_position_closed` expire path. **Was mis-numbered as T-045** in older handoff; renumbered here. Pair half of the old task is N/A (pair stack removed). |
| T-044 | Spread-based stop-loss / max-holding from variance | ADR-018 | On `main` via basket + `PositionMonitorService` metadata read/write |
| T-043 | Multi-instance BasketStrategy (k sizes) | ADR-017 | On `main` — builder registers one job per basket name |
| T-040 | BasketStrategy Johansen rewrite | ADR-016 | On `main` — `basket_discovery/` + `BasketStrategyService` |
| T-038 | Multi-level pause | ADR-014 | Merged earlier; semantics now `run_full` / `run_exit_only` / full shut on Service strategies |
| T-037 … T-033 | Manual invalidation, migrations, one-image-two-env, cooldown | ADR-012/013 + hotfixes | Merged; see older tracker versions / git |

> T-025 … T-032 and earlier: see git history / archived notes. Pair-discovery ADRs remain
> historical records; runtime pair modules were removed in T-046-era cleanup.

---

## ❌ Cancelled

| ID | Title | Reason |
|----|-------|--------|
| T-041 | MultivariantStrategy hot-path fixes | Superseded by T-040 (ADR-016) |
| T-042 | MultivariantStrategy logic/docs fixes | Superseded by T-040 (ADR-016) |

---

## Archived Completions

> T-001 … T-024 and detailed migration notes live in git history and prior tracker versions.
> Highlights: dynamic symbol discovery; position reconciler (ADR-004); Binance config + two-stack
> (ADR-005/006); Telegram notify stream (ADR-007); cleanup T-022/023/024; scheduler ADR-008.

---

## Task Numbering

**Current highest number:** T-048
**Next task:** T-049

> **Collision note:** Two independent workstreams briefly shared **T-045** (IBKR vs ADR-018 D7).
> IBKR keeps **T-045**. ADR-018 D7 completion is recorded as **T-048**. Local branches named
> `feature/t-046-*` / `feature/t-047-*` predate the T-046 services-refactor ID — renumber before merge.

---

## Changelog

| Date | Version | Changes | Author |
|------|---------|---------|--------|
| 2026-08-26 | 1.53 | T-047 filed — TradingAgents agent pipeline (ADR-020). | Dev |
| 2026-07-15 | 1.52 | Post-`refactor/services` docs sync: T-046 ✅ ServiceRegistry; T-048 ✅ ADR-018 D7 (renumbered from duplicate T-045); T-040/043/044 marked merged on `main`; T-045 kept for IBKR with path-remap notes; T-039 marked landed on `main`. | Dev |
| 2026-07-02 | 1.51 | T-045 filed — multi-exchange IBKR (ADR-019). Tracker shrunk for done tasks. | Dev |
| 2026-06-26 | 1.50 | T-044 code-complete (ADR-018). | Dev |
| 2026-06-25 | 1.48 | T-043 filed; T-040 code-complete. | Dev |

> Earlier changelog entries are in git history.

---

## Relationship to Other Documents

- **scope.md** — Goals and SLOs.
- **design.md** — Architecture + decision log.
- **HANDOFF.md** — Active tasks appear in `## Active Task(s)`.
- **todo.md** — Session slice of this tracker.
- **methodology §5** — Task format and acceptance criteria rules.
