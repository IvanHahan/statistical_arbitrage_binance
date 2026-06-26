# AGENTS.md

> **Operational pointer for AI agents working in this repo.**
> For process rules (handoff schema, DoD, coverage, branching, ADRs, etc.), see the
> `methodology` skill (`SKILL.md` at `~/.claude/skills/methodology/SKILL.md`).
> This file holds **project-specific facts only** — no duplication of process.
>
> **Filenames:** the project uses uppercase doc filenames (`SCOPE.md`, `DESIGN.md`, …)
> even though the methodology templates use lowercase. Honor the project's casing.

---

## Stack
- **Language / runtime:** Python 3.11+
- **Concurrency:** asyncio (single event loop; no sync I/O on the hot path)
- **Event bus:** Redis Streams (`src/streams/`)
- **Storage:** PostgreSQL 15 via asyncpg (source of truth) + Redis (live PnL, ephemeral state)
- **Exchange:** Binance Futures via `python-binance` `AsyncClient` + custom WS client
- **Scheduling:** APScheduler `AsyncIOScheduler` owned by `src/scheduler/Scheduler` (Runner is the only point that registers jobs; new scheduled work subclasses `BaseJob`); `ProcessPoolExecutor` for CPU-bound analysis
- **Web:** FastAPI on `main.py` (port 8000; `/health`, `/metrics`, `/ready`)
- **Migrations:** Alembic (`alembic/`)
- **Monitoring:** Prometheus counters/gauges/histograms in `src/monitoring/metrics.py`
- **Telegram UI:** Pyrogram-based bot in `src/telegram_bot/`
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
- docker-up:      `make docker-up`      (testnet stack + app-testnet, the safe local default)
- docker-up-testnet: `make docker-up-testnet`  (testnet stack + app-testnet)
- docker-up-live:    `make docker-up-live`     (live stack + app-live)
- docker-up-both:    `make docker-up-both`     (testnet + live, full isolation)
- docker-down:    `make docker-down`
- build:          `make build`          (build the single `trading-engine:<sha>` image; see ADR-012)
- setup:          `make setup`          (install-dev + docker-up)

After any code change run `make lint && make type-check && make test-unit` at minimum.
Run `make test-integration` if you touched `src/streams/`, `src/execution/`,
`src/market_collector/`, `src/position_manager/`, `src/pair_discovery/`, or `src/trade_manager.py`.

## Repo layout
```
docker-compose.yml          One-image, two-service dev compose: app-testnet (port 8000) + app-live (port 8001), both using the same `trading-engine` image, each with its own `env_file:` (`.env.testnet` / `.env.live`); plus the four shared infrastructure services (timescaledb-testnet/live, redis-testnet/live) and the two per-mode one-shot migration services. See ADR-012.
docker-compose.prod.yml     Production compose: same one-image two-service split, with separate env files per service (`.env.testnet.template` / `.env.live.template`). No nginx LB (blue/green canary pattern is less useful when the two services target different exchanges; per-mode canary in CI instead). See ADR-012.
Dockerfile                  Single shared build target. Produces the one `trading-engine:<sha>` image used by both `app-testnet` and `app-live` services. No per-mode Dockerfile (the `MODE` env var lives in the env file, not the image; see ADR-012 § D1 + D2).

src/
├── main.py              FastAPI entry point
├── runner.py            Orchestrator: ProcessPoolExecutor + lifecycle; registers jobs with the Scheduler
├── scheduler/           BaseJob + Scheduler (unified scheduler abstraction, see ADR-008)
├── domain.py            Pydantic models (Signal, Position, Order, TickData, …)
├── trade_manager.py     Signal → execution → position sync
├── portfolio_manager.py PnL aggregation per strategy/symbol
├── market_collector/    Stateless: Binance WS ingestion, tick validation, publishing
├── strategies/          Stateless: pair, basket (Johansen cointegration), trend, llm, price_tracker
├── execution/           Stateless: atomic multi-leg orders (exchange + paper)
├── pair_discovery/      engine + job (ProcessPoolExecutor) + models
├── streams/             Redis Streams publisher/consumer + parsers + stream-key constants
├── position_manager/    Stateful: hybrid (Redis live + PostgreSQL persist) + in-memory
├── risk_manager/        Stateful: stop-loss / take-profit / trailing / timeout
├── telegram_bot/        Stateless: operator UI (commands, keyboards, discovery flow)
├── infra/               exchange (binance), db (asyncpg pool), redis_client
├── data_operations/     DB CRUD: discovered_pairs, positions
├── llm/                 OpenAI client + parsers (LLM-assisted signal)
├── news/                RSS + tweet ingestion
├── monitoring/          Prometheus metric definitions
└── utils/               config, logging, exceptions
tests/
├── unit/                per-module unit tests
└── integration/         full-flow integration tests (gated by `integration` marker)
config/                  YAML configs (simulation.yaml, simulation_multivariant.yaml, prometheus.yml, grafana/)
scripts/                 offline tools (compute_pca_statistics, reset_database, run_simulation, …)
alembic/                 schema migrations
docs/                    SCOPE / DESIGN / TRACKER / HANDOFF / adrs/
```

