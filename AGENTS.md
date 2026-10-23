# AGENTS.md

> **Operational pointer for AI agents working in this repo.**
> For process rules (handoff schema, DoD, coverage, branching, ADRs, etc.), see the
> `methodology` skill (`SKILL.md` at `~/.claude/skills/methodology/SKILL.md`).
> This file holds **project-specific facts only** — no duplication of process.
>
> **Filenames:** on-disk docs use mixed casing (`docs/scope.md`, `docs/design.md`,
> `docs/TRACKER.md`, `docs/HANDOFF.md`, `docs/todo.md`). Honor what exists.

---

## Stack
- **Language / runtime:** Python 3.11+
- **Concurrency:** asyncio (single event loop; no sync I/O on the hot path)
- **Lifecycle:** `Service` ABC + `ServiceRegistry` (`src/services/`); composition root is `build_service_registry()` in `src/services/application_builder.py` (no `Runner`). Strategies use `Strategy` protocol + `StrategyRegistry` ([ADR-025](docs/adrs/adr-025-strategy-job-runtime.md)): continuous = `ContinuousStrategy(Service)`, scheduled = `JobStrategy(BaseJob)`.
- **Event bus:** Redis Streams transport via `src/services/event_bus/` (in-process API + Redis backend)
- **Storage:** PostgreSQL 15 / TimescaleDB via asyncpg (source of truth) + Redis (live PnL, ephemeral state)
- **Exchange:** Binance Futures (`python-binance`) or IBKR Futures (`ib-async` + IB Gateway sidecar). Startup-only `EXCHANGE=binance|ibkr` per [ADR-019](docs/adrs/adr-19-multi-exchange-engine.md).
- **Scheduling:** APScheduler `AsyncIOScheduler` + shared `ProcessPoolExecutor` owned by `src/services/scheduler_service.py` (`SchedulerService`; builder registers jobs; new scheduled work subclasses `BaseJob` in `src/jobs/` or `JobStrategy` in `src/strategies/`)
- **Web:** FastAPI on `src/main.py` (port 8000; `/health`, `/health/live`)
- **Migrations:** Alembic (`alembic/`)
- **Telegram UI:** Pyrogram bot in `src/telegram_bot/` (wired as `TelegramBotService`; strategies via `get_strategy_registry()`, infra via `get_service_registry()`)
- **Mypy / lint / format:** `flake8`, `black` (line length 88), `isort`, `mypy src`

## Commands
- test:           `make test`           (all tests, verbose)
- test-unit:      `make test-unit`      (excludes integration)
- test-integration: `make test-integration`
- test-cov:       `make test-cov`       (HTML + terminal coverage)
- lint:           `make lint`           (flake8 src tests)
- format:         `make format`         (black + isort src tests)
- type-check:     `make type-check`     (mypy src)
- run:            `make run`            (uvicorn src.main:app --reload, port 8000)
- docker-up:      `make docker-up`      (testnet stack + app-binance-testnet, the safe local default)
- docker-up-testnet: `make docker-up-testnet`  (testnet stack + app-binance-testnet)
- docker-up-live:    `make docker-up-live`     (live stack + app-binance-live)
- docker-up-both:    `make docker-up-both`     (testnet + live, full isolation)
- docker-down:    `make docker-down`
- build:          `make build`          (build the single `trading-engine:<sha>` image; see ADR-012)
- setup:          `make setup`          (install-dev + docker-up)

After any code change run `make lint && make type-check && make test-unit` at minimum.
Run `make test-integration` if you touched `src/services/event_bus/`, `src/execution/`,
`src/services/market_collector_service.py`, `src/data_operations/positions.py`,
`src/basket_discovery/`, or `src/services/trading_service.py`.

