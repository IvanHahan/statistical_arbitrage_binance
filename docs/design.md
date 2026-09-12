# System Design Document

**Project:** Statistical Arbitrage Trading Bot (Binance)
**Version:** 3.0
**Last Updated:** 2026-07-15
**Status:** Living document — updated as architecture evolves
**Authority:** Technical decisions source of truth; must align with `docs/scope.md`

---

## Purpose

Defines how the trading bot is built: lifecycle, services, strategies, storage, and
deploy shape. Binding decisions live in `docs/adrs/`; this document points at them and
describes the **current** tree after the ServiceRegistry refactor (T-046).

---

## 0. Decision Log

Accepted ADRs are immutable (methodology §14). Supersede with a new ADR to change them.

| ID | Title | Status |
|---|---|---|
| [ADR-001](adrs/adr-001-pair-discovery-algorithm.md) | Pair discovery algorithm | Accepted (historical — pair runtime removed) |
| [ADR-002](adrs/adr-002-runtime-pair-updates.md) | Runtime pair update strategy | Accepted (historical) |
| [ADR-003](adrs/adr-003-auto-discovery-vs-manual.md) | Auto-discovery vs manual discovery modes | Accepted (historical for pairs; basket analogue lives in ADR-016/017) |
| [ADR-004](adrs/adr-004-position-reconciler-policy.md) | Position reconciler: detect + alert only | Accepted (read path now `PositionCRUD`) |
| [ADR-005](adrs/adr-005-binance-config-unification.md) | Binance config unification | Accepted (§ D4 supersessions noted in later ADRs) |
| [ADR-006](adrs/adr-006-two-stack-testnet-live.md) | Two-stack testnet/live infrastructure | Accepted (§ D1 preserved; runtime switch §§ superseded) |
| [ADR-007](adrs/adr-007-telegram-notify-stream.md) | `telegram:notify` Redis Stream | Accepted |
| [ADR-008](adrs/adr-008-unified-scheduler.md) | Unified scheduler (`BaseJob` + scheduler service) | Accepted (implementation: `SchedulerService`) |
| [ADR-009](adrs/adr-009-pair-discovery-decoupling.md) | Discovery job DB-gated; strategy is sole writer | Accepted (pair job gone; pattern applies to basket discovery) |
| [ADR-010](adrs/adr-010-reconciler-per-symbol-netting.md) | Reconciler per-symbol netting | Accepted |
| [ADR-011](adrs/adr-011-one-image-per-mode.md) | One image per mode | Superseded § D1 by ADR-012; § D2–D8 binding |
| [ADR-012](adrs/adr-012-one-image-two-env-files.md) | One image, two env files | Accepted |
| [ADR-013](adrs/adr-013-manual-pair-invalidation.md) | Manual pair invalidation | Accepted (historical — pair UI removed with pair stack) |
| [ADR-014](adrs/adr-014-pause-levels.md) | Multi-level pause | Accepted (intent retained; dispatcher is registry helpers, not `Runner`) |
| [ADR-015](adrs/adr-015-dry-run.md) | Dry-run (startup-only `EXECUTION__DRY_RUN`) | Accepted |
| [ADR-016](adrs/adr-016-basket-strategy-johansen.md) | Basket strategy (Johansen) | Accepted |
| [ADR-017](adrs/adr-017-multi-instance-basket-strategy.md) | Multi-instance basket strategy | Accepted |
| [ADR-018](adrs/adr-018-spread-based-stop-loss.md) | Spread-based stop-loss + D7 invalidate | Accepted |
| [ADR-019](adrs/adr-19-multi-exchange-engine.md) | Multi-exchange (IBKR) | Accepted |
| [ADR-022](adrs/adr-022-basket-universe-funnel.md) | Basket universe funnel (pool → sample → cluster) | Accepted |
| [ADR-023](adrs/adr-023-ibkr-futures-agent.md) | IBKR futures agent | Accepted |
| [ADR-024](adrs/adr-024-ibkr-scanner-universe.md) | IBKR scanner universe | Accepted |
| [ADR-025](adrs/adr-025-strategy-job-runtime.md) | Strategy vs Service/Job; JobStrategy; agent merge | Accepted |
| [ADR-026](adrs/adr-026-ibkr-equity-value-agent.md) | IBKR equity value agent (`equity_ibkr`) | Accepted (D2/D3 superseded by ADR-027) |
| [ADR-027](adrs/adr-027-finviz-ibkr-equity-screen.md) | Finviz universe + IBKR qualify for equity_ibkr | Accepted |
| [ADR-020](adrs/adr-020-tradingagents-agent-strategy.md) | TradingAgents agent pipeline | Accepted (D1/D2/D3/D5 superseded by ADR-025) |

---

## 1. Architecture Overview

Event-driven, service-registered process with Redis Streams messaging and async I/O.

**Flow:** Exchange WS/REST → `MarketCollectorService` → strategies → `TradingService` →
execution engine → `PositionCRUD` (Postgres + Redis) → `PositionMonitorService` risk loop.