## Session protocol
- Session start: read `docs/HANDOFF.md` → this file → `docs/TRACKER.md`
- Session end:   update `docs/HANDOFF.md` per methodology §4, `docs/TRACKER.md` incrementally
- Done gate:     methodology §6 (lint clean, tests pass, coverage ≥80% on changed lines, evidence linked)
- Full process:  `~/.claude/skills/methodology/SKILL.md`

## Project context
Event-driven Python service running statistical-arbitrage and trend-following strategies on
Binance futures/spot. Redis Streams for the event bus, async I/O end to end, a single stateful
Position Manager, and a Telegram bot as the operator interface. Primary failure mode to design
against: silent failures in execution (lose money) — see project anti-patterns below.

For architectural depth see `docs/DESIGN.md`; for project goals/SLOs see `docs/SCOPE.md`; for
active work see `docs/TRACKER.md`; for session-to-session continuity see `docs/HANDOFF.md`.

## Docs
- Tasks:         `docs/TRACKER.md`
- Handoff:       `docs/HANDOFF.md`
- Scope:         `docs/SCOPE.md`
- Architecture:  `docs/DESIGN.md`
- ADRs:          `docs/adrs/`
- Session plan:  not used — this project keeps the per-session plan inline in `HANDOFF.md` `## Active Task(s)`

## Conventions
- **Type hints required** for new public functions; `mypy src` must stay green (pre-existing errors in unrelated files are accepted; do not introduce new ones).
- **Async-first.** No sync I/O on the hot path (collectors, strategy ticks, execution).
- **Pytest markers:** `unit`, `integration`, `slow`, `redis`, `asyncio` — tag new tests.
- **Coverage:** source is `src/`; new strategy code targets ≥85% per `docs/SCOPE.md` SLO.
- **Migrations:** schema changes require a new Alembic migration under `alembic/versions/`.
- **Secrets:** `.env` gitignored; `.env.example` stays redacted.
- **Pre-commit hooks** installed by `make install-dev`.
- **Don't write `CLAUDE.md` content** — if the old CLAUDE.md shim has drifted, fix this file and let the shim redirect.