## Repo layout
```
docker-compose.yml          One-image compose: Binance + IBKR app stacks; shared Redis DB 0–3 (ADR-021); four TimescaleDB volumes. See ADR-012 + ADR-019.
docker-compose.prod.yml     Production compose: same one-image two-service split. See ADR-012.
Dockerfile                  Single shared build target → `trading-engine:<sha>`. Mode is in the env file, not the image (ADR-012).

src/
├── main.py                  FastAPI entry: build registry → start_all / stop_all
├── domain.py                Pydantic models (Signal, Position, Order, TickData, …)
├── models/                  Wire models (EventEnvelope)
├── services/                Long-lived Service subclasses + composition root
│   ├── application_builder.py   build_service_registry(settings)
│   ├── registry.py / service.py ServiceRegistry + Service ABC
│   ├── scheduler_service.py     SchedulerService (APScheduler + process pool)
│   ├── market_collector_service.py
│   ├── trading_service.py       Signal → execution → PositionCRUD sync
│   ├── position_monitor_service.py  SL/TP/holding-period risk closes
│   ├── basket_strategy_service.py   Johansen basket strategy (ADR-016/017)
│   ├── portfolio.py             Portfolio helpers (functions, not a Service)
│   ├── postgres_service.py / redis_service.py
│   ├── telegram_bot_service.py / telegram_notifier_service.py
│   └── event_bus/               Redis Streams bus
├── jobs/                    BaseJob + BasketDiscoveryJob + PositionReconcilerJob
├── strategies/              Strategy protocol + StrategyRegistry; ContinuousStrategy / JobStrategy; trend / llm / agent
├── agent_pipeline/          ADR-020/023 symbol map, screener, analyzer, IBKR futures map
├── sampling/                Shared scored-pool sampler (ADR-022 basket + ADR-020 agent)
├── execution/               Atomic multi-leg orders (exchange + paper)
├── basket_discovery/        Engine + models + universe/ funnel (job lives in src/jobs/)
├── telegram_bot/            Operator UI (commands, keyboards)
├── infra/                   exchange (binance), db (asyncpg), redis_client
├── data_operations/         PositionCRUD, discovered_baskets, pnl
├── llm/ / news/ / utils/    Supporting packages
tests/
├── unit/                    per-module unit tests
└── integration/             full-flow integration tests (gated by `integration` marker)
config/                      YAML config (`binance.yaml` / `ibkr.yaml` — strategies, execution, risk)
scripts/                     offline tools
alembic/                     schema migrations
docs/                        scope / design / TRACKER / HANDOFF / todo / adrs/
```

## Session protocol
- Session start: read `docs/HANDOFF.md` → `docs/todo.md` → this file → `docs/TRACKER.md`
- Session end:   update `docs/HANDOFF.md` per methodology §4, `docs/TRACKER.md` incrementally, refresh `docs/todo.md`
- Done gate:     methodology §6 (lint clean, tests pass, coverage ≥80% on changed lines, evidence linked)
- Full process:  `~/.claude/skills/methodology/SKILL.md`

## Project context
Event-driven Python service for statistical-arbitrage (Johansen baskets) and optional
trend/LLM strategies on Binance futures. Redis Streams for the event bus, async I/O
end to end, `PositionCRUD` as the position store, `PositionMonitorService` for risk
closes, and a Telegram bot as the operator interface. Primary failure mode to design
against: silent failures in execution (lose money).

For architectural depth see `docs/design.md`; for goals/SLOs see `docs/scope.md`; for
active work see `docs/TRACKER.md`; for session continuity see `docs/HANDOFF.md`.

## Docs
- Tasks:         `docs/TRACKER.md`
- Session plan:  `docs/todo.md`
- Handoff:       `docs/HANDOFF.md`
- Scope:         `docs/scope.md`
- Architecture:  `docs/design.md`
- ADRs:          `docs/adrs/`

## Conventions
- **Type hints required** for new public functions; `mypy src` must stay green (pre-existing errors in unrelated files are accepted; do not introduce new ones).
- **Async-first.** No sync I/O on the hot path (collectors, strategy ticks, execution).
- **Pytest markers:** `unit`, `integration`, `slow`, `redis`, `asyncio` — tag new tests.
- **Coverage:** source is `src/`; new strategy code targets ≥85% per `docs/scope.md` SLO.
- **Migrations:** schema changes require a new Alembic migration under `alembic/versions/`.
- **Secrets:** `.env` gitignored; `.env.example` / env templates stay redacted.
- **Pre-commit hooks** installed by `make install-dev`.
- **Don't write `CLAUDE.md` content** — if the old CLAUDE.md shim has drifted, fix this file and let the shim redirect.
- **Composition root only in the builder.** New long-lived wiring goes in `build_service_registry`; do not reintroduce a `Runner` orchestrator.