**Principles:**
- Long-lived work is a `Service` under `ServiceRegistry` (T-046). No `Runner`.
- Composition root: `build_service_registry(settings)` in `application_builder.py`.
- Strategies implement `Strategy` (ADR-025): continuous = `ContinuousStrategy(Service)`; scheduled = `JobStrategy`. Telegram uses `StrategyRegistry`.
- Event-driven via Redis Streams (audit, replay, decoupling).
- Fail-safe: atomic multi-leg orders with rollback on partial failure.
- Async-first: no sync I/O on the hot path.

### 1.1 Boot sequence

```
Settings.from_yaml(CONFIG_PATH)
    → build_service_registry(settings)
    → init_service_registry(registry) + StrategyRegistry (in builder)
    → FastAPI startup: await registry.start_all()   # skips manually_started strategies
    → FastAPI shutdown: await registry.stop_all()
```

Endpoints: `GET /health`, `GET /health/live` (no `/ready` / `/metrics` on current `main`).

### 1.2 System diagram (logical)

```
Operator (Telegram)
        │
        ▼
┌──────────────────────────────────────────────────────────┐
│  FastAPI (main.py)                                        │
│    ServiceRegistry + StrategyRegistry                     │
│      ├─ PostgresService / RedisService / RedisEventBus    │
│      ├─ SchedulerService (+ ProcessPoolExecutor)          │
│      ├─ MarketCollectorService                            │
│      ├─ TradingService ──► ExecutionEngine ──► Binance    │
│      ├─ PositionMonitorService                            │
│      ├─ BasketStrategyService × N (ADR-017)               │
│      ├─ TrendStrategy / LLMStrategy (optional)            │
│      ├─ AgentStrategy JobStrategy (ADR-025)               │
│      │     ↳ quant → LLM rank → analyze → TRADE_SIGNAL    │
│      └─ TelegramBotService / TelegramNotifierService      │
│                                                           │
│  Jobs (via SchedulerService):                             │
│      BasketDiscoveryJob × N                               │
│      AgentStrategy × N (JobStrategy; when enabled)        │
│      PositionReconcilerJob                                │
└──────────────────────────────────────────────────────────┘
        │                    │
        ▼                    ▼
   TimescaleDB            Redis (streams + KV)
        ▲
        │
   Binance Futures (REST + WS)
```

### 1.3 Technology stack

| Layer | Technology | Notes |
|-------|------------|-------|
| Runtime | Python 3.11+ | asyncio |
| API | FastAPI / uvicorn | health endpoints |
| Messaging | Redis Streams | `src/services/event_bus/` |
| DB | PostgreSQL 15 / TimescaleDB | asyncpg |
| Exchange | Binance Futures / IBKR Futures | `EXCHANGE=binance|ibkr`; `ib-async` + gateway sidecar for IBKR |
| Scheduling | APScheduler AsyncIOScheduler | `SchedulerService` |
| Operator UI | Pyrogram Telegram bot | one bot per (exchange × mode) stack |
| Deploy | Docker Compose | one image; Binance + IBKR env files (ADR-012/019); shared Redis DB 0–3 (ADR-021) |

---

## 2. Components

| Component | Path | Role |
|-----------|------|------|
| Composition root | `services/application_builder.py` | Wire clients, services, jobs |
| Registry | `services/registry.py` | start/stop / global accessor |
| Service ABC | `services/service.py` | lifecycle, deps, snapshots |
| Market collector | `services/market_collector_service.py` | WS ticks → bus; symbol demand |
| Trading | `services/trading_service.py` | signal → execute → open/close sync |
| Position store | `data_operations/positions.py` | `PositionCRUD` |
| Position monitor | `services/position_monitor_service.py` | SL / TP / holding-period closes |
| Basket strategy | `services/basket_strategy_service.py` | Johansen live strategy |
| Portfolio helpers | `services/portfolio.py` | sizing helpers (not a Service) |
| Scheduler | `services/scheduler_service.py` | jobs + shared process pool |
| Basket discovery | `jobs/basket_discovery.py` + `basket_discovery/` | Johansen offline search |
| Reconciler | `jobs/position_reconciler.py` | DB ↔ exchange detect/alert |
| Execution | `execution/` | atomic multi-leg exchange/paper |
| Exchange clients | `infra/exchange/` | Binance + IBKR (`BaseExchangeClient`, gateway sidecar) |
| Exchange factory | `services/exchange_factory.py` | `EXCHANGE` dispatch at startup |
| Telegram | `telegram_bot/` + `TelegramBotService` | operator commands |

**Removed from runtime (do not resurrect without ADR):** `src/runner.py`, pair strategy /
pair discovery / pair manager packages, `position_manager/` package, standalone
`trade_manager.py` / `portfolio_manager.py` / `risk_manager/` / `market_collector/` packages.

---

## 3. Data Flow (basket)

1. `BasketDiscoveryJob` resolves universe via `basket_discovery/universe/` (liquid pool →
   sampler; optional correlation clustering in engine), runs Johansen in the process pool,
   publishes `baskets:updated`.