## Project-specific anti-patterns
- Adding sync I/O to a strategy or collector hot path.
- Bypassing the event bus to call another component directly — breaks audit/replay.
- Editing an accepted ADR in `docs/adrs/` instead of superseding with a new one.
- Modifying position state outside the Position Manager.
- Catching exceptions broadly in execution without logging and re-raising or routing to the risk manager.
- Marking a TRACKER task ✅ without the full evidence chain (PR + CI run + coverage % per methodology §6).
- Re-introducing a `src/event_bus/` package (removed in T-023; bring it back only with a new ADR that supersedes that decision).
- Re-introducing a `src/symbol_registry/` package or the orphan `symbols:added` / `symbols:removed` streams (removed in T-024 Path B; bring them back only with a new ADR that supersedes the T-024 decision).
- Bypassing `src/scheduler/Scheduler` to write directly to `AsyncIOScheduler` (ADR-008 D2: `Scheduler` is the single writer; new scheduled work goes through `BaseJob` + `Scheduler`).
- Re-introducing a per-strategy `PairDiscoveryJob` surface (multi-instance `Dict[str, PairDiscoveryJob]`; removed in T-025 / ADR-008 D3 — `PairDiscoveryJob` is a singleton with late-bound strategy; bring back only with a new ADR that supersedes ADR-008 D3). **Note:** this rule is *pair-specific*. The **basket** discovery job is **multi-instance by design** under [ADR-017](docs/adrs/adr-017-multi-instance-basket-strategy.md) D3 — `Runner` holds `Dict[str, BasketDiscoveryJob]` keyed by strategy name, with `job_id = f"basket_discovery:{strategy_name}"` (one job per `BasketStrategy` instance, one per basket size). The pair singleton rule does not apply to baskets; re-introducing a *single* basket strategy as the only model requires a new ADR that supersedes ADR-017.
- Reaching into `PairsStrategy` (or any other strategy) from `PairDiscoveryJob` — the job's view of "should I run?" is a DB query against `discovered_pair_crud.get_active_pairs(strategy_name)` (ADR-009 D1). The strategy's keep/obsolete decisions live in `on_discovered_pairs` and `cleanup_pairs` on the `pairs:updated` / `pairs:invalidate` events. Re-introducing `set_strategy` / `clear_strategy` / any `self._strategy` reach-in on the job requires a new ADR that supersedes ADR-009 D1/D3. (The basket job follows the same decoupling contract — each `BasketDiscoveryJob` gates on `discovered_basket_crud.get_active_baskets(strategy_type=name)` and never reaches into its `BasketStrategy`; mirrored from ADR-009 D1/D2 per ADR-016 D6 / ADR-017 D3.)
- Calling `crud.delete_pair` from the Telegram bot (or any non-strategy caller) — `delete_pair` is the hard-delete path reserved for the strategy's exit-only cleanup (`on_position_closed` / `on_pairs_invalidated` / `on_symbols_untradeable`) once the last open position closes. The bot must publish `pairs:invalidate`; the strategy then calls `crud.invalidate_pair` (soft delete: `UPDATE discovered_pairs SET expires_at = now() WHERE ...`) and runs `cleanup_pairs()`. This is the [ADR-013](docs/adrs/adr-013-manual-pair-invalidation.md) D3 propagation contract.
- Calling `crud.invalidate_pair` or `crud.save_pairs` from the Telegram bot or `PairDiscoveryJob` — `invalidate_pair` and `save_pairs` are strategy-side write paths. The bot is a pure publisher (`pairs:invalidate`); `PairDiscoveryJob` is read-only from `discovered_pairs` and only publishes `pairs:updated`. Re-introducing a direct DB mutation from the bot or the job requires a new ADR that supersedes ADR-009 D2 / ADR-013 D3.
- Re-introducing the `expiry_factor` formula on `DiscoveryConfig` (or any `lookback_hours * factor` expiry computation) — the binding field is `default_expiry_hours: float = 48.0` per [ADR-013](docs/adrs/adr-013-manual-pair-invalidation.md) D2. The legacy `expiry_factor` knob was removed in T-037b; reintroducing it requires a new ADR that supersedes ADR-013 D2.
- Bypassing the one-image two-env-files model by re-introducing `Runner.switch_mode` or any runtime mode flag (testnet/live, `Mode.TESTNET` / `Mode.LIVE`, `RunnerBusy`, `Runner._mode_lock`, `/mode` command, `handle_switch_mode` / `handle_mode_status` handlers, `_get_mode_label` keyboard helper, `[🧪 Testnet | 🔄 Switch to …]` keyboard row, per-mode `testnet_*` / `live_*` config pairs on `BinanceClientConfig` / `DatabaseConfig` / `RedisConfig`, per-mode `Dockerfile.testnet` / `Dockerfile.live`, per-mode `build-testnet` / `build-live` Makefile targets, or the per-mode `DATABASE__TESTNET_*` / `DATABASE__LIVE_*` / `REDIS__TESTNET_*` / `REDIS__LIVE_*` / `BINANCE_TESTNET_*` / `BINANCE_LIVE_*` env vars). The one-image two-env-files model is binding under [ADR-012](docs/adrs/adr-012-one-image-two-env-files.md) (which supersedes [ADR-011](docs/adrs/adr-011-one-image-per-mode.md) § D1 — the two-image model — but preserves ADR-011 § D2-D8: no runtime switch, single-set creds, Telegram UI cleanup, anti-pattern rule). The static-guard test `tests/unit/test_runner_no_switch_mode.py` enforces the no-runtime-switch invariant. Re-introducing the runtime mode switch, the per-mode double env vars, or the per-mode Dockerfiles requires a new ADR that supersedes ADR-011 + ADR-012.
- Reaching into `strategy.pause_level` (or calling `strategy.set_pause_level(...)` / `strategy.pause_entries()` / `strategy.resume()` directly) from the Telegram bot, the runner's old pause path, or any non-strategy caller — the single dispatcher is `Runner.set_pause_level(name, level)` per [ADR-014](docs/adrs/adr-014-pause-levels.md) D1 + D3. Strategies that do not implement `set_pause_level` (e.g. `trend_strategy`, `multivariant_strategy`) are silently skipped by the dispatcher; reach-in via the `pause_level` attribute would bypass that guard. Re-introducing direct strategy-state reach-in for the pause-level state requires a new ADR that supersedes ADR-014 D1/D3.
- Treating the new "⏹ Shut" Telegram path as anything other than a wrapper around the existing `Runner.pause_strategy(name)` full-stop (consumer off + pair-discovery job paused) — per [ADR-014](docs/adrs/adr-014-pause-levels.md) D4 the submenu's "Shut" row is a two-tap confirm that delegates to the existing `pause_strategy` path, not a new full-stop path. The new `Runner.set_pause_level(name, level)` is for the *partial*-pause levels only (`PauseLevel.ENTRIES` / `PauseLevel.ENTRIES_AND_EXITS`); the "completely shut" semantic is owned by `Runner.pause_strategy` and changing it requires a new ADR.
- Mutating `dry_run` at runtime from any caller (e.g. the Telegram bot, the strategies, the position manager, the position reconciler, the runner, the engine). The field is env-var-bound and **structurally immutable at runtime** per [ADR-015](docs/adrs/adr-015-dry-run.md) D1 + D5 — there is no `set_dry_run` setter on any component, no `Runner.set_dry_run` dispatcher, no Telegram UI, no flip-ON guard. The only way to change dry-run is to edit the env file (`EXECUTION__DRY_RUN=true|false` in `.env.testnet` / `.env.live`) and restart the container. Re-introducing a runtime-mutation path requires a new ADR that supersedes ADR-015 D1 + D5.
- Per-strategy dry-run (a `dry_run` field on individual strategies, or a per-strategy flag in the strategies keyboard) — the `dry_run` flag is global by design per [ADR-015](docs/adrs/adr-015-dry-run.md) D1. It binds from `EXECUTION__DRY_RUN` (a single global) and is startup-only, mirroring the `MODE` env-var pattern from ADR-011 § D2 / ADR-012. Per-strategy dry-run would need a new ADR that supersedes ADR-015 D1.
- Writing `stop_loss_pct` or `max_holding_period` into `Position.metadata` from outside the strategy (e.g. the risk manager, the Telegram bot, the runner) — per [ADR-018](docs/adrs/adr-018-spread-based-stop-loss.md) D1 + D2 the strategy is the sole writer of per-position risk thresholds; the risk manager is the sole reader (reads from metadata; falls back to global config for positions that lack the field). Re-introducing a non-strategy writer requires a new ADR that supersedes ADR-018 D1/D2.

## Skills that auto-load
- `methodology` — process SSOT (DoD, handoff, PR checklist, branching, coverage) + templates
- `spec-first-development` — keep implementation anchored to SCOPE/DESIGN/TRACKER
- `dev-guidelines` — pre-implementation: classify work, branch correctly, green test baseline
- `git-workflow` — git mechanics: branches, worktrees, subagent fan-out, commits, rebase/merge, force-push safety, branch cleanup, tags. **Always confirm with the user before committing, pushing, or merging.**

Cite the methodology section by number (e.g. "methodology §6"); do not paraphrase the gates.