## Project-specific anti-patterns
- Adding sync I/O to a strategy or collector hot path.
- Bypassing the event bus to call another component directly — breaks audit/replay.
- Editing an accepted ADR in `docs/adrs/` instead of superseding with a new one.
- Mutating position state outside `PositionCRUD` / `TradingService` / `PositionMonitorService` close paths.
- Catching exceptions broadly in execution without logging and re-raising or routing to the position monitor.
- Marking a TRACKER task ✅ without the full evidence chain (PR + CI run + coverage % per methodology §6).
- Re-introducing a `src/event_bus/` package (removed in T-023; bring it back only with a new ADR that supersedes that decision).
- Re-introducing a `src/symbol_registry/` package or the orphan `symbols:added` / `symbols:removed` streams (removed in T-024 Path B; bring them back only with a new ADR that supersedes the T-024 decision).
- Re-introducing `src/runner.py` / a `Runner` orchestrator, or wiring lifecycle outside `ServiceRegistry` + `build_service_registry` (T-046). Re-introduce only with a new ADR.
- Re-introducing the deleted pair trading stack (`PairsStrategy`, `PairDiscoveryJob`, `pair_manager`, `discovered_pairs` writer path) without a new ADR that supersedes the post-refactor basket-primary posture.
- Bypassing `src/services/scheduler_service.py` (`SchedulerService`) to write directly to `AsyncIOScheduler` (ADR-008 D2: `SchedulerService` is the single writer; new scheduled work goes through `BaseJob` + `SchedulerService`).
- **Note:** the **basket** discovery job is **multi-instance by design** under [ADR-017](docs/adrs/adr-017-multi-instance-basket-strategy.md) D3 — `build_service_registry` registers one `BasketDiscoveryJob` per basket strategy name, with `job_id = f"basket_discovery:{strategy_name}"`. Re-introducing a *single* basket strategy as the only model requires a new ADR that supersedes ADR-017.
- Reaching into `BasketStrategyService` from `BasketDiscoveryJob` for keep/obsolete / discovery policy decisions — those live on the `baskets:updated` / `baskets:invalidate` event path (ADR-009 D1/D2, basket analogue). The job may hold a strategy reference **only** to gate on strategy running state before its DB demand checks.
- Bypassing the one-image two-env-files model by re-introducing any runtime mode switch (`switch_mode`, `Mode.TESTNET` / `Mode.LIVE`, `RunnerBusy`, `_mode_lock`, `/mode` command, per-mode double env vars, or per-mode Dockerfiles). Binding under [ADR-012](docs/adrs/adr-012-one-image-two-env-files.md) (supersedes ADR-011 § D1; preserves ADR-011 § D2–D8). Static-guard: `tests/unit/test_runner_no_switch_mode.py`.
- Reaching into strategy pause/running-mode state from non-strategy callers except via the Telegram → registry helpers (`run_full` / `run_exit_only` / `disarm_and_stop` / `stop_listening`). ADR-014's old `Runner.set_pause_level` dispatcher is gone with `Runner`; the semantic levels map to `Strategy` `RUNNING_FULL` / `RUNNING_EXIT_ONLY` / full shut. Re-introducing direct attribute reach-in for pause state requires a new ADR that supersedes ADR-014 for the post-Runner world.
- Treating the Telegram "⏹ Shut" path as anything other than a full-stop (`disarm_and_stop` / `stop_listening`) — partial pause is `run_exit_only` / related UI, not Shut (ADR-014 D4 intent retained).
- Mutating `dry_run` at runtime from any caller. The field is env-var-bound and **structurally immutable at runtime** per [ADR-015](docs/adrs/adr-015-dry-run.md) D1 + D5. Change only via `EXECUTION__DRY_RUN=true|false` in the env file + container restart.
- Per-strategy dry-run — `dry_run` is global by design (ADR-015 D1).
- Writing `stop_loss_pct` or `max_holding_period` into `Position.metadata` from outside the strategy — per [ADR-018](docs/adrs/adr-018-spread-based-stop-loss.md) D1 + D2 the strategy is the sole writer; `PositionMonitorService` is the sole reader (fallback to global config).
- Re-introducing a per-exchange image / `Dockerfile.ibkr`, a runtime `EXCHANGE` switch (`switch_exchange`, `set_exchange`, Telegram `/exchange` toggle), or any `self.exchange =` assignment outside `Settings` — binding under [ADR-019](docs/adrs/adr-19-multi-exchange-engine.md). `EXCHANGE=binance|ibkr` is a sibling of `MODE`, startup-only, env-var-bound. Static-guard: `tests/unit/test_no_runtime_exchange_switch.py`.
- Allocating capital to a mean-reversion basket found by blind screener/greedy search, or re-enabling Binance `basket_strategy_*` beyond dry-run on the strength of a knob change — binding under [ADR-029](docs/adrs/adr-029-structural-mean-reversion.md) D1/D2. Candidates need a named structural mechanism and must pass the [ADR-028](docs/adrs/adr-028-basket-walkforward-backtest.md) D6 OOS gate + D7 random null first.
- Setting `zscore_adverse_expansion` >= `zscore_stop - zscore_entry` — it can never fire before the absolute stop (ADR-029 D6).
- Adding a venue-specific discovery job (`IBKRBasketDiscoveryJob`, `BinanceBasketDiscoveryJob`, etc.) — binding under [ADR-017](docs/adrs/adr-017-multi-instance-basket-strategy.md) + [ADR-022](docs/adrs/adr-022-basket-universe-funnel.md). One `BasketDiscoveryJob` per strategy; venue differences are `universe/` builders + YAML config.
- Calling `TradingAgentsGraph.propagate` (or importing LangGraph) on strategy tick paths, collectors, or `TradingService`. Analysis belongs in `src/agent_pipeline/analyzer.py`, invoked only from `AgentStrategy` (JobStrategy) via `asyncio.to_thread` ([ADR-025](docs/adrs/adr-025-strategy-job-runtime.md)). Do not make `ContinuousStrategy` a mandatory `TickListener` again — tick-driven strategies opt in via the mixin.
- Re-introducing a paired `AgentScreenerJob` + `AgentStrategy(Service)` or an `AGENT_DECISIONS` apply hop — superseded by ADR-025 (`AgentStrategy` is one `JobStrategy`).
- Discovering strategies via `ServiceRegistry` + `isinstance(..., ContinuousStrategy)` / former `BaseStrategy` — use `StrategyRegistry` (ADR-025).
- Running Binance quant screener (`crypto_binance` / `equity_yahoo`) when `EXCHANGE=ibkr` — IBKR agent uses `futures_ibkr` (anomaly) or `equity_ibkr` (Finviz→IBKR qualify) only ([ADR-023](docs/adrs/adr-023-ibkr-futures-agent.md), [ADR-026](docs/adrs/adr-026-ibkr-equity-value-agent.md), [ADR-027](docs/adrs/adr-027-finviz-ibkr-equity-screen.md)).
- Using `FUT.US` / IB STK Market Scanner as the `equity_ibkr` universe — equity universe is Finviz then SMART STK qualify ([ADR-027](docs/adrs/adr-027-finviz-ibkr-equity-screen.md)).
- Using hardcoded `FUTURES_ROOTS` or YAML symbol lists as the IBKR production universe — use IBKR Market Scanner ([ADR-024](docs/adrs/adr-024-ibkr-scanner-universe.md)); catalog fallback only via `IBKR_SCANNER_FALLBACK=catalog`.

## Skills that auto-load
- `methodology` — process SSOT (DoD, handoff, PR checklist, branching, coverage) + templates
- `spec-first-development` — keep implementation anchored to scope/design/TRACKER
- `dev-guidelines` — shared Python coding standards: logging, package layout, models, component roles, composition root, utilities, config
- `git-workflow` — git mechanics: branches, worktrees, subagent fan-out, commits, rebase/merge, force-push safety, branch cleanup, tags. **Always confirm with the user before committing, pushing, or merging.**

Cite the methodology section by number (e.g. "methodology §6"); do not paraphrase the gates.