2. `BasketStrategyService` persists/updates `discovered_baskets`, syncs market-symbol demand.
3. `MarketCollectorService` streams ticks; strategy computes `w · log(prices)` z-score.
4. Strategy publishes signals → `TradingService` → execution engine → `PositionCRUD.create`.
5. `PositionMonitorService` reads per-position `stop_loss_pct` / `max_holding_period` from
   metadata (ADR-018); on SL/timeout close stamps `triggered_by=position_monitor`.
6. Strategy `on_position_closed` soft-expires the basket for invalidating monitor reasons
   (ADR-018 D7 / T-048).

Detail: [ADR-016](adrs/adr-016-basket-strategy-johansen.md), [ADR-017](adrs/adr-017-multi-instance-basket-strategy.md),
[ADR-018](adrs/adr-018-spread-based-stop-loss.md), [ADR-022](adrs/adr-022-basket-universe-funnel.md).

---

## 4. Deploy model

Binding: [ADR-012](adrs/adr-012-one-image-two-env-files.md).

- One `trading-engine:<sha>` image.
- `app-binance-testnet` (`.env.binance-testnet`, port 8000) and `app-binance-live` (`.env.binance-live`, port 8001).
- `app-ibkr-testnet` (`.env.ibkr-testnet`, port 8002) and `app-ibkr-live` (`.env.ibkr-live`, port 8003).
- Dedicated TimescaleDB + Redis per mode.
- `MODE` and credentials live in the env file — **no runtime mode switch**
  (static-guard: `tests/unit/test_runner_no_switch_mode.py`).

Planned extension: [ADR-019](adrs/adr-19-multi-exchange-engine.md) adds startup-only
`EXCHANGE=binance|ibkr` and IBKR compose profile — not on `main` yet.

---

## 5. Operator controls

- Telegram starts/stops strategies via `get_service_registry()`.
- Running modes: `RUNNING_FULL` / `RUNNING_EXIT_ONLY` (`run_full` / `run_exit_only`).
- Full shut: `BasketStrategyService.disarm_and_stop` or `stop_listening` for other strategies.
- Dry-run: `EXECUTION__DRY_RUN` in env file only (ADR-015) — no runtime toggle.

---

## 6. Project structure (current)

```
src/
├── main.py
├── domain.py
├── models/event_envelope.py
├── services/
│   ├── application_builder.py
│   ├── registry.py / service.py
│   ├── scheduler_service.py
│   ├── market_collector_service.py
│   ├── trading_service.py
│   ├── position_monitor_service.py
│   ├── basket_strategy_service.py
│   ├── portfolio.py
│   ├── postgres_service.py / redis_service.py
│   ├── telegram_bot_service.py / telegram_notifier_service.py
│   └── event_bus/
├── jobs/                  # BaseJob, BasketDiscoveryJob, PositionReconcilerJob
├── strategies/            # Strategy, ContinuousStrategy, JobStrategy, trend, llm, agent
├── agent_pipeline/        # ADR-020 symbol map, quant screener, LLM ranker, analyzer
├── jobs/                  # BasketDiscovery, AgentScreener, PositionReconciler
├── execution/
├── basket_discovery/      # engine + models + universe funnel (no job here)
├── telegram_bot/
├── infra/                 # db, redis_client, exchange/binance_*
├── data_operations/       # positions, discovered_baskets, pnl
├── llm/ / news/ / utils/
config/                    # binance.yaml, ibkr.yaml, …
alembic/versions/          # … includes 007_create_discovered_baskets_table
docs/                      # scope.md, design.md, TRACKER.md, HANDOFF.md, todo.md, adrs/
```

Authoritative agent pointer: `AGENTS.md`.

---

## 7. Risks & future work

**Current limitations:**
- Single exchange implementation (Binance) until ADR-019 lands.
- No Prometheus `/metrics` endpoint on current `main` (T-010 backlog).
- Pair strategy ADRs remain on disk but modules are deleted — treat as history.

**Near-term:**
- T-045 / ADR-019 Phase 0–4 (IBKR futures, basket-only).
- Observability (T-010).

**Do not:**
- Reintroduce `Runner` or per-mode/per-exchange images without a superseding ADR.
- Mutate `MODE` / `dry_run` / (future) `EXCHANGE` at runtime.

---

## Changelog

| Date | Version | Changes | Author |
|------|---------|---------|--------|
| 2026-07-15 | 3.0 | Destructive refresh for ServiceRegistry architecture (T-046): remove Runner-centric narrative; current component map; ADR-019 Proposed in decision log; pair stack marked historical. | Dev |
| 2026-06-26 | 2.13 | ADR-018 decision log + §13.8 (prior longform). | Dev |
| 2026-06-25 | 2.12 | ADR-017 multi-instance baskets. | Dev |

> v2.x historical changelog entries remain in git history. Prefer ADRs over resurrecting
> the pre-3.0 longform pair/PCA sections.
