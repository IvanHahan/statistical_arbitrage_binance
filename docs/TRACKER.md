# tracker.md

**Version:** 1.60
**Last updated:** 2026-09-12
**Status:** Historical archive. Active work is tracked in [GitHub Issues](https://github.com/IvanHahan/statistical_arbitrage_binance/issues).

---

## Purpose

This snapshot preserves legacy task IDs, acceptance criteria, and evidence.
Use GitHub Issues for current status and new work.

- T-010 continues in [#104](https://github.com/IvanHahan/statistical_arbitrage_binance/issues/104).
- T-047 and T-049 have landed on `main`. The IBKR integration merge also resolves T-052.
- ADR-029 supersedes the production tuning and blind basket search proposed in T-050 and T-051.

---

## Status Glyphs

⚪ Not started | 🔵 In progress | ✅ Done | ⚠️ Blocked | ❌ Cancelled

---

## Active Tasks

## T-059 — [feature] Walk-forward basket discovery backtest (ADR-028)
- Status: ✅ Done | Dates: filed 2026-09-12, closed 2026-09-12
- Owner: Dev
- Scope: Offline no-peek discovery at T + forward sim with live z gates.
  Binding: [ADR-028](docs/adrs/adr-028-basket-walkforward-backtest.md).
- Acceptance criteria:
  - ADR-028 on disk
  - `src/basket_backtest/` + CLI script; reuse `analyze_baskets_sync`
  - Discovery window never peeks past T; unit tests for gates / no-peek
  - Summary metrics: MR hit-rate, close reasons, symbol concentration
- Evidence:
  - `tests/unit/test_basket_backtest.py` (18 passed)
  - Commits `8afcbef` (harness), `e6854d7` (OOS gate + random null)
  - 26-fold run 2026-03-15→2026-09-12: 182 trades, net −$61.34 on gross
    −$6.74 (commission −$54.60); MR 12.6%, z-stop 51.1%
  - OOS gate: 0/36 baskets survive a 30d hold-out; median hold-out
    max |z| 19.6 vs ~3.2 stationary reference
  - Findings written up in [ADR-028](docs/adrs/adr-028-basket-walkforward-backtest.md)
- Outcome: k=3 Johansen on 1h USDT-M perps is **not** cointegrated out of
  sample. No exit/entry/stop/hold configuration is profitable. Root cause
  is method (multiple testing + a composite score that divides by
  half-life, so it ranks noise highest), not a broken estimator.
- Decision: `basket_strategy_3` stays dry-run; basket-edge search closed.
  Conditions for any future mean-reversion strategy are recorded in
  [ADR-029](docs/adrs/adr-029-structural-mean-reversion.md).

## T-058 — [feature] Finviz universe for equity_ibkr (ADR-027)
- Status: ✅ Done (local; PR pending) | Dates: filed 2026-09-06
- Owner: Dev
- Scope: Finviz value screener → IBKR SMART STK qualify → hybrid rank.
  Binding: [ADR-027](docs/adrs/adr-027-finviz-ibkr-equity-screen.md).
- Acceptance criteria:
  - ADR-027; ADR-026 D2/D3 superseded for equity universe
  - No IB Market Scanner on `equity_ibkr` path
  - Unit tests without live Finviz/IBKR
- Evidence: `docs/adrs/adr-027-finviz-ibkr-equity-screen.md`;
  `tests/unit/test_finviz_ibkr_equity.py`.

## T-057 — [feature] IBKR equity value agent (`equity_ibkr`, ADR-026)
- Status: ✅ Done (local; PR pending) | Dates: filed 2026-09-06
- Owner: Dev
- Scope: STK scanner → Yahoo PE/PB hybrid → long-only `AgentStrategy`
  profile `equity_ibkr` + share sizing. Binding:
  [ADR-026](docs/adrs/adr-026-ibkr-equity-value-agent.md).
- Acceptance criteria:
  - ADR-026 on disk; ADR-023 STK-agent non-goal superseded for agent
  - `agent_ibkr_value` in `config/ibkr.yaml`; futures `agent_ibkr` unchanged
  - STK scanner + Stock resolve; no FUT filter reuse
  - Share sizing `floor(quote_qty/mid)`; unit tests without live IBKR
- Evidence: `docs/adrs/adr-026-ibkr-equity-value-agent.md`;
  `tests/unit/test_ibkr_equity_agent.py`.

## T-056 — [refactor] Strategy protocol + Agent as JobStrategy (ADR-025)
- Status: ✅ Done (local; PR pending) | Dates: filed 2026-09-06
- Owner: Dev
- Scope: `Strategy` / `StrategyRegistry` / `JobStrategy`; consolidate
  `AgentScreenerJob` + `AgentStrategy` into one scheduled strategy;
  Telegram discovery via StrategyRegistry. Binding:
  [ADR-025](docs/adrs/adr-025-strategy-job-runtime.md).
- Acceptance criteria:
  - ADR-025 on disk; supersedes ADR-020 D1/D2/D3/D5
  - No paired agent Service+Job; no `AGENT_DECISIONS` apply hop
  - Start/Shut resumes/pauses `agent:{name}` job
  - Unit tests green for agent + builder + strategy registry
- Evidence: `docs/adrs/adr-025-strategy-job-runtime.md`; unit tests
  `test_agent_*`, `test_strategy_registry`, `test_application_builder`.

## T-047 — [feature] TradingAgents agent strategy pipeline (ADR-020)
- Status: 🔵 ~95% (superseded runtime shape by T-056 / ADR-025) | Dates: filed 2026-08-26
- Owner: Dev
- Scope: TradingAgents funnel on Binance/IBKR; analyzer via `to_thread`.
  Binding: [ADR-020](docs/adrs/adr-020-tradingagents-agent-strategy.md) + ADR-025.
- Evidence: unit tests `test_agent_*`; ADR-025 merge in progress.

## T-045 — [feature] Multi-exchange support — IBKR backend (ADR-019)
- Status: ✅ Done (Phases 0–4 on branch) | Dates: filed 2026-07-02, completed 2026-09-01
- Owner: Dev
- Branch: `feature/ibkr-integration`
- Scope: IBKR futures basket-only via `EXCHANGE=ibkr`; shared Redis DB 2/3; dedicated IBKR TimescaleDB; IB Gateway sidecars.
- Evidence: `src/infra/exchange/ibkr_*.py`, `src/services/exchange_factory.py`, `config/ibkr.yaml`, compose profile `ibkr`, unit tests `test_ibkr_*`, `test_config_exchange`, `test_no_runtime_exchange_switch`.
- Notes: Agent strategies remain Binance-only (ADR-020). Integration tests gated `IBKR_INTEGRATION=1`.

## T-039 — [feature] Dry-run mode (ADR-015)
- Status: ✅ on `main` (core behaviour landed via merge; static-guard / final docs polish optional)
- Owner: Dev
- Scope: global `ExecutionConfig.dry_run` from `EXECUTION__DRY_RUN`; live data, no orders;
  startup-only. See [ADR-015](docs/adrs/adr-015-dry-run.md).
- Notes: leftover branch `feature/t-039-dry-run` may be stale vs T-046 — do not merge blindly.
  Optional follow-ups (old T-039e/f static-guard naming) can ride with T-045g if still missing.

## T-049 — [feature] Basket universe funnel (ADR-022)
- Status: 🔵 code-complete (uncommitted on `feature/ibkr-integration`) | Dates: filed 2026-09-01
- Owner: Dev
- Branch: `feature/ibkr-integration` (bundled with T-045)
- Scope: `basket_discovery/universe/` (pool builders, samplers, correlation grouper);
  job delegates `_resolve_universe()`; engine cluster-scoped greedy seeds; IBKR
  `auto_liquid` + stratified sample in `ibkr.yaml`. Binding:
  [ADR-022](docs/adrs/adr-022-basket-universe-funnel.md).
- Acceptance criteria:
  - ADR-022 Accepted; `AGENTS.md` anti-pattern for venue-specific discovery jobs
  - `resolve_discovery_universe()` wired from `BasketDiscoveryJob`; `venue` from
    `settings.exchange` (no `self.exchange =` per ADR-019 static guard)
  - Binance `top100` backward-compat; samplers + IBKR futures pool + explicit list
  - Engine: `cluster_mode=correlation`, `seed_sample_method=weighted_corr`
  - Unit tests: sampler, resolve, grouper, IBKR builder
  - `make lint && make type-check && make test-unit` green on changed files
  - PR merged with evidence (CI run + coverage on changed lines)
- Evidence: in-tree on branch; unit tests `test_basket_universe_*`.
- Dependencies: T-045 (exchange dispatch), ADR-017
- Notes: GICS / equities deferred to T-051 (Phase D, separate ADR).

---

## Backlog

### T-050 — [feature] Basket funnel production tuning (ADR-022 follow-up)
- Status: ⚪ 0% | Dates: filed 2026-09-01
- Scope: Turn on funnel knobs in production YAML after T-049 merge — e.g.
  `cluster_mode: correlation`, `seed_sample_method: weighted_corr` on Binance
  `binance.yaml`; tune `liquid_pool_size` / `universe_sample_size` per strategy.
  Optional: log Jaccard overlap of sampled universe vs previous run (ADR-022 Phase C
  metric; not implemented in T-049).
- Dependencies: T-049 merged
- Notes: IBKR futures already use `scanner_liquid` + stratified in `ibkr.yaml`.

### T-051 — [feature] IBKR equities universe + GICS grouping (ADR-022 Phase D)
- Status: ⚪ 0% | Dates: filed 2026-09-01
- Scope: Equity liquid pool builder, `SectorGrouper` (GICS / file-backed map),
  same `BasketDiscoveryJob` + funnel. **Requires new ADR** superseding ADR-019
  futures-only scope and `Stock` execution path (shorting / locate policy).
- Dependencies: T-045 merged; ADR for IBKR equities (proposed ADR-023+)
- Notes: Do not add `IBKRBasketDiscoveryJob`. Futures asset-class strata in
  `builders.py` are the interim analogue, not GICS.

### T-054 — [feature] IBKR futures agent (`agent_ibkr`, ADR-023)
- Status: ✅ Done (code-complete) | Dates: filed 2026-09-01
- Scope: Single `agent_ibkr` in `ibkr.yaml`; profile `futures_ibkr`;
  IBKR futures pool screener; `{ROOT}=F` Yahoo LLM tickers; `execution_symbol`
  on schema; IBKR `quote_qty` → contract sizing.
- Dependencies: ADR-019 IBKR backend, ADR-020 agent pipeline, ADR-022 pool reuse
- Evidence: `docs/adrs/adr-023-ibkr-futures-agent.md`; `tests/unit/test_ibkr_futures_map.py`,
  `test_screener_ibkr_futures.py`, `test_agent_strategy_ibkr.py`,
  `test_ibkr_execution_sizing.py`.

### T-055 — [feature] IBKR scanner universe + agent quant screener (ADR-024)
- Status: ✅ Done (code-complete) | Dates: filed 2026-09-01
- Scope: IBKR `reqScannerSubscription` universe; basket `scanner_liquid` funnel;
  agent `quant_style: anomaly` (volume/gap/momentum composite); no fixed root lists.
- Dependencies: ADR-023 agent_ibkr, ADR-022 funnel
- Evidence: `docs/adrs/adr-024-ibkr-scanner-universe.md`; `test_ibkr_scanner.py`,
  `test_basket_universe_ibkr_scanner.py`, `test_screener_ibkr_quant.py`,
  `test_ibkr_quant_features.py`.

### T-052 — [chore] Merge `feature/ibkr-integration` (T-045 + T-049)
- Status: ⚪ 0% | Dates: filed 2026-09-01
- Scope: Commit uncommitted T-045/T-049 work; PR; CI green; force-push lease if
  remote branch stale; integration tests with `IBKR_INTEGRATION=1` when Gateway
  available.
- Dependencies: T-045 ✅, T-049 code-complete
- Notes: Pre-existing unit failures to triage before merge:
  `test_telegram_services_jobs_status` (unrelated to funnel).

### T-053 — [feature] Agent shortlist sampling (shared with basket funnel)
- Status: ✅ Done (code-complete) | Dates: filed 2026-09-01
- Scope: `src/sampling/` (`SamplePolicy`, `ScoredItem`, `sample_from_scored_pool`);
  basket `universe/sampler.py` thin adapter; agent stage-1b via
  `agent_pipeline/sampling_adapter.py`; `rotate` + `shortlist_pool_size` in
  `binance.yaml`.
- Dependencies: ADR-022 sampling semantics, ADR-020 agent screener
- Evidence: `tests/unit/test_sampling_engine.py`, `test_agent_shortlist_sampling.py`,
  `test_basket_universe_sampler.py` regression green.

### T-010 — [feature] Metrics and Observability
- Status: ⚪ 0%
- Scope: Prometheus counters/gauges for discovery + strategy (pair-scoped wording is obsolete —
  retarget to basket discovery + basket strategy). `main.py` currently exposes `/health` +
  `/health/live` only (no `/metrics`).
- Dependencies: none hard

### Local feature branches not yet tracker-filed
- `feature/t-046-telegram-close-confirmations` — **do not confuse with T-046 below** (Services
  refactor already claimed T-046). Renumber or file as T-053+ before work.
- `feature/t-047-trading-lock-on-risk-close` — file as T-053+ if still needed post-refactor.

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

**Current highest number:** T-058
**Next task:** T-050 (basket prod tuning) or T-052 (merge ibkr-integration)

> **Collision note:** Two independent workstreams briefly shared **T-045** (IBKR vs ADR-018 D7).
> IBKR keeps **T-045**. ADR-018 D7 completion is recorded as **T-048**. Local branches named
> `feature/t-046-*` / `feature/t-047-*` predate the T-046 services-refactor ID — renumber before merge.

---

## Changelog

| Date | Version | Changes | Author |
|------|---------|---------|--------|
| 2026-09-06 | 1.59 | T-058 ✅ Finviz universe + IBKR qualify for equity_ibkr (ADR-027). | Dev |
| 2026-09-06 | 1.58 | T-057 ✅ IBKR equity value agent (`equity_ibkr`, ADR-026). | Dev |
| 2026-09-06 | 1.57b | T-056 ✅ Strategy protocol + Agent as JobStrategy (ADR-025). | Dev |
| 2026-09-01 | 1.57 | T-055 ✅ IBKR scanner universe + agent quant anomaly screener (ADR-024). | Dev |
| 2026-09-01 | 1.56 | T-054 ✅ IBKR futures agent (ADR-023): `agent_ibkr`, `futures_ibkr` profile, `{ROOT}=F` LLM tickers. | Dev |
| 2026-09-01 | 1.55 | T-053 ✅ agent shortlist sampling via shared `src/sampling/`. | Dev |
| 2026-09-01 | 1.54 | T-049 filed (ADR-022 basket funnel, code-complete on branch). Backlog: T-050 prod tuning, T-051 equities/GICS Phase D, T-052 merge ibkr-integration. | Dev |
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
