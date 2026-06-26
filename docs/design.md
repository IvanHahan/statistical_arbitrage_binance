# System Design Document

**Project:** Statistical Arbitrage Trading Bot (Binance)
**Version:** 2.13
**Last Updated:** 2026-06-26

---

## 0. Decision Log

Binding architectural decisions are recorded as ADRs in
`docs/adrs/`. Per methodology §14, an accepted ADR is immutable; to
change a decision, write a new ADR that supersedes the old one and
update this log.

| ID | Title | Status |
|---|---|---|
| [ADR-001](adrs/adr-001-pair-discovery-algorithm.md) | Pair discovery algorithm | Accepted |
| [ADR-002](adrs/adr-002-runtime-pair-updates.md) | Runtime pair update strategy | Accepted |
| [ADR-003](adrs/adr-003-auto-discovery-vs-manual.md) | Auto-discovery vs manual discovery modes | Accepted |
| [ADR-004](adrs/adr-004-position-reconciler-policy.md) | Position reconciler: detect + alert only, read via `BasePositionManager` | Accepted |
| [ADR-005](adrs/adr-005-binance-config-unification.md) | Binance config unification (single `Settings.binance`, `env_nested_delimiter = "__"`, placeholder guard, locked + idempotent `switch_mode`) | Accepted |
| [ADR-006](adrs/adr-006-two-stack-testnet-live.md) | Two-stack testnet/live infrastructure (separate Docker containers per mode; per-mode host/port pairs on `DatabaseConfig` / `RedisConfig`; `Runner.switch_mode` flips host/port, not name) | Accepted |
| [ADR-007](adrs/adr-007-telegram-notify-stream.md) | Outbound operator notifications travel via the `telegram:notify` Redis Stream (single consumer = the Telegram bot); deletes the three duplicated `_notify_telegram` direct-call helpers in `trade_manager` / `pair_discovery.job` / `position_reconciler.job` | Accepted |
| [ADR-008](adrs/adr-008-unified-scheduler.md) | Unified scheduler abstraction — one `BaseJob` + one `Scheduler` (private `AsyncIOScheduler`); `PairDiscoveryJob` is a singleton with late-bound strategy; new scheduled work subclasses `BaseJob` and registers via `Scheduler` | Accepted |
| [ADR-009](adrs/adr-009-pair-discovery-decoupling.md) | `PairDiscoveryJob` gates on the DB (queries `discovered_pair_crud.get_active_pairs(strategy_name)`), not the strategy; `PairsStrategy` is the sole writer to `discovered_pairs` (persist on `pairs:updated`, cleanup in `cleanup_pairs`); job loses the `strategy` constructor arg + the `set_strategy` / `clear_strategy` mutators and never calls `save_pairs`; universe config moves from `PairSourceConfig` to `DiscoveryConfig`. Amends ADR-008 D3 (singleton stays; late-binding strategy reference goes away) | Accepted |
| [ADR-010](adrs/adr-010-reconciler-per-symbol-netting.md) | Position reconciler compares per-symbol net qty, not per-(symbol, side); `_aggregate_db_positions` / `_aggregate_exchange_positions` return `Dict[str, float]` of signed net (LONG=+, SHORT=-, zero-net dropped); `Discrepancy.db_qty` / `exchange_qty` are absolute magnitudes, `side` is the sign of the net; dedup key keeps `(type, symbol, side)` shape across sign flips | Accepted |
| [ADR-011](adrs/adr-011-one-image-per-mode.md) | One image per mode (original two-image model — superseded § D1 only by ADR-012; § D2-D8 binding): two static-mode images `app-testnet` + `app-live`; no `Runner.switch_mode` / `Mode` enum / `RunnerBusy` / `_mode_lock`; per-mode `BinanceClientConfig` / `DatabaseConfig` / `RedisConfig` collapse to single direct fields; per-mode `TelegramConfig` (later redesigned to 4 single-set fields in `c6549e5`); Telegram UI drops the mode indicator + switch button + `/mode` command; static-guard test `tests/unit/test_runner_no_switch_mode.py` enforces the no-runtime-switch invariant. Supersedes ADR-005 § D4 (locked + idempotent `switch_mode`) and ADR-006 § D3 + § D4 (`Runner.switch_mode` host/port flip + testnet default); ADR-006 § D1 (two-stack topology) is preserved unchanged. **§ D1 superseded by ADR-012** (one image, two env files; the two-image model was over-claimed for an image that differs only by `MODE`) | Superseded by [ADR-012](adrs/adr-012-one-image-two-env-files.md) |
| [ADR-012](adrs/adr-012-one-image-two-env-files.md) | One image, two env files (binding for the deploy-visible change): single `trading-engine:<sha>` image used by both `app-testnet` and `app-live` services; per-service `env_file:` (`.env.testnet` / `.env.live`) carries `MODE=testnet|live` + the service's creds; `Dockerfile` is unchanged (no per-mode Dockerfile); `make build` produces the single image (no `build-testnet` / `build-live`); `migration` service split into `migration-testnet` + `migration-live` (one per mode); `docker-compose.prod.yml` blue/green → testnet/live, drop nginx LB, drop per-mode double env vars. Supersedes ADR-011 § D1 only; ADR-011 § D2-D8 + ADR-006 § D1 (two-stack topology) are preserved unchanged. **The env file is the identity, not the image** | Accepted |
| [ADR-013](adrs/adr-013-manual-pair-invalidation.md) | Manual pair invalidation (Telegram) + 48h default expiry. New `📋 Pairs` submenu under Status with a per-active-pair `🚫 Invalidate` button (two-tap confirm); bot is a pure publisher (`pairs:invalidate` Redis-stream event) — it never calls `crud.invalidate_pair` or `crud.delete_pair`; `PairsStrategy` consumes the event and calls `crud.invalidate_pair` (soft delete: `UPDATE … SET expires_at = now() WHERE …` — reuses the existing `expires_at` field; no new column). `DiscoveryConfig.default_expiry_hours: float = 48.0` replaces the `lookback_days * expiry_factor` formula; `PairsStrategy` consumes the invalidate event via a `PairInvalidateListener` mixin (ADR-009 D1/D2 preserved: job never reaches into strategy and never writes to `discovered_pairs`). | Accepted |
| [ADR-014](adrs/adr-014-pause-levels.md) | Multi-level pause for `PairsStrategy`. New `PauseLevel` enum (`NONE` / `ENTRIES` / `ENTRIES_AND_EXITS`) orthogonal to `is_listening`; consumer keeps running in all levels (so `PriceTracker` deques keep accumulating — the "I won't lose the accumulated prices" property). `Runner.set_pause_level(name, level)` is the single dispatcher (the bot is forbidden from reaching into `strategy.pause_level`); risk manager stays armed in all states (SL/TP/timeout still fire — protects capital); pair discovery job keeps running in partial-pause states (operator resumes into a fresh pair set). Telegram UI: per-pair submenu with 3 explicit pause options (`⏸️ Pause new entries` / `⏸️ Pause entries+exits` / `⏹ Shut`) + per-strategy 3-way button (`⏸ Pause…` / `▶️ Resume` / `🔧 Change pause`); the existing `Runner.pause_strategy` is the "⏹ Shut" full-stop path and is unchanged. | Accepted |
| [ADR-015](adrs/adr-015-dry-run.md) | Dry-run mode (env-var-bound, live data, no orders, no persistence). New `dry_run: bool = False` field on `ExecutionConfig` (orthogonal to `execution_mode`; binds from `EXECUTION__DRY_RUN` env var or `execution: {dry_run: true}` in the YAML — startup-only, no runtime mutation). Composes with `execution_mode`: `exchange + dry_run=true` is the new "live data, no orders" mode; `exchange + dry_run=false` is the current real-live default; `paper + dry_run=true` is a self-contained simulation with `[DRY-RUN]` log markers; `paper + dry_run=false` is the current `paper` default. Execution engine is the order-placement boundary (`_execute_leg` / `_rollback` short-circuit on `dry_run=true`; fabricate `Order` with `order_id="DRYRUN-<uuid>"` + `avg_price` from `leg.price` or a `bookTicker` pull; loud startup banner). Position manager is the persistence boundary (`create_position` / `close_position` / `_store_pnl_in_redis` / `_cleanup_redis_pnl` short-circuit on `dry_run=true`; build the `Position` in memory; publish `positions:opened` / `positions:closed` events normally). `PositionReconcilerJob` skips alert publishing on `dry_run=true`. Risk manager stays armed in all states (SL/TP/timeout logs still fire — the operator sees the "would-have-fired" log lines). **No `Runner.set_dry_run` dispatcher; no `set_dry_run` setter on any component; no Telegram UI; no flip-ON guard** — the no-runtime-mutation invariant is structural and is pinned by `tests/unit/test_runner_no_runtime_dry_run.py`. The operator changes dry-run by editing the env file and restarting the container (mirrors the `MODE` startup-only pattern from ADR-011 § D2 / ADR-012). New `dry_run_simulated_orders{side,symbol}` Prometheus counter (exposed via `/metrics`; non-zero only in dry-run). No DB migration; no new column; no new Redis stream; no new module under `src/`; no per-strategy dry-run (global only). | Accepted |
| [ADR-016](adrs/adr-016-basket-strategy-johansen.md) | Basket Strategy — Johansen cointegration (replaces PCA-on-returns). Rewrite `MultivariantStrategy` → `BasketStrategy` from scratch as the N-asset generalization of the pair strategy. D1: Johansen cointegration (Path A) over PCA-on-returns (Path B) — mean-reversion guaranteed by construction; return-horizon bug eliminated structurally (cointegration uses price levels, not returns); one mental model across both strategies. D2: k=3 triples with correlation pre-screen (k=4 deferred). D3: live spread = `w · log(prices)` price-level, z-scored against discovery-time mean/std; one spread per basket (strongest cointegrating relation); no per-PC max. D4: sizing contract — `TradeManager` honors `ratio` as relative leg weight (`|ratio_i|/Σ|ratio_j| × notional`, not `notional/len(legs)`); applies to all strategies emitting `ratio` including `PairsStrategy` (fixes a latent pair-strategy dollar-neutrality bug). D5: rename `MultivariantStrategy` → `BasketStrategy` + file/config/test/script renames; old PCA code + `PCABasketStatistics` domain models deleted (re-introducing PCA-on-returns needs a new ADR). D6: `BasketDiscoveryJob` mirrors `PairDiscoveryJob` (ADR-008 `BaseJob`; ADR-009 D1/D2 mirrored for baskets); new `discovered_baskets` table + CRUD + Alembic migration; new `baskets:updated`/`baskets:invalidate` streams; Johansen pipeline (correlation pre-screen → Johansen trace test → extract `w` → half-life on `w·log(prices)` → composite rank). **§ D6 singleton statement superseded by ADR-017.** | Accepted |
| [ADR-017](adrs/adr-017-multi-instance-basket-strategy.md) | Multi-instance `BasketStrategy` — one instance per basket size (k = 3, 5, 7, 10) in one process. D1: names follow `basket_strategy_<size>` convention, recognized by prefix (`name == "basket_strategy" or name.startswith("basket_strategy")`); unique, ≤50 chars. D2: `strategy_name` is set as an instance attribute by the runner (dict key is SSOT); class attr stays as default — the pipeline already isolates by `strategy_name` (signals `signals:{strategy}`, positions `strategy_type`, discovered baskets `strategy_type`, Telegram keyboard iteration) so multi-instance isolation is automatic once the name is per-instance. D3: one `BasketDiscoveryJob` per basket strategy (multi-instance); `job_id = f"basket_discovery:{strategy_name}"`; runner holds `Dict[str, BasketDiscoveryJob]` — **supersedes ADR-016 § D6's singleton statement** (D1-D5 + the `BaseJob`/DB-gate/strategy-writer contract preserved). D4: per-name discovery config `basket_discoveries: Dict[str, BasketDiscoveryConfig]` keyed by strategy name (each size carries its own `basket_size` + `universe` + thresholds — required because the `combinations(universe, basket_size)` explosion forces a smaller universe for larger k). D5: no DB migration / no new stream keys / no new column — isolation is name-keyed end to end. D6: Telegram needs no core code changes (generic `runner.strategies` iteration); prerequisite fix fills the ADR-016 wiring gap by registering `BASKETS_UPDATED`/`BASKETS_INVALIDATE` listeners in `Runner._register_all_callbacks`. | Accepted |
| [ADR-018](adrs/adr-018-spread-based-stop-loss.md) | Per-pair/basket stop-loss and max-holding-period from spread variance. D1: risk manager reads `stop_loss_pct` and `max_holding_period` from `Position.metadata` (fallback to global config). D2: strategies stamp per-position risk thresholds in Signal metadata at position-open. D3: `PairsStrategy` computes `stop_loss_pct = stop_loss_spread_multiplier × live_std_spread / avg_entry_price` and `max_holding_period = half_life_multiplier × half_life_hours × 3600` (new config fields). D4: `BasketStrategy` computes `stop_loss_pct = stop_loss_spread_multiplier × discovery_spread_std / avg_basket_price`. D5: no DB migration, no new streams — metadata-only. D6: pairs use live `std_spread` (strategy-recomputed), baskets use discovery `spread_std`. | Proposed |

---

## 1. Architecture Overview

Event-driven, layered architecture with Redis Streams messaging and async processing:

**Flow:** Exchange → Market Collector → Strategy → Execution Engine → Position Manager  
**Monitoring:** Position Manager provides position state queries for external monitoring

**Principles:**
- Stateless (scalable): Market Collectors, strategies, execution engine
- Stateful (single instance): Position Manager
- Event-driven via Redis Streams (audit, replay, decoupling)
- Fail-safe: Atomic multi-leg orders with concurrent leg execution, automatic rollback on partial failure
- Async-first: All I/O operations are async for high throughput

### System Architecture Diagram

```
                                    ┌─────────────────┐
                                    │    Operator     │
                                    │  (Human Trader) │
                                    └────────┬────────┘
                                             │
                          Commands/Queries    │    Alerts/Status
                                             ▼
                                    ┌─────────────────┐
                                    │  Telegram Bot   │
                                    │  (Manual Ctrl)  │
                                    └────────┬────────┘
                                             │
                                             ▼
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                                      TRADING BOT (Docker)                                    │
│                                                                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐    │
│  │                                 FASTAPI APP (main.py)                                │    │
│  │  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐                              │    │
│  │  │  GET /health │  │ GET /metrics │  │  GET /ready  │  ← Prometheus scrapes       │    │
│  │  │  (Liveness)  │  │ (Prometheus) │  │ (Readiness)  │                              │    │
│  │  └──────────────┘  └──────────────┘  └──────────────┘                              │    │
│  └─────────────────────────────────────────────────────────────────────────────────────┘    │
│                                             │                                                │
│                                             ▼                                                │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐    │
│  │                              RUNNER (orchestrator)                                   │    │
│  │                    ┌─────────────┐     ┌─────────────┐     ┌─────────────┐          │    │
│  │                    │   startup   │────▶│    run      │────▶│  shutdown   │          │    │
│  │                    │  (preload)  │     │ (eventloop) │     │  (cleanup)  │          │    │
│  │                    └─────────────┘     └─────────────┘     └─────────────┘          │    │
│  └─────────────────────────────────────────────────────────────────────────────────────┘    │
│                                             │                                                │
│         ┌───────────────────────────────────┼───────────────────────────────────┐            │
│         │                                   │                                   │            │
│         ▼                                   ▼                                   ▼            │
│  ┌─────────────┐                    ┌─────────────┐                      ┌─────────────┐     │
│  │  MARKET     │                    │  STRATEGY   │                      │  POSITION   │     │
│  │  COLLECTOR  │                    │   LAYER     │                      │   MANAGER   │     │
│  │  (Stateless)│                    │ (Stateless) │                      │  (Stateful) │     │
│  └──────┬──────┘                    └──────┬──────┘                      └──────┬──────┘     │
│         │                                  │                                   │            │
│  ┌──────┴──────┐                    ┌──────┴──────┐                      ┌──────┴──────┐     │
│  │ WebSocket   │                    │ ┌─────────┐ │                      │ ┌─────────┐ │     │
│  │   Client    │◄───────────────────│ │  Pair   │ │                      │ │ Hybrid  │ │     │
│  │             │   Price ticks      │ │Strategy │ │                      │ │  (Live  │ │     │
│  │ ┌─────────┐ │   via callbacks    │ │(2 legs) │ │  ┌──────────────┐   │ │  + PG)  │ │     │
│  │ │  Reconn │ │                    │ └─────────┘ │  │              │   │ └─────────┘ │     │
│  │ │ Backoff │ │                    │ ┌─────────┐ │  │   EXECUTION  │   │      │      │     │
│  │ │CircuitBr│ │                    │ │Multivari│ │  │    ENGINE    │   │ ┌────┴────┐ │     │
│  │ └─────────┘ │                    │ │(3-10leg)│ │◄─┤  (Stateless) ├───┤ │ InMem   │ │     │
│  │ ┌─────────┐ │                    │ └─────────┘ │  │              │   │ │(Backtest)│ │     │
│  │ │  Price  │ │                    │ ┌─────────┐ │  │ ┌──────────┐ │   │ └─────────┘ │     │
│  │ │ Tracker │ │                    │ │  Trend  │ │  │ │  Atomic  │ │   │ ┌─────────┐ │     │
│  │ │(EMA,OHLC│ │                    │ │(1 leg)  │ │  │ │ Multi-Leg│ │   │ │Persisten│ │     │
│  │ └─────────┘ │                    │ └─────────┘ │  │ │   Exec   │ │   │ │  (Legacy)│ │     │
│  │ ┌─────────┐ │                    │ ┌─────────┐ │  │ └──────────┘ │   │ └─────────┘ │     │
│  │ │Validator│ │                    │ │   LLM   │ │  │ ┌──────────┐ │   └─────────────┘     │
│  │ │(Anomaly)│ │                    │ │Strategy │ │  │ │  Rollback│ │                         │
│  │ └─────────┘ │                    │ └─────────┘ │  │ │  on Fail │ │                         │
│  └─────────────┘                    └─────────────┘  │ └──────────┘ │                         │
│         │                                  │          └──────────────┘                         │
│         │                                  │                    ▲                              │
│         │           ┌──────────────────────┘                    │                              │
│         │           │    Signal (OPEN/CLOSE, legs, ratios)     │                              │
│         │           └──────────────────────▶│                   │                              │
│         │                                   │   ExecutionResult │                              │
│         │                                   └───────────────────┘                              │
│         │                                                                                      │
│         │    ┌─────────────────────────────────────────────────────────────────────────┐       │
│         └───▶│                     REDIS STREAMS (Event Bus)                          │       │
│              │  ┌────────────────┐  ┌────────────────┐  ┌────────────────┐             │       │
│              │  │market:tickers  │  │signals:*       │  │execution:resul │             │       │
│              │  │ (price ticks)  │  │ (trade signals)│  │  (fill results)│             │       │
│              │  └────────────────┘  └────────────────┘  └────────────────┘             │       │
│              └─────────────────────────────────────────────────────────────────────────┘       │
│                                             │                                                  │
│  ┌──────────────────────────────────────────┼──────────────────────────────────────────┐     │
│  │                                          │                                          │     │
│  ▼                                          ▼                                          ▼     │
│  ┌─────────────┐                    ┌─────────────┐                      ┌─────────────┐     │
│  │    REDIS    │                    │  RISK MGR   │                      │ PORTFOLIO   │     │
│  │    (KV)     │                    │             │                      │   MGR       │     │
│  │             │                    │ ┌─────────┐ │                      │             │     │
│  │ ┌─────────┐ │                    │ │Stop-Loss│ │                      │ ┌─────────┐ │     │
│  │ │ Live PnL│ │◄───────────────────│ │Trailing │ │                      │ │PnL/Strat│ │     │
│  │ │Position │ │    PnL updates     │ │ Take-Pr │ │                      │ │PnL/Symb │ │     │
│  │ │  State  │ │    (100s/sec)      │ │ Timeout │ │                      │ └─────────┘ │     │
│  │ └─────────┘ │                    │ └─────────┘ │                      └─────────────┘     │
│  │ ┌─────────┐ │                    │   emits FORCE_CLOSE signals                          │
│  │ │OHLCV   │ │                    └────────────────────────────────────────────────────────│
│  │ │ Cache   │ │                                                                             │
│  │ └─────────┘ │                                                                             │
│  └─────────────┘                                                                             │
│         │                                                                                    │
│         │    Position creation / final PnL                                                   │
│         └──────────────────────────────────────────────────────────────────▶                 │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐     │
│  │                           POSTGRESQL (ACID Source of Truth)                          │     │
│  │  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐             │     │
│  │  │   positions  │  │position_legs │  │pca_statistics│  │  backtests   │             │     │
│  │  │  (lifecycle) │  │   (per leg)  │  │(pre-computed)│  │   (results)  │             │     │
│  │  └──────────────┘  └──────────────┘  └──────────────┘  └──────────────┘             │     │
│  │  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐                               │     │
│  │  │discovered_pai│  │   trades     │  │    audit     │                               │     │
│  │  │    rs        │  │  (history)   │  │    log       │                               │     │
│  │  └──────────────┘  └──────────────┘  └──────────────┘                               │     │
│  └─────────────────────────────────────────────────────────────────────────────────────┘     │
│                                                                                              │
└─────────────────────────────────────────────────────────────────────────────────────────────┘
         ▲                                          ▲
         │                                          │
         │            ┌─────────────────────────────┘
         │            │
┌────────┴────────┐   │   ┌─────────────────────────────┐
│  BINANCE FUTURES │   │   │   OFFLINE COMPUTATION       │
│   (Exchange)     │   │   │                             │
│                  │   │   │  ┌───────────────────────┐  │
│  ┌─────────────┐ │   │   │  │compute_pca_statistics │  │
│  │ WebSocket   │─┘   │   │  │   (weekly/monthly)    │  │
│  │   Stream    │     │   │  └───────────────────────┘  │
│  └─────────────┘     │   │  ┌───────────────────────┐  │
│  ┌─────────────┐     │   │  │validate_pca_statistics│  │
│  │  REST API   │─────┘   │  └───────────────────────┘  │
│  │             │         │  ┌───────────────────────┐  │
│  └─────────────┘         │  │ compare_pca_statistics│  │
│                          │  └───────────────────────┘  │
│                          └─────────────────────────────┘
│
│  External Data Sources (optional):
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐
│  │   RSS Feeds │  │   Twitter   │  │  News APIs  │
│  │   (news/)   │  │   (news/)   │  │   (llm/)    │
│  └─────────────┘  └─────────────┘  └─────────────┘
└────────────────────────────────────────────────────────┘
```

**Legend:**
- `───▶` = Data flow / control flow
- `◄───` = Bidirectional or callback flow
- Boxes with sub-boxes = Component with internal modules
- `(Stateless)` = Horizontally scalable, no local state
- `(Stateful)` = Single instance, maintains authoritative state

---

## 2. Components

### Market Data Collector (Stateless)
WebSocket-based real-time market data ingestion.
- Handles reconnection with exponential backoff
- Validates data and detects anomalies
- Publishes to Redis Streams and triggers registered callbacks
- Supports multiple symbols per collector instance

### Strategy Layer (Stateless)

Base strategy interface with async processing. Strategies consume market data and generate signals atomically.

**PairArbitrageStrategy (Pairs Trading):**
- Monitors spread between two correlated assets using EMA-smoothed prices
- Z-score = (current_spread - mean_spread) / std_spread
- Entry: |z-score| > entry_threshold AND expected_profit > commission costs
- Exit: |z-score| < exit_threshold OR max_holding_period exceeded
- Validates correlation threshold before trading
- Output: `Signal(OPEN/CLOSE)` with multi-leg atomic execution
- **Pair Discovery (NEW):** Supports runtime pair updates via `on_discovered_pairs()` from `PairDiscoveryEngine`. `PairsStrategy` is the sole writer to `discovered_pairs`; `PairDiscoveryJob` is read-only. Discovered pairs have an expiry time; after expiry, no new positions open but existing positions continue to exit normally. `cleanup_pairs()` runs periodically (and on lifecycle events) to drop expired pairs that have no open positions. Auto-discovery mode available for fully automated pair rotation.



**MultivariantStategyArbitrageStrategy (Multivariate Arbitrage):**
- Monitors price relationships across 3-5 correlated assets using pre-computed PCA statistics
- **Statistical Model (Offline Pre-Computation):**
  - Statistics computed offline via `scripts/compute_pca_statistics.py` on historical data (weeks/months)
  - Pre-computed & stored: eigenvectors, eigenvalues, historical z-score distributions (mean/std)
  - Updated periodically (e.g., weekly/monthly) by re-running script
  - **Live Bot Operation:** Load pre-computed stats, project live prices onto eigenvectors
  - Compute z-score of principal components using pre-computed mean/std: z_i = (PC_i - mean_PC_i) / std_PC_i
  - Entry signal when any |z_i| > entry_threshold (e.g., 2.0) and expected_profit > commission
  - Exit signal when |z_i| drops below exit_threshold (0.5) or max_holding_period exceeded
- **Pre-Computed Statistics Storage:**
  - Format: JSON file or PostgreSQL table with basket_id, eigenvectors, eigenvalues, z_score_stats
  - Content: eigenvectors (for projection), historical z-score mean/std (for normalization), variance explained
  - Lifecycle: Compute once, load on bot startup, update on schedule via separate script
- **Multi-Leg Position:**
  - Asset basket (e.g., BTCUSDT, ETHUSDT, BNBUSDT) with hedge ratios from pre-computed eigenvectors
  - Long overvalued assets, short undervalued assets (or vice versa based on component direction)
  - Hedge ratios scale position sizes: legs_quantities = eigenvector × basket_capital / basket_price
  - Total position legs: 3-10 assets (depending on basket size)
- **Validation:**
  - Minimum correlation between assets (e.g., 0.6) from historical data
  - Variance explained by first 2-3 components > 70% (from pre-computed stats)
  - No single asset dominates (max component weight < 50%)
  - Statistics must exist and be fresh (e.g., <30 days old)
- **Output:** `Signal(OPEN/CLOSE)` with 3-10 legs, hedge ratios from eigenvectors

**PairDiscoveryEngine (Pair Selection — NEW):**
- Discovers cointegrated trading pairs from a universe of assets via historical OHLCV
- **Algorithm Pipeline:**
  1. Correlation screening on log-returns (filter: min_correlation)
  2. ADF cointegration test on OLS spread (filter: max_adf_pvalue)
  3. Half-life estimation via AR(1) on spread (filter: min/max_half_life_hours)
  4. Ranking by composite score: `correlation * (1 - adf_pvalue) / half_life`
- **Discovery Modes:**
  - Manual: Triggered via Telegram bot (`/discover_pairs`), user selects pairs from ranked list
  - Auto: `PairDiscoveryJob` scheduled by APScheduler's `AsyncIOScheduler`, runs on `ProcessPoolExecutor` for CPU-bound analysis
- **Pair Expiry:** Pairs expire after `default_expiry_hours` from `discovered_at` (default 48h, set in `DiscoveryConfig`; see ADR-013 D2). The legacy `expiry_factor` formula (`lookback_hours * expiry_factor`) is gone — `default_expiry_hours` is an absolute cap, independent of the analysis `lookback_days` knob. After expiry, new entries blocked but existing positions continue to exit normally.
- **Pair Lifecycle (manual + auto):** Auto-discovery publishes `pairs:updated`; `PairsStrategy.on_discovered_pairs` persists rows via `crud.save_pairs()` and updates its in-memory `_pairs` map. A pair is active while `expires_at > now()`; the hot entry path uses `_is_pair_active()` against in-memory state with no DB call. `cleanup_pairs()` runs periodically (throttled inside `on_tick`) and on lifecycle events (`on_position_closed`, `on_pairs_invalidated`, `on_symbols_untradeable`, `on_discovered_pairs`) to drop expired pairs that have no open positions; pairs with open positions are kept as exit-only. Manual invalidation (Telegram `📋 Pairs` → `🚫 Invalidate` per ADR-013 D3) publishes `pairs:invalidate`; the strategy consumes it, calls `crud.invalidate_pair` to set `expires_at = now()`, and then runs `cleanup_pairs()`. The next auto-discovery `save_pairs` cycle wipes invalidated rows. The operator cannot accidentally delete a row with open positions.
- **Integration:** Runner schedules PairDiscoveryJob → job fetches data → submits analysis to ProcessPoolExecutor → publishes `pairs:updated` + `discovery:completed` events → PairsStrategy and SymbolRegistry consume events

**TrendStrategy (Trend Following):**
- Follows market trends using momentum indicators on a single asset
- **Technical Indicators:**
  - EMA Crossover: Fast EMA (12-period) vs Slow EMA (26-period) for trend direction
  - RSI (14-period): Relative Strength Index for overbought/oversold filtering
  - ADX (14-period): Average Directional Index for trend strength confirmation
  - ATR (14-period): Average True Range for volatility-based position sizing
- **Entry Logic (all conditions must be met):**
  - LONG: Fast EMA > Slow EMA (uptrend) + RSI < 70 (not overbought) + ADX > 25 (strong trend)
  - SHORT: Fast EMA < Slow EMA (downtrend) + RSI > 30 (not oversold) + ADX > 25 (strong trend)
  - n_active_positions < max_positions
- **Exit Logic (any condition triggers exit):**
  - Stop-loss: Price crosses ATR-based stop (2× ATR from entry)
  - Take-profit: Price reaches ATR-based target (3× ATR from entry)
  - Trailing stop: Price retraces 2% from highest (long) or lowest (short) since entry
  - Trend reversal: EMA crossover in opposite direction
  - Timeout: max_holding_period exceeded (default 24 hours)
- **Risk Management:**
  - ATR-based position sizing adjusts for volatility
  - Trailing stop locks in profits while allowing trend continuation
  - RSI filter prevents buying tops / selling bottoms
- **Single-Leg Position:** One asset per signal (e.g., BTCUSDT)
- **Output:** `Signal(OPEN/CLOSE)` with single leg

### Execution Engine (Stateless)
Single unified engine configurable by client type (Futures/Spot).
- Client-agnostic abstraction over BinanceClient
- Validates configuration based on market type (futures requires leverage/margin_mode, spot forbids them)
- Atomic multi-leg execution with concurrent leg processing (supports 2-10 legs)
- Automatic rollback on any leg failure
- Retries with exponential backoff for transient failures
- Order lifecycle: polling with configurable timeout, partial fill handling

### Position Manager (Stateful)

Single source of truth for positions with hybrid two-layer storage:

**Architecture: Hybrid Live + Persistent Layers**

The Position Manager now uses a two-layer design to solve the PnL update storm problem:

| Layer | Storage | Use Case | Write Frequency |
|-------|---------|----------|-----------------|
| **Live (Redis)** | Redis Streams/KV | Real-time PnL, risk checks | Frequent (100s/sec) |
| **Persistent (PostgreSQL)** | ACID tables | Position lifecycle, audit trail | Rare (creation, closing) |

**Data Flow:**

```
Position Creation → PostgreSQL + Redis PnL initialization
        ↓
RiskManager tick (100s/sec) → update_position_pnl()
        ├─ Fetch positions: DB + merge Redis PnL
        ├─ Calculate new PnL values
        └─ Write ONLY to Redis (bypass database)
        ↓
Position Closing → PostgreSQL (final PnL) + clean Redis
```

**Benefits:**
- **Eliminates PnL write storms:** Each price tick previously wrote to database; now only Redis
- **Real-time accuracy:** Latest PnL always in Redis, < 1ms latency
- **Persistent audit trail:** Position creation/closing logged to PostgreSQL with realized PnL
- **Fault tolerant:** Redis failure doesn't block trading (falls back to DB)

**Implementation Details:**
- `HybridPositionManager`: Two-layer manager
- `PersistentPositionManager`: Legacy, writes all PnL to DB (for backtesting)
- `InMemoryPositionManager`: Cache-only, for simulations
- Selection via config: `position_manager.mode = "hybrid" | "persistent" | "in_memory"`

---

## Position Manager (Original - for reference)

Single source of truth for positions with in-memory cache and PostgreSQL persistence.
- **Storage:** PostgreSQL (ACID) + in-memory cache for fast lookups
- **Operations:** Create from execution results, update P&L, close on exit
- **Interface:** Query for active positions, calculate realized/unrealized P&L
- **Consistency:** DB is source of truth, cache is eventually consistent
- **P&L Tracking:** Tracks expected P&L (slippage), unrealized P&L (market), realized P&L (exit)

---

## 3. Data Flow

**Normal Trading:**
1. Exchange (WebSocket) → Collector (async callback ingestion)
2. Collector → Strategy (via registered callbacks)
3. Strategy → Process market data → Generate Signal
4. Strategy publishes Signal to Redis or directly executes
5. Execution Engine → Concurrent leg execution → ExecutionResult
6. Position Manager → Creates position from ExecutionResult
7. Position Manager persists to DB + updates in-memory cache

**Partial Fill Rollback:**
1. Leg 1 fills successfully, Leg 2 fails mid-execution
2. Execution Engine catches exception → triggers automatic rollback
3. Reverses Leg 1 (places opposite order)
4. Emits `ExecutionResult(success=False, error="..."`
5. No position is created; Position Manager not invoked

---

## 3.5 Multivariate Strategy Data Flow

**Pre-Computation Phase (Offline):**
1. Run `scripts/compute_pca_statistics.py` with historical data (weeks/months)
2. Script fetches OHLCV data for asset basket
3. Computes rolling covariance matrix → PCA → eigenvectors, eigenvalues
4. Computes historical z-score distributions (mean, std per component)
5. Stores to JSON file or PostgreSQL table with metadata (computation date, assets, variance explained)
6. Human operator reviews and deploys (or triggers auto-update)

**Live Trading Phase (Online):**
1. Bot startup: Load pre-computed PCA statistics from file/DB
2. Market Collector ingests 3-5 asset prices (e.g., BTC, ETH, BNB)
3. PriceTracker accumulates EMA-smoothed prices for all assets
4. MultivariantStrategy projects current prices onto pre-computed eigenvectors
5. Computes z-scores using pre-computed mean/std: z_i = (PC_i - mean_PC_i) / std_PC_i
6. If |z_score| > 2.0 (entry threshold) and expected_profit > commission:
   - Generates Signal with 3-10 legs (one per asset)
   - Publishes to Redis Streams
7. ExecutionEngine executes signal with concurrent multi-leg execution

**Scheduled Update Phase (Weekly/Monthly):**
1. Re-run `scripts/compute_pca_statistics.py` to refresh statistics
2. Validate new statistics (variance explained, correlation)
3. Deploy new statistics to bot (can be hot-reloaded or require restart)
4. Log old vs new statistics for audit trail

| Component | State | Storage | Cache | Recovery |
|-----------|-------|---------|-------|----------|
| Market Collector | Price history (PriceTracker) | In-memory | N/A | Rebuild from market data |
| Strategy | Price tracking, position state | PriceTracker, queries PM | N/A | Query PM on startup |
| Execution Engine | In-flight orders | Redis (optional) | N/A | Query exchange if failed |
| Position Manager | Active positions, P&L | PostgreSQL | In-memory dict | Load from DB on startup |

**Consistency:** PostgreSQL = source of truth (ACID), in-memory cache = working set (hot positions)

---

## 5. Technology Stack

| Component | Technology | Rationale |
|-----------|-----------|-----------|
| Language | Python 3.11+ | Async-first, rich ecosystem |
| Messaging | Redis Streams | Low-latency event bus with persistence |
| Database | PostgreSQL 15 | ACID, complex queries, time-series |
| Cache | Redis | Real-time PnL, position state, stream buffer |
| Scheduling | APScheduler (AsyncIOScheduler) | Periodic task scheduling for discovery jobs |
| Process Pool | concurrent.futures.ProcessPoolExecutor | CPU-bound pair analysis |
| Exchange | python-binance AsyncClient | Native async, plain dicts, built-in rate limiting |
| Web | FastAPI | Async, health checks, monitoring endpoints |
| Testing | pytest + pytest-asyncio | Native async support |
| Monitoring | Prometheus + Grafana | Industry standard metrics & dashboards |

---

## 6. Key Interfaces

### Redis Streams

> Stream key constants live in `src/streams/listeners.py::StreamKey`. The table below
> reflects what is actually published and consumed by the live code (see
> `src/streams/listeners.py:121-141`). Conventions for restoring typed payloads on the
> consumer side are documented at the end of this section.

| Stream key | Producer | Consumers | Payload shape |
|---|---|---|---|
| `market_data:{symbol}` | `MarketDataCollector` | Strategies, `RiskManager` | `TickData` (see `src/domain.py`) |
| `signals:{strategy}` | Strategies | `TradeManager` | `Signal` |
| `trade_on_demand` | Telegram bot | `TradeManager` | `Signal` (manual request) |
| `executed_trades` | `TradeManager` | `SymbolRegistry` | `ExecutionResult` |
| `telegram:notify` | Any component wanting to alert the operator (`TradeManager`, `PairDiscoveryJob`, `PositionReconcilerJob`, …) | `TelegramBot` (sole consumer) | `TelegramNotification` — see [ADR-007](adrs/adr-007-telegram-notify-stream.md) |
| `positions:opened` | `TradeManager` | `SymbolRegistry`, strategies | `Position` |
| `positions:closed` | `TradeManager` | `SymbolRegistry`, strategies | `Position` |
| `positions:closed:{strategy}` | `TradeManager` | Per-strategy listeners (e.g. PairsStrategy) | `Position` |
| `pairs:updated` | `PairDiscoveryJob` | `PairsStrategy` | `{strategy_name, pairs: [DiscoveredPair]}` |
| `discovery:completed` | `PairDiscoveryJob` | `SymbolRegistry` | `{strategy_names: [str]}` |

**Market Data** (`market_data:{symbol}`):
```json
{"symbol": "BTCUSDT", "bid": 43250.5, "ask": 43251.0, "last": 43250.75, "volume": 1234.5, "timestamp": 1705001234567}
```

**Signal** (`signals:{strategy}`, e.g. `signals:pair_arbitrage`):
```json
{
  "id": "uuid",
  "strategy": "pair_arbitrage",
  "signal_type": "OPEN",
  "legs": [
    {"id": "uuid", "symbol": "BTCUSDT", "side": "BUY", "ratio": 1.0, "price": 43250.0},
    {"id": "uuid", "symbol": "ETHUSDT", "side": "SELL", "ratio": 15.2, "price": 2845.0}
  ],
  "confidence": 0.85,
  "metadata": {"z_score": 2.7, "correlation": 0.92},
  "timestamp": 1705001234567
}
```

**Pair Update** (`pairs:updated`):
```json
{
  "strategy_name": "pairs_strategy",
  "pairs": [
    {"pair": ["BTCUSDT", "ETHUSDT"], "correlation": 0.92, "adf_pvalue": 0.01,
     "half_life_hours": 8.5, "discovered_at": "2026-06-01T08:30:00+00:00",
     "expires_at": "2026-06-03T08:30:00+00:00"}
  ]
}
```

**Pair Invalidate** (`pairs:invalidate`, ADR-013 D3): published by the
Telegram bot; consumed by the strategy's `PairInvalidateListener` mixin,
which then calls `crud.invalidate_pair`. Payload:
```json
{
  "strategy_name": "pairs_strategy",
  "invalidated_pairs": [["BTCUSDT", "ETHUSDT"]],
  "invalidated_at": "2026-06-20T12:34:56+00:00"
}
```

**Discovery Completed** (`discovery:completed`):
```json
{
  "strategy_names": ["pairs_strategy"]
}
```

**Execution Result** (published to `executed_trades` and as the body of `positions:opened`):
```json
{
  "id": "uuid",
  "signal_id": "uuid",
  "success": true,
  "orders": [
    {"symbol": "BTCUSDT", "side": "BUY", "filled_qty": 0.231, "avg_price": 43251.0, "latency_ms": 450},
    {"symbol": "ETHUSDT", "side": "SELL", "filled_qty": 3.51, "avg_price": 2845.5, "latency_ms": 480}
  ],
  "total_latency_ms": 480,
  "timestamp": 1705001235080
}
```

**Consumer-side type restoration (parser convention):** `json.dumps` with `default=str`
(see `src/pair_discovery/job.py:201`) serialises `datetime` fields as ISO strings and
`tuple` fields as JSON arrays. Consumers must therefore rehydrate typed payloads before
passing them to domain code. The shared parsers in `src/streams/listeners.py` do this:

- `parse_discovered_pairs_event` converts `pair` lists back to `tuple[str, str]` and
  rehydrates `discovered_at` / `expires_at` ISO strings back to `datetime` (TRACKER T-012, T-013).
- New event payloads that carry datetimes or tuples MUST add a corresponding parser in the
  same module rather than letting `default=str` slip silently through to typed domain code.

### Domain Models

Core data models defined in `src/domain.py` using Pydantic for validation and serialization:

- **Order:** Filled trading order (symbol, side, qty, price, status, fills)
- **TradeLeg:** Single leg of multi-leg signal (symbol, side, quantity, price, ratio)
- **Signal:** Trading signal with atomic multi-leg execution (id, strategy, signal_type, legs, confidence)
- **ExecutionResult:** Result of atomic multi-leg execution (success, orders, total_latency_ms, error)
- **TickData:** Market tick data from WebSocket (symbol, price, bid, ask, volume, timestamp)
- **PositionLeg:** Individual leg of an open position (symbol, side, entry/exit prices, P&L)
- **Position:** Aggregated multi-leg position (legs, entry/exit timestamps, status, P&L)
- **Candlestick:** OHLCV data with EMA fields
- **SymbolInfo:** Exchange trading rules (lot size, price filters, precision)
- **PositionInfo:** Current position state from exchange
- **AccountInfo:** Account balances and margin info
- **Ticker24h:** 24-hour rolling ticker statistics
- **AssetBalance:** Per-asset balance entry
- **FundingRateEntry:** Funding rate history entry
- **OrderBook:** Bid/ask depth
- **LeverageResult:** Leverage change confirmation
- **ExchangeInfo:** Full exchange symbol metadata

**Key Design Decisions:**
- Pydantic validation on all models for type safety and serialization
- Exchange responses normalized from camelCase to snake_case, then parsed into domain models
- Binance client returns typed domain models directly (not APIResponse wrappers)
- Failures raise `BinanceClientError` instead of returning success flags
- Multi-leg atomicity enables complex strategies with atomic execution
- Concurrent leg execution (not sequential) for speed
- Position tracking separates expected, realized, and unrealized P&L
- Strategy referenced by name for loose coupling

---

## 6.5 Basket Strategy Configuration & Technical Design

> **Binding model:** [ADR-016](adrs/adr-016-basket-strategy-johansen.md).
> The basket strategy is the **N-asset generalization of the pair strategy**:
> Johansen cointegration on triples (k=3) of correlated assets, one
> cointegrating vector `w` per basket, live spread = `w · log(prices)` z-scored
> against discovery-time rolling mean/std. This **replaces** the prior
> PCA-on-returns `MultivariantStrategy` (deleted; re-introducing it needs a
> new ADR that supersedes ADR-016).

### Architecture (mirrors pair discovery)

The basket strategy has the same two-component shape as the pair strategy —
a **scheduled discovery job** that finds cointegrating baskets, and a
**live strategy** that trades the spread. There is **no offline pre-compute
script** (the old `compute_pca_statistics.py` is deleted; discovery is
online/scheduled like pair discovery).

| Pair (existing) | Basket (new, ADR-016 D6) |
|---|---|
| `src/pair_discovery/engine.py` (`PairDiscoveryEngine`) | `src/basket_discovery/engine.py` (`BasketDiscoveryEngine`) |
| `src/pair_discovery/job.py` (`PairDiscoveryJob`) | `src/basket_discovery/job.py` (`BasketDiscoveryJob`) |
| `src/pair_discovery/models.py` (`DiscoveredPair`, `DiscoveryConfig`) | `src/basket_discovery/models.py` (`DiscoveredBasket`, `BasketDiscoveryConfig`) |
| `src/data_operations/discovered_pairs.py` (CRUD) | `src/data_operations/discovered_baskets.py` (CRUD) |
| `discovered_pairs` DB table | `discovered_baskets` DB table (new Alembic migration) |
| `pairs:updated` / `pairs:invalidate` streams | `baskets:updated` / `baskets:invalidate` streams |
| `PairDiscoveryJob` registered in `Runner._setup` | `BasketDiscoveryJob` registered in `Runner._setup` (sibling) |
| `PairsStrategy` (sole writer to `discovered_pairs`) | `BasketStrategy` (sole writer to `discovered_baskets`) |

`BasketDiscoveryJob` is a `BaseJob` subclass (ADR-008 D2/D3 — singleton with
late-bound strategy) that gates on the DB
(`discovered_basket_crud.get_active_baskets(strategy_name)`, mirroring
ADR-009 D1) and publishes `baskets:updated`. `BasketStrategy` consumes the
event and persists via `crud.save_baskets` (ADR-009 D2 mirrored: the job is
read-only; the strategy is the sole writer).

### Discovery Algorithm Pipeline (k=3 triples, ADR-016 D2)

```
1. Universe selection     — top-K symbols by 24h quote volume (same as pairs)
2. Correlation pre-screen — keep triples where ALL 3 pairwise log-return
                            correlations exceed min_correlation (default 0.6,
                            tighter than pairs' 0.5 because 3-asset
                            cointegration needs stronger common-trend structure)
                            → cuts candidates ~10-20×, makes Johansen feasible
3. Johansen test          — statsmodels.tsa.vector_ar.vecm.coint_johansen on
                            the (n_samples × 3) log-price matrix of each triple
                            → keep triples with r ≥ 1 cointegrating relation
                              at the chosen significance level (trace test;
                              default stricter than pairs' max_adf_pvalue=0.05)
4. Extract w              — the eigenvector for the STRONGEST cointegrating
                            relation (largest eigenvalue that passes the trace
                            test). One vector per basket (ADR-016 D3 binds
                            trading only the strongest relation; multi-vector
                            trading is a future extension needing a new ADR).
5. Spread + half-life     — spread = w · log_prices; half_life via AR(1) on the
                            spread (reuses pair engine's _compute_half_life)
6. Composite ranking      — score = correlation × (1 − trace_pvalue) / half_life
                            (same shape as the pair composite score)
7. Persist + publish      — top max_baskets to discovered_baskets + publish
                            baskets:updated
```

### `DiscoveredBasket` Model + `discovered_baskets` Table

```python
# src/basket_discovery/models.py
@dataclass
class DiscoveredBasket:
    """A cointegrated basket discovered by BasketDiscoveryEngine."""
    assets: tuple[str, ...]              # e.g. ("BTCUSDT", "ETHUSDT", "BNBUSDT")
    cointegrating_vector: tuple[float, ...]  # w — one weight per asset
    spread_mean: float                   # mean of w · log_prices over lookback
    spread_std: float                    # std of w · log_prices over lookback
    half_life_hours: float               # AR(1) half-life of the spread
    trace_pvalue: float                  # Johansen trace test p-value (strongest relation)
    correlation: float                   # min pairwise log-return correlation in the triple
    discovered_at: datetime
    expires_at: datetime                 # discovered_at + default_expiry_hours (ADR-013 D2 mirrored)
    lookback_days: int
    auto_selected: bool = False
```

```sql
-- Alembic migration: discovered_baskets (mirrors discovered_pairs shape)
CREATE TABLE discovered_baskets (
    id SERIAL PRIMARY KEY,
    strategy_type VARCHAR(100) NOT NULL,      -- 'basket_strategy'
    assets TEXT[] NOT NULL,                    -- ['BTCUSDT','ETHUSDT','BNBUSDT']
    cointegrating_vector NUMERIC[] NOT NULL,   -- [0.6, -0.3, -0.1]
    spread_mean NUMERIC(20, 12) NOT NULL,
    spread_std NUMERIC(20, 12) NOT NULL,
    half_life_hours NUMERIC(20, 8) NOT NULL,
    trace_pvalue NUMERIC(10, 8) NOT NULL,
    correlation NUMERIC(10, 8) NOT NULL,
    discovered_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    lookback_days INTEGER NOT NULL,
    auto_selected BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX idx_discovered_baskets_expiry ON discovered_baskets (strategy_type, expires_at);
-- get_active_baskets filters: WHERE strategy_type = $1 AND expires_at > now()
```

### Live Strategy (price-level spread, ADR-016 D3)

The live strategy is identical in shape to the pair strategy's spread logic,
with N legs instead of 2. **No returns, no return-horizon coupling** — the
spread is sampled at whatever cadence the `PriceTracker` delivers, and the
z-score is on the same scale as the discovery-time z-score because both use
price levels.

```python
class BasketStrategy(BaseStrategy):
    strategy_name = "basket_strategy"

    async def on_tick(self, tick: TickData) -> None:
        tracker = self.price_trackers[tick.symbol]
        tracker.add_tick(tick.price)
        if self._has_sufficient_data():
            await self.process()

    async def process(self) -> Optional[Signal]:
        prices = self._get_current_prices()              # np.ndarray (n_assets,)
        log_prices = np.log(prices)
        for basket in self._active_baskets:
            w = np.array(basket.cointegrating_vector)
            spread = float(w @ log_prices)               # price-level, NOT returns
            z = (spread - basket.spread_mean) / basket.spread_std
            # entry: |z| > zscore_entry + profitability + capacity
            # exit:  |z| < zscore_exit  (one spread, one z — no per-PC max)
            ...
```

**Why this eliminates the old return-horizon bug:** cointegration works on
price levels. The spread `w · log(prices)` is the same whether sampled on 1h
candles or per-tick. The old PCA-on-returns code calibrated z-score stats on
1h returns but diffed 0.5s "candles" live → z-scores ~85× too small. That
mismatch is inherent to returns-based models; it does not exist here.

### Hedge Ratios & Position Sizing (ADR-016 D4 — binding cross-component contract)

`TradeManager.execute` honors `ratio` as the **relative leg weight**, not an
equal-dollar split:

```
leg_notional_i = (|ratio_i| / Σ_j |ratio_j|) × basket_notional
```

where `basket_notional = basket_capital_usd` (from `BasketStrategyConfig`)
for the basket strategy and `position_budget_usd` (from
`TradeManagerConfig`) for the pair strategy. The strategy that emits the
signal owns the notional field via `signal.metadata["position_budget_usd"]`.

**This is a cross-component contract change** — `PairsStrategy` also emits
`ratio` (`src/strategies/pair_strategy.py:1013`, the OLS hedge ratio). Under
the new contract, the pair strategy's leg2 notional =
`ratio / (1 + ratio) × position_budget_usd` instead of the old
`position_budget_usd / 2`. This **fixes a latent pair-strategy
dollar-neutrality bug** (the old equal-dollar split was only neutral if both
assets had the same price — never true for crypto).

Leg side: `BUY` if `direction × w_i > 0`, `SELL` otherwise, where
`direction = -sign(z)` (positive z → spread too high → short the spread).

### Commission Formula (correct from the start)

```
total_commission_pct = 2 × commission_rate × Σ_i |w_i|
```

Open + close round-trip, summed over legs, weighted by the cointegrating
vector. (The old PCA code used a magic `4 × commission_rate` disconnected
from `n_assets` — gone with the rewrite.)

### Entry Criteria (all must be true)

1. **Active basket exists** (`expires_at > now()`) with a valid cointegrating vector `w`
2. **|z| > zscore_entry** (default 2.0) — the spread is statistically extreme
3. **Profitability:** `expected_profit_pct > total_commission_pct + min_profit_margin_pct` where `expected_profit_pct ≈ (|z| − zscore_exit) × spread_std` (z-change × spread std, in log-price space ≈ simple return for small moves)
4. **Capacity:** `n_active_positions < max_positions`
5. **Liquidity:** all basket assets have a valid current price from `PriceTracker`

### Exit Criteria (any trigger)

1. **Mean reversion:** `|z| < zscore_exit` (default 0.5) — **the entry basket's z**, not a per-component max (one spread, one z — fixes the old T-042 item 3 for free)
2. **Timeout / SL / TP:** enforced by the `RiskManager` (the strategy does not return a "TIMEOUT" reason; same as the pair strategy post-T-038)
3. **Basket invalidated:** `baskets:invalidate` event → `crud.invalidate_basket` (soft delete `expires_at = now()`) → exit-only until the last position closes (mirrors ADR-013 D3 for baskets)

### Data Flow (ASCII — Live Trading)

```
BasketDiscoveryJob (scheduled, ProcessPoolExecutor — off hot path)
    ↓ correlation pre-screen → Johansen → extract w → half-life → rank
    ↓ publishes baskets:updated
BasketStrategy.on_discovered_baskets → crud.save_baskets → _active_baskets map
    ↓
Market Data (3 assets per basket) → PriceTracker (EMA-smoothed prices)
    ↓
on_tick → process():
    spread = w · log(current_prices)         # price-level, NOT returns
    z = (spread - spread_mean) / spread_std  # same scale as discovery-time z
    ↓
Entry: |z| > zscore_entry + profitability + capacity?
    → Signal(OPEN, legs sized by |w_i|, side by direction × sign(w_i))
    → TradeManager sizes legs by ratio (ADR-016 D4)
    → ExecutionEngine (concurrent multi-leg) → PositionManager
    ↓
Exit: |z| < zscore_exit (same basket's z) OR RiskManager SL/TP/timeout
    → Signal(CLOSE) → ExecutionEngine → PositionManager
```

### Configuration Schema

```python
class BasketStrategyConfig(BaseModel):
    """Live trading config for BasketStrategy (ADR-016)."""
    zscore_entry: float = 2.0
    zscore_exit: float = 0.5
    basket_capital_usd: float = 1000.0     # binding notional (ADR-016 D4)
    max_positions: int = 1                 # max concurrent active baskets
    commission_rate: float = 0.0005        # 0.05% per leg per side
    min_profit_margin_pct: float = 0.003   # safety margin above commission
    log_interval: float = 5.0
    # price_tracker: PriceTrackerConfig — the candle window lives here as
    # tick_accumulation_sec (mirrors PairsStrategy; no redundant top-level knob).

class BasketDiscoveryConfig(BaseModel):
    """Discovery config for BasketDiscoveryJob (mirrors DiscoveryConfig)."""
    # Statistical thresholds (engine-side)
    basket_size: int = 3                   # k=3 triples (ADR-016 D2; k=4 deferred)
    min_correlation: float = 0.6           # tighter than pairs' 0.5
    max_trace_pvalue: float = 0.05         # Johansen trace test (stricter default than pairs' adf)
    min_half_life_hours: float = 2.0
    max_half_life_hours: float = 30.0
    default_expiry_hours: float = 48.0     # ADR-013 D2 mirrored
    max_baskets: int = 30
    timeframe: str = "1h"
    batch_size: int = 1000
    semaphore_limit: int = 5
    # Job-side knobs
    check_interval_sec: int = 900
    universe: list[str] | str = "top100"
    universe_top_k: int = 100
    lookback_days: int = 30
```

### Testing Requirements

1. **Unit — discovery engine:** Johansen on a known-cointegrated synthetic trio → `r ≥ 1` + vector extracted; non-cointegrated trio → rejected; correlation pre-screen; half-life; composite ranking.
2. **Unit — live strategy (hot-path end-to-end):** `on_tick → process()` with a real `PriceTracker` (the test gap that let the old `AttributeError`s ship — binding acceptance criterion); z-score computation; entry/exit with one spread; hedge-ratio leg sizing; commission formula; `on_tick` does not swallow exceptions silently.
3. **Unit — sizing contract:** `TradeManager` sizes legs by `ratio` for both 3-leg basket and 2-leg pair signals; pair-strategy regression (pair becomes correctly dollar-neutral).
4. **Unit — discovery job:** gates on DB, publishes `baskets:updated`, singleton shape (mirrors `test_pair_discovery_job.py`).
5. **Integration:** `make test-integration` (touched `src/trade_manager.py` + new `src/basket_discovery/` per AGENTS.md).

---

## 6.5.1 Multi-Instance Basket Strategies (per basket size)

> **Binding model:** [ADR-017](adrs/adr-017-multi-instance-basket-strategy.md).
>
> Supersedes ADR-016 § D6's "`BasketDiscoveryJob` is a singleton" statement only.
> ADR-016 § D1-D5 (model, spread, sizing, rename) and the rest of § D6 (`BaseJob`
> shape, `discovered_baskets` table, `baskets:*` streams, Johansen pipeline) are
> preserved unchanged. To re-introduce a single basket strategy as the only
> model, write a new ADR that supersedes ADR-017.

The operator runs **multiple `BasketStrategy` instances in one process**, one
per basket size (k = 3, 5, 7, 10). Each is independently controllable from
Telegram (start / pause / resume / pause-level / status / per-strategy PnL),
with its own discovery loop, its own discovered baskets, and its own
positions.

### Why this is cheap (the pipeline is already name-keyed)

Almost every isolation seam routes by `strategy_name`, so multi-instance
isolation is automatic once the name is per-instance:

- **Signals** — `signals:{strategy}` per name; `TradeManager.register_strategies`
  subscribes per name.
- **Positions** — `positions.strategy_type` (migration 001) isolates per name;
  `get_active_positions(strategy_type=name)` returns only that instance's
  positions.
- **Discovered baskets** — `discovered_baskets.strategy_type` (migration 007,
  `String(50)`, indexed) isolates per name; CRUD filters by `strategy_type`.
- **Discovery streams** — `baskets:updated` / `baskets:invalidate` are shared;
  every event carries `strategy_name` and every instance early-returns on
  mismatch. No new stream keys.
- **Telegram** — the Strategies keyboard, the per-strategy callbacks, the pause
  submenu, the status, and the per-strategy PnL chart iterate
  `runner.strategies`. **Zero Telegram code changes** for the instances to each
  appear and be independently controllable.

### What changes

| Concern | Single-instance (ADR-016) | Multi-instance (ADR-017) |
|---|---|---|
| `strategy_name` | class attr `"basket_strategy"` | instance attr set by runner from dict key (`basket_strategy_3/5/7/10`); class attr is the default |
| `BasketDiscoveryJob` | one (singleton) | one per basket strategy; `job_id = f"basket_discovery:{strategy_name}"` |
| Runner job ref | `self.basket_discovery_job` | `self.basket_discovery_jobs: Dict[str, BasketDiscoveryJob]` |
| Runner lifecycle hooks | `name == "basket_strategy"` literals | `isinstance(strategy, BasketStrategy)` + per-name job lookup |
| Discovery config | `Settings.basket_discovery: BasketDiscoveryConfig` | `Settings.basket_discoveries: Dict[str, BasketDiscoveryConfig]` keyed by name (each size owns its `basket_size` + `universe` + thresholds) |
| DB / streams | `discovered_baskets.strategy_type`, `baskets:*` | unchanged — name-keyed isolation already covers it |
| Telegram | generic over `runner.strategies` | unchanged |

### Config shape (operator-facing YAML)

```yaml
strategies:
  basket_strategy_3:
    zscore_entry: 2.0
    zscore_exit: 0.5
    basket_capital_usd: 1000.0
    max_positions: 1
    ...
  basket_strategy_5: { ... }
  basket_strategy_7: { ... }
  basket_strategy_10: { ... }

basket_discoveries:
  basket_strategy_3:   { basket_size: 3,  universe: top100 }   # C(100,3)=161K
  basket_strategy_5:   { basket_size: 5,  universe: top40  }   # C(40,5)=658K
  basket_strategy_7:   { basket_size: 7,  universe: top25  }   # C(25,7)=480K
  basket_strategy_10:  { basket_size: 10, universe: top20  }  # C(20,10)=184K
  # shared knobs (min_correlation, lookback_days, max_baskets, ...) per entry
```

### Combinatorial reality (the reason discovery config is per-name)

`BasketDiscoveryEngine` enumerates `combinations(universe, basket_size)` with
no engine-level cap. Larger k forces a smaller universe, so the discovery
config must be per-name (ADR-017 D4). Recommended universes keep the candidate
count feasible; a careless `basket_size: 10` with `universe: top100` will hang
the job (C(100,10) ≈ 1.7×10¹³). A proper large-k search (staged greedy /
shortlist / max-combinations cap) is a follow-up task (proposed T-044), not
bundled with ADR-017.

### Prerequisite fix (fills the ADR-016 wiring gap)

`Runner._register_all_callbacks` gains the basket-listener wiring that was
missing in T-040: it now registers `StreamKey.BASKETS_UPDATED →
on_discovered_baskets` for every `BasketDiscoveryListener` and
`StreamKey.BASKETS_INVALIDATE → on_baskets_invalidated` for every
`BasketInvalidateListener` (mirroring the pair-listener block). Required for
*any* basket strategy — single or multi — to receive live discovery updates.

---

## 6.6 Trend Strategy Configuration & Technical Design

### Strategy Overview

The Trend Strategy follows market momentum using technical indicators on a single asset. Unlike mean-reversion strategies, it enters positions in the direction of the trend and exits when the trend reverses or risk limits are hit.

### Configuration Schema

```python
class TrendStrategyConfig(BaseModel):
    """Configuration for trend-following strategy."""
    
    # Trading symbol
    symbol: str = "BTCUSDT"
    
    # EMA parameters
    fast_ema_period: int = 12      # Fast EMA (default 12-period)
    slow_ema_period: int = 26      # Slow EMA (default 26-period)
    signal_ema_period: int = 9     # Signal line for MACD-like behavior
    
    # RSI parameters
    rsi_period: int = 14           # RSI calculation period
    rsi_overbought: float = 70.0   # RSI overbought threshold
    rsi_oversold: float = 30.0     # RSI oversold threshold
    
    # ADX parameters
    adx_period: int = 14           # ADX calculation period
    min_adx: float = 25.0          # Minimum ADX for trend confirmation
    
    # Entry parameters
    min_ema_diff_pct: float = 0.001  # Minimum EMA difference (0.1%)
    lookback_period: int = 100       # Price points for analysis
    
    # Risk management
    stop_loss_atr_multiplier: float = 2.0   # ATR multiplier for stop-loss
    take_profit_atr_multiplier: float = 3.0 # ATR multiplier for take-profit
    max_holding_period: int = 86400         # Max hold time (24h default)
    trailing_stop_pct: float = 0.02         # Trailing stop (2%)
    
    # Position management
    max_positions: int = 1         # Max concurrent positions
    
    # Commission & profitability
    commission_rate: float = 0.0005        # 0.05% per trade
    min_profit_margin_pct: float = 0.005   # 0.5% safety margin
    
    # Stream configuration
    stream_prefix: str = "market_data"
    ema_period: int = 1                    # Price smoothing period
    tick_accumulation_period: float = 0.5  # Tick accumulation (seconds)
```

### Technical Indicators

**1. Exponential Moving Average (EMA):**
```
EMA_t = price_t × α + EMA_(t-1) × (1 - α)
α = 2 / (period + 1)

Fast EMA (12-period): Quick response to price changes
Slow EMA (26-period): Smoothed trend direction
Trend Direction: Fast EMA > Slow EMA → Uptrend, else Downtrend
```

**2. Relative Strength Index (RSI):**
```
RS = Average Gain / Average Loss (over period)
RSI = 100 - (100 / (1 + RS))

Overbought: RSI > 70 (avoid LONG entries)
Oversold: RSI < 30 (avoid SHORT entries)
```

**3. Average Directional Index (ADX):**
```
+DM = High_t - High_(t-1) (if positive and > -DM)
-DM = Low_(t-1) - Low_t (if positive and > +DM)
TR = max(High-Low, |High-Close_(t-1)|, |Low-Close_(t-1)|)

+DI = 100 × EMA(+DM) / EMA(TR)
-DI = 100 × EMA(-DM) / EMA(TR)
DX = 100 × |+DI - -DI| / (+DI + -DI)
ADX = EMA(DX)

Strong Trend: ADX > 25
Weak/No Trend: ADX < 20
```

**4. Average True Range (ATR):**
```
TR = max(High-Low, |High-Close_(t-1)|, |Low-Close_(t-1)|)
ATR = SMA(TR, period)

Used for: Stop-loss (2×ATR), Take-profit (3×ATR), Position sizing
```

### Entry Criteria (All must be true)

| Criterion | LONG Entry | SHORT Entry |
|-----------|------------|-------------|
| EMA Crossover | Fast EMA > Slow EMA | Fast EMA < Slow EMA |
| EMA Separation | ema_diff_pct > min_ema_diff_pct | ema_diff_pct < -min_ema_diff_pct |
| Trend Strength | ADX > min_adx (25) | ADX > min_adx (25) |
| RSI Filter | RSI < rsi_overbought (70) | RSI > rsi_oversold (30) |
| Position Capacity | n_active_positions < max_positions | n_active_positions < max_positions |

### Exit Criteria (Any triggers exit)

| Exit Type | LONG Position | SHORT Position |
|-----------|---------------|----------------|
| Stop-Loss | price ≤ entry - (ATR × 2.0) | price ≥ entry + (ATR × 2.0) |
| Take-Profit | price ≥ entry + (ATR × 3.0) | price ≤ entry - (ATR × 3.0) |
| Trailing Stop | price < highest × (1 - 2%) | price > lowest × (1 + 2%) |
| Trend Reversal | Fast EMA crosses below Slow EMA | Fast EMA crosses above Slow EMA |
| Timeout | holding_period > max_holding_period | holding_period > max_holding_period |

### Trailing Stop Logic

```python
# For LONG position:
if position.side == "LONG":
    highest_since_entry = max(highest_since_entry, current_price)
    trailing_stop = highest_since_entry * (1 - trailing_stop_pct)
    if current_price < trailing_stop and current_price > entry_price:
        exit("TRAILING_STOP")

# For SHORT position:
if position.side == "SHORT":
    lowest_since_entry = min(lowest_since_entry, current_price)
    trailing_stop = lowest_since_entry * (1 + trailing_stop_pct)
    if current_price > trailing_stop and current_price < entry_price:
        exit("TRAILING_STOP")
```

### Confidence Calculation

```python
def calculate_confidence(analysis: TrendAnalysis) -> float:
    # ADX component (trend strength)
    adx_confidence = min(1.0, analysis.adx / 50.0)
    
    # EMA separation component
    ema_confidence = min(1.0, abs(analysis.ema_diff_pct) / 0.005)
    
    # RSI distance from extremes
    rsi_distance = min(
        abs(analysis.rsi - rsi_overbought),
        abs(analysis.rsi - rsi_oversold)
    )
    rsi_confidence = min(1.0, rsi_distance / 20.0)
    
    return (adx_confidence + ema_confidence + rsi_confidence) / 3
```

### Single-Leg Position Example

```python
position = Position(
    id="uuid",
    strategy_type="trend_strategy",
    legs=[
        PositionLeg(
            symbol="BTCUSDT",
            side="LONG",
            entry_price=50000.0,
            quantity=0.1,
        )
    ],
    entry_time=datetime.now(timezone.utc),
    status="OPEN",
    metadata={
        "fast_ema": 50200.0,
        "slow_ema": 50000.0,
        "rsi": 55.0,
        "adx": 32.0,
        "atr": 500.0,
        "stop_loss": 49000.0,    # entry - 2×ATR
        "take_profit": 51500.0,  # entry + 3×ATR
    }
)
```

### Data Flow Diagram (ASCII)

```
Market Data (single asset, e.g., BTCUSDT)
    ↓
PriceTracker (EMA-smoothed prices + high/low tracking)
    ↓
Calculate Indicators:
  ├── Fast EMA (12) vs Slow EMA (26) → Trend Direction
  ├── RSI (14) → Overbought/Oversold Filter
  ├── ADX (14) → Trend Strength
  └── ATR (14) → Stop-Loss/Take-Profit Levels
    ↓
Entry Check: EMA crossover + ADX > 25 + RSI filter?
    ↓
Generate Single-Leg Signal (LONG or SHORT)
    ↓
Execution Engine (single-leg execution)
    ↓
Position Manager (persist single-leg position)
    ↓
Monitor: Stop-loss, Take-profit, Trailing stop, Trend reversal?
    ↓
Close Position (execute exit, calculate P&L)
```

### Testing Requirements (Trend Strategy)

1. **Unit tests:** EMA calculation, RSI calculation, ADX calculation, ATR calculation
2. **Entry tests:** LONG/SHORT signal generation under various conditions
3. **Exit tests:** Stop-loss, take-profit, trailing stop, trend reversal triggers
4. **Edge cases:** Flat markets (low ADX), extreme RSI values, rapid trend changes
5. **Integration tests:** Full flow from market data to position closure

### File Structure

```
src/
├── strategies/
│   ├── trend_strategy.py         # Trend-following strategy implementation
│   ├── multivariant_strategy.py  # Multivariate arbitrage strategy
│   ├── pair_strategy.py          # Pairs trading strategy
│   └── base_strategy.py          # Base strategy interface
├── ...
config/
├── simulation_trend.yaml         # Trend strategy configuration
├── simulation_pairs.yaml         # Pairs strategy configuration
├── simulation_multivariant.yaml  # Multivariate strategy configuration
├── ...
```

**Position State Models:**
- **Position:** Aggregates multiple legs from an execution with entry/exit tracking and P&L
- **PositionLeg:** Individual leg (symbol, side, entry_price, quantity, expected vs realized P&L)

**P&L Calculation:**
- **Expected P&L:** (entry_price - expected_price) × quantity × multiplier (slippage tracking)
- **Unrealized P&L:** (current_price - entry_price) × quantity × multiplier - commission
- **Realized P&L:** (exit_price - entry_price) × quantity × multiplier - commission

**Note:** Risk management (stop loss, drawdown) is application-specific and external to this core system. Strategies can emit `FORCE_CLOSE` signals when risk thresholds are breached.

---

## 8. Error Handling

| Error | Mitigation |
|-------|-----------|
| WebSocket disconnect | Exponential backoff reconnection, fallback to REST polling |
| Partial fills | Automatic rollback of filled legs, emit ExecutionResult(success=False) |
| Exchange timeout | Configurable order_timeout_seconds, max_retries with exponential backoff |
| DB unavailable | Operate with in-memory cache only, no new positions (cache-only mode) |
| Invalid signals | Pydantic schema validation, reject malformed payloads |
| Concurrent failures | Rollback entire multi-leg transaction on any leg failure |

---

## 9. Security

- **API Keys:** AWS Secrets Manager (prod), .env file (dev), no logging of sensitive data
- **Input Validation:** Pydantic validation on all inputs, max order size checks, symbol whitelist
- **Logging:** Audit trail for all trades, append-only log format, no PII or keys logged
- **Isolation:** Single-instance position manager prevents concurrent state conflicts

---

## 10. Performance

**Latency Targets (p99):**
- Market ingestion: <50ms
- Signal generation: <100ms (spread calculation + z-score)
- Execution: <500ms (concurrent leg execution)
- End-to-end: <1000ms (market → execution)

**Throughput:**
- Market ticks: 100+ updates/sec per symbol
- Signals: 1-10 signals/min per strategy
- Orders: 1-5 orders/sec execution rate

**Optimization:**
- Concurrent leg execution (not sequential)
- In-memory position cache (O(1) lookups)
- EMA-smoothed prices (efficient updates)
- Async I/O throughout (no blocking calls)

---

## 11. Project Structure

> Reflects the live tree as of 2026-06-13 (T-025). Drift between this section and the filesystem
> is a process bug — file a tracker task to fix it on the next destructive refresh.

```
statistical_arbitrage_binance/
├── AGENTS.md, CLAUDE.md        # CLAUDE.md is a deprecated shim — see AGENTS.md
├── README.md, pyproject.toml, requirements.txt, Dockerfile, docker-compose.yml
├── alembic/                    # Database migrations (env.py, script.py.mako, versions/)
├── config/                     # YAML configs and monitoring
│   ├── prometheus.yml          # Metrics scrape config
│   ├── simulation.yaml         # Simulation / paper-trading config (pair strategy)
│   ├── simulation_multivariant.yaml  # Multivariate strategy config
│   └── grafana/                # Dashboards & provisioning
├── docs/                       # SCOPE / DESIGN / TRACKER / HANDOFF / adrs/
├── logs/                       # Application logs
├── scripts/                    # Helper scripts
│   ├── reset_database.py       # Reset DB and run migrations
│   ├── example_position_crud.py
│   ├── compute_pca_statistics.py    # Offline PCA statistics computation
│   ├── debug_discovery.py
│   ├── run_simulation.py
│   ├── init_db.sql
│   ├── delete_pos.sql, delete_pos_legs.sql
│   └── show_positions.sql, show_position_legs.sql
├── src/
│   ├── main.py                 # FastAPI entry point (port 8000)
│   ├── runner.py               # Orchestrator: ProcessPoolExecutor + lifecycle; registers jobs with the Scheduler
│   ├── scheduler/              # Unified scheduling abstraction (T-025; see ADR-008)
│   │   ├── base.py             # BaseJob: job_id + interval_sec + enabled + async run
│   │   └── scheduler.py        # Scheduler: owns AsyncIOScheduler privately; start/stop/add_job/remove_job
│   ├── domain.py               # Domain models (Signal, Position, Order, TickData, …)
│   ├── trade_manager.py        # Signal → execution → position sync
│   ├── portfolio_manager.py    # PnL aggregation per strategy/symbol
│   │
│   ├── market_collector/       # Stateless: WebSocket market data ingestion
│   │   ├── collector.py
│   │   ├── data_model.py       # TickData, CollectorMetrics
│   │   ├── data_validator.py   # Anomaly detection
│   │   └── jobs.py             # MarketCollectorRestartJob (BaseJob) — periodic restart() (T-025); TickerHeartbeatJob (BaseJob) — periodic re-publish of cached ticks (T-029)
│   │
│   ├── strategies/             # Stateless: signal generation
│   │   ├── base_strategy.py    # Abstract base
│   │   ├── pair_strategy.py    # Pair arbitrage (with runtime pair updates)
│   │   ├── multivariant_strategy.py  # Multivariate PCA arbitrage
│   │   ├── trend_strategy.py   # Trend-following (EMA, RSI, ADX)
│   │   ├── llm_strategy.py     # LLM-assisted analysis
│   │   ├── price_tracker.py    # EMA-smoothed price tracking
│   │   └── __init__.py         # Strategy factory
│   │
│   ├── execution/              # Stateless: atomic multi-leg order execution
│   │   ├── base.py             # BaseExecutionEngine abstract class
│   │   ├── exchange.py         # ExchangeExecutionEngine (real trading)
│   │   ├── paper.py            # PaperExecutionEngine (simulation)
│   │   └── __init__.py         # Execution engine factory
│   │
│   ├── pair_discovery/         # Pair discovery engine + scheduled job
│   │   ├── engine.py           # PairDiscoveryEngine + pure analysis functions
│   │   ├── models.py           # DiscoveredPair, DiscoveryConfig
│   │   └── job.py              # PairDiscoveryJob: full discovery flow; singleton, DB-gated, no strategy reference (T-026; ADR-009)
│   │
│   ├── position_reconciler/    # DB ↔ Binance open-position sync check (T-018)
│   │   ├── engine.py           # Pure reconcile() function + ReconciliationReport
│   │   ├── job.py              # PositionReconcilerJob: async check() pulling PositionManager + BinanceClient
│   │   └── models.py           # Discrepancy, ReconciliationReport, DiscrepancyType
│   │
│   ├── streams/                # Redis Streams abstractions + shared parsers
│   │   ├── publisher.py        # BasePublisher, RedisPublisher
│   │   ├── consumer.py         # BaseConsumer, RedisStreamConsumer
│   │   ├── listeners.py        # StreamKey, parse_* helpers, listener mixins
│   │   └── __init__.py
│   │
│   ├── risk_manager/           # Stateful: stop-loss / trailing / take-profit / timeout
│   │   └── manager.py
│   │
│   ├── position_manager/       # Stateful: hybrid Redis-live + PostgreSQL-persist
│   │   ├── base.py             # BasePositionManager abstract class
│   │   ├── hybrid.py           # Two-layer (Redis live + PG persist)
│   │   ├── in_memory.py        # In-memory only (backtesting)
│   │   └── __init__.py
│   │
│   ├── infra/                  # External integrations
│   │   ├── db.py               # PostgreSQL connection pool (asyncpg); DatabaseConfig carries per-mode host/port/db_name pairs + a testnet:bool flag (T-020b, see ADR-006)
│   │   ├── redis_client.py     # Redis connection & stream operations; RedisConfig carries per-mode host/port pairs + a testnet:bool flag (T-020b, see ADR-006)
│   │   └── exchange/
│   │       ├── binance_client.py        # Binance REST client (python-binance)
│   │       ├── binance_ws_client.py   # Binance WebSocket client (renamed from binance_ws_client_off.py in T-019c, see ADR-005)
│   │       ├── utils.py        # RateLimiter, CircuitBreaker, RetryConfig
│   │       └── __init__.py     # Global client instances
│   │
│   ├── llm/                    # LLM integration
│   │   ├── data_model.py
│   │   ├── openai_client.py
│   │   └── parsers.py
│   │
│   ├── news/                   # News feeds
│   │   ├── rss.py
│   │   └── tweets.py
│   │
│   ├── data_operations/        # Database CRUD
│   │   ├── discovered_pairs.py # Discovered pairs CRUD
│   │   └── positions.py        # Position CRUD
│   │
│   ├── monitoring/             # Observability
│   │   ├── metrics.py          # Prometheus counter/histogram definitions
│   │   └── __init__.py
│   │
│   ├── telegram_bot/           # Operator UI
│   │   ├── bot.py              # Bot initialization and lifecycle
│   │   ├── handlers.py         # Command handlers (/buy, /sell, /status, discovery flow)
│   │   ├── discovery_handlers.py   # Pair-discovery flow handlers
│   │   ├── discovery_state.py  # Per-chat DiscoveryState machine
│   │   ├── keyboards.py        # Inline keyboards
│   │   └── __init__.py
│   │
│   └── utils/                  # Utilities
│       ├── config.py           # Settings & YAML loading
│       ├── logging.py          # Async logging setup
│       ├── exceptions.py       # Custom exceptions
│       └── __init__.py
│
└── tests/
    ├── conftest.py             # Pytest fixtures (mocks, test data)
    ├── unit/                   # Per-module unit tests
    │   ├── test_consumer.py
    │   ├── test_discovered_pairs_crud.py
    │   ├── test_execution_engine.py
    │   ├── test_hybrid_position_manager.py
    │   ├── test_listeners.py
    │   ├── test_multi_pair.py
    │   ├── test_multivariant_strategy.py
    │   ├── test_pair_discovery.py
    │   ├── test_pair_strategy.py
    │   ├── test_position_crud.py
    │   ├── test_price_tracker.py
    │   ├── test_risk_manager.py
    │   ├── test_runner_market_collector_wiring.py
    │   ├── test_runner_symbol_cleanup.py
    │   ├── test_telegram_status.py
    │   ├── test_trade_manager.py
    │   ├── test_trend_strategy.py
    │   └── test_trend_strategy_multi_symbol.py
    └── integration/            # Full-flow integration tests (gated by `integration` marker)
        ├── test_binance_client_errors.py
        ├── test_binance_futures_client_integration.py
        ├── test_binance_ws_client_integration.py
        ├── test_collector_pair_strategy_engine.py
        ├── test_collector_restart_strategy_ticks.py
        ├── test_execution_engine_integration.py
        ├── test_market_collector_integration.py
        ├── test_pair_discovery_integration.py
        ├── test_position_manager_integration.py
        ├── test_runner_restart.py
        ├── test_streams_integration.py
        └── test_trade_manager_integration.py
```

### 11.1 Per-mode infrastructure (T-020 topology + T-034 binding per ADR-011)

The local `docker-compose.yml` defines six services — two docker
containers per (mode, app-role) pair, plus the four shared
infrastructure containers from T-020. Testnet and live share no
PostgreSQL cluster, no `redis-server` process, no `trading_app`
process, and no Telegram bot. The trading bot is deployed as
**one image, two services** in `docker-compose.yml`: a single
`trading-engine` image is used by both `app-testnet` and `app-live`,
each pointing at a different `env_file:` (`.env.testnet` /
`.env.live`). The `MODE=testnet|live` env var lives in the env
file, not the image. There is no runtime mode flip; the two
services are statically configured for one mode each.

| Service                | Role               | Image                                   | Host port | Volume             |
|------------------------|--------------------|-----------------------------------------|-----------|--------------------|
| `timescaledb-testnet`  | DB (testnet)       | `timescale/timescaledb:2.11.2-pg15`      | `5432`    | `tsdb_testnet`     |
| `timescaledb-live`     | DB (live)          | `timescale/timescaledb:2.11.2-pg15`      | `5433`    | `tsdb_live`        |
| `redis-testnet`        | Stream bus (testnet) | `redis:7.2-alpine`                    | `6379`    | `redis_testnet`    |
| `redis-live`           | Stream bus (live)  | `redis:7.2-alpine`                      | `6380`    | `redis_live`       |
| `app-testnet`          | Trading engine (testnet) | `trading-engine:<sha>` (shared)  | `8000`    | `trading_logs`     |
| `app-live`             | Trading engine (live)    | `trading-engine:<sha>` (shared)  | `8001`    | `trading_logs`     |
| `migration-testnet`    | Alembic one-shot (testnet) | `trading-engine:<sha>` (shared) | —         | —                  |
| `migration-live`       | Alembic one-shot (live)    | `trading-engine:<sha>` (shared) | —         | —                  |

**Service-to-stack binding (T-034, ADR-012 § D1).** The
`app-testnet` service's `env_file: - .env.testnet` carries
`DATABASE_HOST=timescaledb-testnet` + `REDIS_HOST=redis-testnet` +
testnet creds; the `app-live` service's `env_file: - .env.live`
carries `DATABASE_HOST=timescaledb-live` + `REDIS_HOST=redis-live`
+ live creds. Both services run the same `trading-engine:<sha>`
image; the env file is the per-service identity. The two-stack
topology from T-020 / ADR-006 § D1 is preserved unchanged; only
the per-service *binding* to one of the two stacks changes (now
expressed via env file, not the image).

**Per-service env-var contract (ADR-011 § D3, D4, D5; ADR-012 §
D1, D3).** Each `app-*` service's env file carries a single set
of credentials and a single `MODE` env var:

- `MODE=testnet` (in `.env.testnet`) or `MODE=live` (in
  `.env.live`).
- `BINANCE_API_KEY` / `BINANCE_API_SECRET` (single set; the prior
  T-019e `BINANCE_TESTNET_API_KEY` / `BINANCE_LIVE_API_KEY` names
  are no longer recognised).
- `DATABASE_HOST` / `DATABASE_PORT` / `DATABASE_NAME` (single set;
  the prior `DATABASE__TESTNET_HOST` / `DATABASE__LIVE_HOST` names
  are no longer recognised).
- `REDIS_HOST` / `REDIS_PORT` (single set; the prior
  `REDIS__TESTNET_HOST` / `REDIS__LIVE_HOST` names are no longer
  recognised).
- `TELEGRAM_BOT_TOKEN` / `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` /
  `TELEGRAM_CHAT_ID` (single set; each env file carries only its
  own bot's creds — `.env.testnet` has the testnet bot, `.env.live`
  has the live bot). `TelegramConfig` is a 4 single-set field
  config; the original ADR-011 D5 8 per-mode + `active()` design
  was reverted in `c6549e5` to the 4-field design matching the
  Binance / DB / Redis collapse.
- The `TelegramBot` constructor reads `config.bot_token` /
  `config.api_id` / `config.api_hash` directly from
  `TelegramConfig` and passes them to `pyrogram.Client(...)`;
  `on_position_update` + `on_telegram_notification` use
  `self.config.chat_id`.

**No runtime mode switch (ADR-011 § D2).** `src/runner.py` no longer carries a `Mode` enum, a `Runner._mode_lock`, a `RunnerBusy` exception, or a `Runner.switch_mode` method. The Telegram UI no longer carries a `/mode` command, a `handle_switch_mode` handler, a `handle_mode_status` handler, a `_get_mode_label` keyboard helper, or the `[🧪 Testnet | 🔄 Switch to …]` row in the persistent reply keyboard. The static-guard test `tests/unit/test_runner_no_switch_mode.py` asserts that `src/runner.py` does not contain the strings `"switch_mode"`, `"Mode.TESTNET"`, `"Mode.LIVE"`, or `"RunnerBusy"`. The "switch" workflow becomes: stop the old container, restart the new compose service with the right env file. The operator may have both running simultaneously for cross-validation; the cross-mode flip is a `docker compose restart app-testnet` (or `app-live`), not an in-process state mutation.

**Per-mode Telegram bots.** Each env file carries only its own bot's creds: `.env.testnet` has the testnet bot token + chat ID; `.env.live` has the live bot token + chat ID. Each image registers its own bot with BotFather. There is no shared chat; testnet alerts and live alerts do not mix. Operator creates a second Telegram bot before T-034d deploy (see ADR-012 "Deploy sequence" step 1).

**Default mode is testnet when `MODE` is unset** (preserved from ADR-006 § D4 as a build-time default, not a runtime flag). `Settings()` with no `MODE` env var binds to `"testnet"`; an operator who wants to start a live service must set `MODE=live` in `.env.live` (the env file used by `app-live`).

**The two-stack Docker topology (ADR-006 § D1) is preserved unchanged.** Testnet and live still share no PostgreSQL cluster and no `redis-server` process. A `FLUSHDB` typo or a misbehaving migration in one mode still cannot affect the other. The DB-name suffix trick (`trading_testnet` / `trading_live`) is still gone; the topology is the identity. `POSTGRES_DB` is the same on both TimescaleDB containers (`trading_db`); the host port differs.

---

## 12. Module Responsibilities

| Module | Responsibility | Stateful? |
|--------|---------------|-----------|
| `main.py` | FastAPI app, health/metrics endpoints, startup/shutdown | No |
| `runner.py` | Orchestrates all services, strategy lifecycle, APScheduler + ProcessPoolExecutor | No |
| `domain.py` | Core domain models (Pydantic), shared across all layers | No |
| `market_collector/` | WebSocket ingestion, tick parsing, publishing to Redis | No |
| `strategies/*` | Signal generation (pairs, multivariate, trend, LLM) | No |
| `execution/` | Atomic multi-leg order execution (exchange + paper) | No |
| `trade_manager.py` | Signal validation, execution routing, position sync | No |
| `pair_discovery/` | Pair discovery engine + scheduled PairDiscoveryJob | No |
| `risk_manager/` | Stop-loss, trailing stop, take-profit, timeout monitoring | Yes |
| `portfolio_manager.py` | PnL aggregation per strategy and symbol | No |
| `position_manager/` | Position lifecycle, P&L tracking (hybrid Redis+PG) | Yes |
| `infra/exchange/` | Binance REST/WebSocket clients, rate limiting | No |
| `infra/db.py` | PostgreSQL connection pool (asyncpg) | No |
| `infra/redis_client.py` | Redis connection, KV, Streams operations | No |
| `streams/` | Redis Streams publisher/consumer abstractions, shared parsers | No |
| `telegram_bot/` | Manual trading commands, position monitoring | No |
| `monitoring/metrics.py` | Prometheus metrics definitions | No |
| `utils/config.py` | YAML config loading, Settings model | No |
| `utils/logging.py` | Async logging setup (loguru) | No |

---

## 2.5 Exchange Client Architecture

> Renumbered from its previous position at the end of the document. The original ordering
> was a numbering bug — this section logically belongs alongside the other component
> descriptions in § 2.

**Technology**: `python-binance` `AsyncClient` (native async, no thread pool)

Replaced the official Binance SDK with python-binance for:
- Native async (no `asyncio.to_thread()` overhead)
- Plain dict responses (no Pydantic model unwrapping)
- Direct method calls (no fragile string-to-method mapping)

Wrapped with custom resiliency:
- **RateLimiter**: Token-bucket, weight-based (2400 weight/min for futures)
- **CircuitBreaker**: Opens after 5 failures, half-open after 60s recovery
- **Retry**: Exponential backoff with jitter, 3 attempts by default
- **Key normalization**: Converts Binance API camelCase to snake_case recursively
- **Domain model mapping**: All methods return typed domain models directly

Error handling: raises `BinanceClientError` on persistent failure. Callers use try/except or get typed data.

---

## 13. Observability

**Prometheus Metrics:**
- **Counters:**
  - `trading_signal_count` - Total signals generated per strategy
  - `orders_executed_total` - Total orders executed
  - `positions_opened_total` - Total positions opened
  - `execution_failures_total` - Total execution failures
- **Histograms:**
  - `execution_latency_seconds` - Order execution latency distribution
  - `strategy_processing_duration_seconds` - Strategy processing time
- **Gauges:**
  - `active_positions` - Current open positions
  - `unrealized_pnl_usd` - Total unrealized P&L

**FastAPI Endpoints:**
- `GET /health` - Liveness check
- `GET /metrics` - Prometheus metrics (Prometheus scrapes)
- `GET /ready` - Readiness check (DB, Redis, Exchange connectivity)

---

## 13.5 Position Reconciler

Scheduled job that compares the open positions recorded in PostgreSQL
(source of truth, exposed by `BasePositionManager`) against the open
positions reported by Binance Futures. Its sole job is to **detect and
alert on divergence** — it never mutates state and never places orders.

This addresses a class of silent failures that the rest of the system
cannot see: a `CLOSE` order that filled on the exchange but failed to
reach the DB, a partial fill that the execution engine did not record, an
orphan position opened manually on the exchange, or a strategy bug that
left a leg stranded. The reconciler is the operator's safety net.

**The two binding decisions for this section are recorded in
[ADR-004](adrs/adr-004-position-reconciler-policy.md).** Per methodology
§14, they are immutable; changes require a new ADR that supersedes
ADR-004. The summary below is a pointer — the ADR is authoritative.

1. **Detect-only.** See ADR-004 § "Decision 1". The reconciler is
   read-only on both sides. Any remediation is an explicit operator
   action through `TradeManager.close_position()` or a manual Binance
   UI intervention. Auto-correction would let a buggy reconciler lose
   money.
2. **Source of truth read is direct.** See ADR-004 § "Decision 2". DB
   positions are read from `BasePositionManager.get_all_active_positions()`.
   The reconciler does **not** route through `PortfolioManager`.
3. **Granularity is per-leg net quantity, not per-row.** A multi-leg
   pair that bought BTC and sold ETH shows up as a single `(BTCUSDT,
   LONG) → qty_buy − qty_sell` and `(ETHUSDT, SHORT) → qty_sell` on both
   sides. This collapses dust and lets the comparison tolerate a
   position that has been partially closed one leg at a time.
4. **No hot-path coupling.** The reconciler runs on APScheduler, never
   inside strategy ticks, the risk manager loop, or execution. A
   reconciler failure cannot affect trade flow.

### 13.5.1 Engine (`src/position_reconciler/engine.py`)

Pure function. No I/O, no async, no logging, no metrics. Takes already
fetched DB and Binance state and returns a `ReconciliationReport`.

Inputs:
- `db_positions: List[Position]` — from `position_manager.get_all_active_positions()`
- `exchange_positions: List[PositionInfo]` — from `exchange_client.account_info()['positions']`
- `tolerance_pct: float = 0.001` (0.1 % of qty)
- `min_step_qty: float = 0.0` (per-symbol `LOT_SIZE.step_size`, future enhancement to fetch from `BinanceClient.get_symbol_info`)

Behaviour:
1. Aggregate DB `PositionLeg` rows to `(symbol, side) → net qty`.
   - `side ∈ {"LONG", "SHORT"}` already matches the DB schema.
   - For a single leg `quantity` is the abs value; the side is in `leg.side`.
2. Resolve Binance `position_amt` against `position_side`:
   - `position_side == "BOTH"` → a single leg with sign of `position_amt`
     (positive = LONG, negative = SHORT).
   - `position_side == "LONG"` / `"SHORT"` → one leg on that side; `position_amt`
     is always ≥ 0 for the active side.
   - Filter to `position_amt != 0` to skip flat symbols.
3. For each `(symbol, side)`:
   - both sides present → compare `|db − ex| ≤ max(db * tolerance_pct, min_step_qty)`. Above threshold → `Discrepancy(type=MISMATCH)`.
   - DB only → `Discrepancy(type=MISSING_ON_EXCHANGE)`.
   - exchange only → `Discrepancy(type=ORPHAN_ON_EXCHANGE)`.
4. Return `ReconciliationReport(checked=N, discrepancies=[...], duration_ms=...)`.

### 13.5.2 Job (`src/position_reconciler/job.py`)

Async `check()` method. Pulls data, runs the engine, updates metrics,
sends alerts.

- Dependencies injected: `BasePositionManager`, `BinanceClient`,
  `PositionReconcilerConfig`.
- Telemetry: 4 new metrics in `src/monitoring/metrics.py` —
  - `position_reconciliation_runs_total{result}` counter
  - `position_reconciliation_last_success_timestamp` gauge
  - `position_reconciliation_discrepancies_total{type}` counter
  - `position_reconciliation_duration_seconds` histogram
- Alerting: best-effort Telegram via
  `trading_bot.bot.send_message(chat_id, text)`. Failures swallowed
  (mirrors `trade_manager._notify_telegram`,
  `pair_discovery/job._notify_telegram`). One message per run, only if
  the report has ≥1 discrepancy, deduped per `(type, symbol, side)`
  within `config.alert_cooldown_sec`.
- Error policy: a `BinanceClientError` or `asyncpg.PostgresError` is
  logged, increments `result="error"`, and does **not** alert
  (transient failure — the next tick will retry).
- The Redis live-PnL layer is **not** read; only DB and Binance matter
  for reconciliation.

### 13.5.3 Unified scheduler abstraction (`src/scheduler/`) — T-025; binding (see ADR-008)

All scheduled work in the runner goes through one abstraction. The
`AsyncIOScheduler` is owned privately by `Scheduler`; no other code
in the project calls `add_job` or `remove_job` on it directly.

`src/scheduler/base.py::BaseJob` — abstract contract every job implements:
- `job_id: str` — unique within the runner; used as the APScheduler job id.
- `interval_sec: float` — `> 0`; validated in `__init_subclass__`.
- `enabled: bool = True` — short-circuits `Scheduler.start()` from registering.
- `async def run(self) -> None` — the tick body. Abstract.
- Optional `async def setup(self)` / `async def teardown(self)` — no-op defaults.

`src/scheduler/scheduler.py::Scheduler`:
- Owns one `apscheduler.schedulers.asyncio.AsyncIOScheduler` as a private
  attribute. Constructor accepts an optional external `apscheduler` kwarg
  for tests that need a real instance; no public accessor.
- `add_job(job: BaseJob) -> None` — appends to the internal job list.
- `start() -> None` — idempotent. First call starts the inner
  `AsyncIOScheduler` and registers every `enabled` job via
  `apscheduler.add_job(job.run, "interval", seconds=job.interval_sec,
  id=job.job_id, replace_existing=True)`. Subsequent calls are no-ops.
- `stop() -> None` — calls `apscheduler.shutdown(wait=False)`. After
  `stop()`, the `Scheduler` is one-shot; re-create it for a fresh
  `start()`.
- `remove_job(job_id: str) -> None` — idempotent; swallows
  `JobNotFoundError`. Useful for tests; not on the runner's hot path.

Conforming jobs (all `BaseJob` subclasses):
- `src/market_collector/jobs.py::MarketCollectorRestartJob` —
  `job_id="market_collector_restart"`, `interval_sec` from
  `config.market_collector.rediscover_interval_sec`, `run` = `await
  self._collector.restart()`. Canonical "add a new job" example
  (ADR-008 D4).
- `src/market_collector/jobs.py::TickerHeartbeatJob` —
  `job_id="ticker_heartbeat"`, `interval_sec` from
  `config.market_collector.sample_interval_sec` (default 1.0s), `run`
  reads the collector's `_last_known_tick` cache and re-publishes
  each entry to `market_data:{sym}` + `market_data:all`. Gives
  sparse-tick pairs a steady heartbeat (T-029). Last-price
  semantics; never fabricates a price; pausable via
  `Scheduler.pause_job("ticker_heartbeat")`.
- `src/pair_discovery/job.py::PairDiscoveryJob` — `job_id="pair_discovery"`,
  `interval_sec` from `discovery_engine.check_interval_sec`,
  **singleton** with no strategy reference (T-026; see
  [ADR-009](adrs/adr-009-pair-discovery-decoupling.md)). The runner
  injects `crud=self.discovered_pair_crud` at construction; the job's
  `_should_run` queries `crud.get_active_pairs(strategy_name=self.strategy_name)`
  and is a no-op when active pairs exist. The runner does NOT call
  `set_strategy` / `clear_strategy`; those mutators and the `strategy`
  constructor arg are gone (ADR-009 D1/D3 amend ADR-008 D3). The
  per-strategy "auto-select" opt-in is a strategy-side concern
  (`PairSourceConfig.auto_select`); the job runs unconditionally for
  its configured `strategy_name`.
- `src/position_reconciler/job.py::PositionReconcilerJob` —
  `job_id="position_reconciler"`, `interval_sec` from
  `config.position_reconciler.interval_sec`, `enabled` from
  `config.position_reconciler.enabled`, `run` body = the previous
  `check()` body (T-018).

Runner integration (`src/runner.py`):
- `_build_core_resources` builds `Scheduler()` instead of an
  `AsyncIOScheduler` directly.
- `_setup` constructs the three jobs and passes them to
  `self.scheduler = Scheduler(jobs=[...])`. The two `*_scheduler.py`
  wrappers (deleted in T-025) and the inline `add_job` call in
  `_schedule` (also deleted) are gone.
- `_schedule` is one line: `self.scheduler.start()`.
- `stop()` calls `self.scheduler.stop()` (replaces the previous
  `scheduler.shutdown(wait=False)`).
- `switch_mode` rebuilds the `Scheduler` against the new mode's
  resources; the three jobs are reconstructed and re-registered
  against the new `Scheduler`.
- `start_strategy("pairs_strategy")` does **not** call
  `self.pair_discovery_job.set_strategy(strategy)` (T-026 amended
  ADR-008 D3; the job is no longer strategy-bound). The runner
  calls `await self._trigger_discovery_for(name)` which queries
  the DB and, if empty, fires `asyncio.create_task(job.run())`.
- `pause_strategy("pairs_strategy")` does **not** call
  `self.pair_discovery_job.clear_strategy()` (same reason).

The two `*_scheduler.py` files (`src/pair_discovery/scheduler.py` and
`src/position_reconciler/scheduler.py`) and the inline market-collector
`add_job` call are deleted. There is one scheduler abstraction in the
project, in `src/scheduler/`.

Config (`src/utils/config.py` + YAML):
```yaml
position_reconciler:
  enabled: true
  interval_sec: 300            # 5 min default
  quantity_tolerance_pct: 0.001  # 0.1 % of qty
  alert_cooldown_sec: 300      # dedupe per (type, symbol, side)
```

### 13.5.4 Test strategy

- `tests/unit/test_position_reconciler_engine.py` — pure function
  coverage of all branches (empty, match, mismatch, missing, orphan,
  multi-leg collapse, tolerance edge cases, dust). Target 100 % line
  coverage on `engine.py`.
- `tests/unit/test_position_reconciler_job.py` — mocked
  `BasePositionManager` + `BinanceClient`; assert metric labels, alert
  formatting, cooldown, error containment.
- `tests/unit/test_base_job.py` — BaseJob conformance (`__init_subclass__`
  validation; `run` abstract; etc.).
- `tests/unit/test_scheduler.py` — `Scheduler` behaviour using a fake
  `BaseJob` (start idempotency, enabled short-circuit, add_job/remove_job
  lifecycle, stop calls shutdown).
- `tests/integration/test_position_reconciler_integration.py` — gated
  by `integration` marker; end-to-end run with the real job and a real
  `AsyncIOScheduler` injected via `Scheduler(jobs=[...], apscheduler=aps)`,
  asserting metrics scrape cleanly and the alert path fires only on
  real discrepancies.

### 13.5.5 Known follow-ups (NOT in scope of T-018)

- Per-symbol `step_size` lookup to replace the global `min_step_qty`.
- Hedge-mode (`position_side` per side) — currently one-way only.
- Skip-recently-closed filter (positions closed in the last 60s) to
  avoid false positives from in-flight closes.
- Per-strategy discrepancy breakdown in the Telegram message.

### 13.6 Strategy pause levels (T-038; binding, see ADR-014)

`PairsStrategy` has two orthogonal lifecycle controls:

| Control    | Values                                                  | Effect                                                                                |
|------------|---------------------------------------------------------|---------------------------------------------------------------------------------------|
| `is_listening` | `True` / `False` (existing)                         | Consumer on/off. `False` = "completely shut" — no ticks, no accumulation, no signals. |
| `pause_level`  | `PauseLevel.NONE` / `ENTRIES` / `ENTRIES_AND_EXITS` | Gates the decision paths in `process_pair`. Consumer keeps running in all values.    |

The pause level is the new state. It is set via
`strategy.set_pause_level(level)` and dispatched by the runner via
`Runner.set_pause_level(name, level)`. The pre-existing
`Runner.pause_strategy(name)` is the "⏹ Shut" full-stop path and is
unchanged.

**Decision paths in `process_pair`** (`src/strategies/pair_strategy.py:573`):

| `pause_level`         | Spread analysis | Position DB call | `_manage_entries` | `_manage_exits` |
|-----------------------|-----------------|------------------|-------------------|-----------------|
| `NONE`                | ✅              | ✅               | ✅                | ✅              |
| `ENTRIES`             | ✅              | ✅               | ❌ (skipped)      | ✅              |
| `ENTRIES_AND_EXITS`   | ❌ (short-circuit at the top) | ❌     | ❌                | ❌              |

`on_tick` always calls `tracker.add_tick(tick)` in every pause level
(including `ENTRIES_AND_EXITS`); this is the "I won't lose the
accumulated prices" property. The periodic `_cleanup_and_sync()`
also keeps running. The market collector keeps the WS subscription
alive in every pause level because the strategy's `is_listening`
stays `True` — only the decision paths are gated.

**Risk manager + pair discovery** are independent of `pause_level`:

- `RiskManager` runs on its own consumer subscription and publishes
  `FORCE_CLOSE` signals for SL / TP / timeout in all states. This
  protects capital: an open position that hits the SL while the
  strategy is in `ENTRIES_AND_EXITS` is still closed by the risk
  manager. The "emergency freeze everything" mode is a separate ADR
  if needed.
- `PairDiscoveryJob` keeps running in `ENTRIES` and
  `ENTRIES_AND_EXITS` so the operator resumes into a fresh pair
  set. The "⏹ Shut" path (via `Runner.pause_strategy`) does pause
  the job (preserved existing behavior).

**Dispatcher contract** (`src/runner.py::Runner.set_pause_level`):

- Single entry point for the partial-pause levels + the
  `PauseLevel.NONE` (resume) transition.
- Does NOT call `strategy.stop_listening()` (the consumer stays
  running).
- Does NOT touch the `Scheduler` or the pair-discovery job.
- Strategies that do not implement `set_pause_level` (e.g.
  `trend_strategy`, `multivariant_strategy`) are silently skipped
  with a warning; the full-stop path `pause_strategy(name)` is
  their only option.

**Telegram UI** (`src/telegram_bot/keyboards.py`):

- Per-strategy button in the strategies keyboard is 3-way, driven
  by `(is_listening, pause_level)`:
  - `is_listening=False` → `▶️ Start <name>` (existing)
  - `is_listening=True, pause_level=NONE` → `⏸ Pause… <name>`
    (opens the submenu)
  - `is_listening=True, pause_level=ENTRIES` or
    `ENTRIES_AND_EXITS` → `▶️ Resume` + `🔧 Change pause` row
- Per-strategy submenu (`get_strategy_pause_submenu`) renders 3
  explicit pause options + a back row + a current-state header.
  No "Full" / "Resume" row in the submenu (per operator review:
  "there's no need in full. full is basically shutting"); the
  per-strategy "Resume" button is the natural "back to Full"
  surface.
- The "⏹ Shut" row uses the two-tap confirm pattern (matches
  `_handle_invalidate_confirm_callback` and
  `_handle_close_position_callback`); the confirm tap fires
  `Runner.pause_strategy(name)` which is the existing full-stop
  path.
- A new `/pause_level <strategy> <level>` slash command exposes
  the levels for power users / scripts (`entries` / `all` / `none`
  / `shut`).

### 13.6.1 Test strategy

- `tests/unit/test_pair_strategy.py::TestPauseLevel` — 14 tests
  covering: default level is `NONE`; `set_pause_level` transitions
  the state + derived flags; convenience helpers
  (`pause_entries` / `pause_entries_and_exits` / `resume`);
  `process_pair` short-circuits in `ENTRIES_AND_EXITS`; `process_pair`
  runs exits but skips entries in `ENTRIES`; `process_pair` runs
  both in `NONE` (regression); `on_tick` keeps adding to the price
  trackers in every pause level; `start_listening` resets to
  `NONE`; `stop_listening` does not touch `pause_level`;
  `get_metrics` exposes the new fields.
- `tests/unit/test_runner_set_pause_level.py` — 6 tests covering:
  dispatcher calls `strategy.set_pause_level` once; does NOT call
  `stop_listening`; does NOT pause the pair-discovery job; skips
  strategies that do not implement `set_pause_level`; skips
  unknown strategy names; resume via `PauseLevel.NONE`.
- `tests/unit/test_telegram_pause_callbacks.py` — 22 tests
  covering: `_parse_strategy_from_callback`,
  `_parse_pause_level_callback`, `_strategy_states`,
  `handle_pause_level` slash command.
- `tests/unit/test_telegram_bot_keyboards.py` — 9 new tests
  covering: 3-way per-strategy button, submenu renders 3 explicit
  pause options + back + current-state header, submenu's "Shut"
  row uses `pause_shutdown:` callback, `get_shutdown_confirm_keyboard`
  renders Confirm/Cancel, no `import src.strategies` in the
  keyboards module (pure-function contract preserved).
- `tests/unit/test_telegram_status.py` — 4 new tests covering the
  status display line (`Pause level: …` + `(entries blocked,
  exits blocked)` flags); the line is omitted when the strategy
  is fully shut (`is_listening=False`).


### 13.7 Dry-run mode (T-039; binding, see ADR-015)

A global `dry_run: bool = False` flag on `ExecutionConfig` (binds from `EXECUTION__DRY_RUN` env var or `execution: {dry_run: true}` in the YAML) lets the operator run the app against **Binance Live** for market data, account info, and position information, but **never place real orders, never change leverage / margin, and never persist position state**. The new "live data, no orders" mode composes with the existing `execution_mode` enum (see ADR-015 D1 for the 4 valid combinations). The field is **startup-only** — there is no runtime mutation path, no `Runner.set_dry_run` dispatcher, no Telegram UI, no flip-ON guard. The operator changes the mode by editing the env file and restarting the container (mirrors the `MODE` startup-only pattern from ADR-011 § D2 / ADR-012). The static-guard test `tests/unit/test_runner_no_runtime_dry_run.py` pins the no-runtime-mutation invariant (mirrors `tests/unit/test_runner_no_switch_mode.py` from ADR-011/ADR-012).

#### 13.7.1 The `dry_run: bool` flag on `ExecutionConfig` (ADR-015 D1)

`src/execution/base.py` gains the new field:

```python
class ExecutionConfig(BaseModel):
    execution_mode: Literal["paper", "exchange"] = "exchange"
    dry_run: bool = False  # binds from EXECUTION__DRY_RUN
    # ... existing fields ...
```

Default `False` preserves the current real-live default (no breaking change). The flag is orthogonal to `execution_mode`; the four valid combinations are `paper + dry_run=false` (current paper), `paper + dry_run=true` (self-contained simulation with `[DRY-RUN]` markers), `exchange + dry_run=false` (current real-live), `exchange + dry_run=true` (the new "live data, no orders" mode).

The field binds from `EXECUTION__DRY_RUN` (via the existing `env_nested_delimiter = "__"` on `Settings`) or from `execution: {dry_run: true}` in the YAML. The field is **immutable at runtime**: no `set_dry_run` setter on any component, no `Runner.set_dry_run` dispatcher, no Telegram UI, no flip-ON guard. The runner threads the value to `init_position_manager(..., dry_run=...)` and to the `PositionReconcilerJob.__init__(..., dry_run=...)` at construction time. To change dry-run, the operator edits the env file and restarts the container.

#### 13.7.2 Execution engine short-circuits (ADR-015 D2)

`src/execution/exchange.py::ExchangeExecutionEngine._execute_leg` (line 113) checks `self.config.dry_run` at the top; if True, it skips `_ensure_leverage_and_margin` + `self.client.place_order` + `_poll_order_status` and fabricates a `FILLED` `Order` with `order_id="DRYRUN-{uuid}"` + `avg_price` from `leg.price` (or a `bookTicker` pull via `self.client.fetch_order_book(symbol=leg.symbol, limit=1)` for fill realism; the call is best-effort, with `leg.price` as fallback if it fails). `_rollback` short-circuits on `dry_run=True` (no real orders to reverse). `PaperExecutionEngine` is **unaffected** by the flag (the pre-flight grep `rg "dry_run" src/execution/paper.py` returns 0 matches; pinned by `tests/unit/test_exchange_dry_run.py::test_paper_engine_unaffected`).

A loud startup banner is logged once at engine `__init__` time so the operator sees the dry-run state immediately in the container logs:

```python
logger.warning(
    "DRY-RUN MODE IS ACTIVE (EXECUTION__DRY_RUN=true). "
    "Orders will be simulated, not placed. "
    "Positions will be in memory only. "
    "To disable, set EXECUTION__DRY_RUN=false and restart."
)
```

Loud `logger.info(f"[DRY-RUN] Would have placed {side} {qty} {symbol} @ {price}")` on every stubbed fill, plus a `dry_run_simulated_orders{side=leg.side, symbol=leg.symbol}` Prometheus counter increment (gated on `dry_run=True` only; live mode never increments). The counter is exposed via the existing `/metrics` endpoint (no endpoint change).

**No `set_dry_run` setter on the engine.** The value is read once from `self.config.dry_run` at construction time and is never mutated.

#### 13.7.3 Position manager shadow mode (ADR-015 D3)

`src/position_manager/hybrid.py::HybridPositionManager.__init__` gains `dry_run: bool = False` (stored as `self.dry_run`); the runner threads the value from `config.execution.dry_run` through `init_position_manager(..., dry_run=...)` at construction time. When `dry_run=True`:

- `create_position` (line 162) builds the `Position` in memory but skips `self.position_crud.create(...)` (no DB write) and `self._store_pnl_in_redis(...)` (no Redis write); the `positions:opened` event still publishes (the `PairCloseListener` chain reacts as if a real position opened).
- `close_position` (line 251) skips `self.position_crud.update_pnl(...)` + `self.position_crud.close_position(...)` + `self._cleanup_redis_pnl(...)`; the `positions:closed` event still publishes.
- `_store_pnl_in_redis` + `_cleanup_redis_pnl` short-circuit at the top with `if self.dry_run: return`.
- `update_active_positions_by_symbol` is unchanged (read-only w.r.t. DB / Redis).

`InMemoryPositionManager` gets the same `dry_run: bool = False` constructor arg for API parity (the runner threads the same value to both managers via `init_position_manager`). `init_position_manager` threads the new kwarg through.

**No `set_dry_run` setter on the manager.** The value is read once at construction time and is never mutated.

#### 13.7.4 `PositionReconcilerJob` skip-alerts-when-dry-run guard (ADR-015 D4)

`src/position_reconciler/job.py` shares the same persistence-boundary concern: in dry-run, the exchange-vs-local-DB diff is always empty (the local DB has no real positions, and the dry-run stub never opens real positions on the exchange), so the alerts would be false-positive noise. The reconciler's `__init__` gains `dry_run: bool = False` (stored as `self.dry_run`); the runner threads the value from `config.execution.dry_run` at construction time. The reconciler short-circuits alert publishing when `dry_run=True`; the `account_info` + `futures_position_information` calls are still made (for metrics visibility). The reconciler's periodic cadence is unchanged.

**No `set_dry_run` setter on the reconciler.** The value is read once at construction time and is never mutated.

The risk manager stays armed in all states: it reads shadow positions from `self._positions_cache`, computes PnL against the live bookTicker, and publishes `FORCE_CLOSE` signals on SL/TP/timeout breaches. The operator sees the "would-have-fired" log lines with real PnL numbers (not signal-time prices). The (stub) execution engine + (stub) position manager handle the close in memory; the lifecycle events still publish so downstream consumers see the full would-have-been flow.

#### 13.7.5 No runtime mutation; no Telegram UI (ADR-015 D5)

The `dry_run` field is **structurally immutable at runtime**:

- **No `set_dry_run` method on any component** — the engine, the position manager, the in-memory position manager, and the position reconciler all read the value at construction time and never expose a setter.
- **No `Runner.set_dry_run` dispatcher** — the runner is not a mutation site; the operator cannot trigger an in-process flip.
- **No flip-ON guard** — the guard is moot: with no dispatcher, the operator who wants to enter dry-run mid-trade must close all open positions and restart the container (or run dry-run in a separate `app-testnet` container with `EXECUTION__DRY_RUN=true` and no real positions).
- **No Telegram UI** — no `🧪 Dry-Run` row in the main keyboard, no `🧪 DRY` header badge, no submenu, no two-tap confirm flow, no `/dry_run on|off|status` slash command, no `handle_dry_run` slash handler, no `_handle_dry_run_toggle_callback` / `_handle_dry_run_confirm_callback` / `_handle_dry_run_cancel_callback` handlers, no `get_dry_run_keyboard` / `get_dry_run_confirm_keyboard` builders, no `BTN_DRY_RUN` constant. The keyboard module is unchanged.
- **No `Runner.get_metrics` change for dry-run** — the method (if it exists) does not gain a `dry_run` field.
- **No status display line for dry-run** — the `handle_status_*_button` functions in `src/telegram_bot/handlers.py` are unchanged.

The operator's visibility surface is: (a) the loud startup banner logged at engine `__init__` (visible in `docker logs` immediately on container start); (b) the per-fill `[DRY-RUN]` log line (grep-able); (c) the `dry_run_simulated_orders` Prometheus counter (visible in Grafana via `/metrics`; non-zero only in dry-run); (d) the env file itself (the source of truth for the deploy-time configuration). The container restart is a small cost; the structurally-immutable design is worth more than the runtime convenience.

The static-guard test `tests/unit/test_runner_no_runtime_dry_run.py` (new) pins the no-runtime-mutation invariant: the test greps `src/` for `engine.config.dry_run = ` / `manager.dry_run = ` / `runner.config.execution.dry_run = ` patterns and for any `set_dry_run(` method definitions or calls, and asserts zero matches outside the config definition. The test mirrors `tests/unit/test_runner_no_switch_mode.py` from ADR-011 / ADR-012.

#### 13.7.6 Test strategy

~22 new unit tests spread across 4 new test files (down from the ~55-test Telegram-toggle design):

- `tests/unit/test_exchange_dry_run.py` (~10): `ExecutionConfig.dry_run` defaults + env binding from `EXECUTION__DRY_RUN` + YAML binding; `_execute_leg` short-circuits when `dry_run=True` (no `place_order` / `set_leverage` / `set_margin_type` / `_poll_order_status` calls; fabricated `Order` shape with `DRYRUN-<uuid>` prefix + `avg_price` from `leg.price` / `bookTicker`); `_rollback` short-circuits when `dry_run=True`; the Prometheus counter increments on each stubbed fill and is silent on real fills; the `[DRY-RUN]` log line is emitted on each stubbed fill; the startup banner is logged at engine `__init__` when `dry_run=True`; the paper engine is unaffected (pre-flight grep `rg "dry_run" src/execution/paper.py` returns 0).
- `tests/unit/test_hybrid_position_manager_dry_run.py` (~8): `dry_run` constructor default; `create_position` skips the DB write + the Redis write when `dry_run=True` (but still returns the in-memory `Position` and publishes `positions:opened`); `close_position` skips the DB writes + the Redis cleanup when `dry_run=True` (but still returns the closed in-memory `Position` and publishes `positions:closed`); `_store_pnl_in_redis` + `_cleanup_redis_pnl` are skipped; `update_active_positions_by_symbol` is unchanged in both modes (regression).
- `tests/unit/test_position_reconciler_job_dry_run.py` (~3): no alert published when `dry_run=True`; alert published when `dry_run=False` (regression); `account_info` still called in both modes (for metrics visibility).
- `tests/unit/test_runner_no_runtime_dry_run.py` (~1 static-guard): mirrors `test_runner_no_switch_mode.py`; asserts no `engine.config.dry_run = ` / `manager.dry_run = ` / `runner.config.execution.dry_run = ` patterns in `src/`; asserts no `set_dry_run(` method definitions or calls in `src/`; the static-guard test runs as part of `make test-unit` and fails if a future contributor re-introduces a runtime-mutation path.

Pre-flight greps (T-039f final pre-flight):

- `rg "engine\.config\.dry_run\s*=" src/` → 0 matches (no runtime mutation outside the engine).
- `rg "manager\.dry_run\s*=" src/` → 0 matches (no runtime mutation outside the manager).
- `rg "runner\.config\.execution\.dry_run\s*=" src/` → 0 matches (no runtime mutation outside the config).
- `rg "set_dry_run\(" src/` → 0 matches (no `set_dry_run` method exists; the field is read-only at runtime).
- `rg "EXECUTION__DRY_RUN" src/ tests/` → matches only in `config.py` (the env binding) + the new test files + the `.env.testnet.template` / `.env.live.template` (the operator-facing surface).
- `rg "dry_run" src/execution/paper.py` → 0 matches (the paper engine is unaffected; the flag is a no-op for paper).
- `rg "BTN_DRY_RUN" src/` → 0 matches (no Telegram UI; the keyboard module is unchanged).
- `rg "handle_dry_run" src/` → 0 matches (no Telegram slash command).

The static-guard test `tests/unit/test_runner_no_runtime_dry_run.py` passes.

No new integration tests: the existing `test_execution_engine_integration.py` + `test_trade_manager_integration.py` + `test_position_manager_integration.py` cover the real paths; the dry-run path is a pure short-circuit, no integration test needed.

### 13.8 Per-pair/basket risk from spread variance (T-044; binding, see ADR-018)

The risk manager's single global `stop_loss_pct` and `max_holding_period` are
replaced with per-position thresholds derived from pair/basket discovery
statistics.

#### 13.8.1 Contract: risk manager reads metadata (ADR-018 D1)

`RiskManager._check_positions_for_symbol` checks
`position.metadata.get("stop_loss_pct")` before falling back to
`self.config.stop_loss_pct`. The same pattern applies to
`max_holding_period`. This is a ~2-line change in the risk manager — no
new config fields, no new component contracts, no strategy-awareness.

The trailing-stop and take-profit logic remain global (scoped to a future
ADR if needed).

#### 13.8.2 Pairs: formula (ADR-018 D3)

```python
# open_position() in PairsStrategy
avg_entry_price = (price1 + abs(ratio) * price2) / 2
stop_loss_pct = config.stop_loss_spread_multiplier * analysis.std_spread / avg_entry_price

max_holding_period = int(pair_state.metadata.half_life_hours * config.half_life_multiplier * 3600)
```

New config fields on `PairsStrategyConfig`:

- `stop_loss_spread_multiplier: float = 3.0` — "exit if the spread moves
  roughly 3 standard deviations past entry".
- `half_life_multiplier: float = 5.0` — "exit after 5 half-lives if
  the position hasn't reverted".

The `std_spread` comes from the live `_analyze_spread` (strategy's EMA
price trackers), not from discovery (ADR-018 D6). This gives an
adaptable threshold that reflects the current market regime.

#### 13.8.3 Baskets: formula (ADR-018 D4)

```python
# open_position() in BasketStrategy
avg_basket_price = sum(price_i for price_i in current_prices) / len(current_prices)
stop_loss_pct = config.stop_loss_spread_multiplier * basket.spread_std / avg_basket_price

max_holding_period = int(basket.half_life_hours * config.half_life_multiplier * 3600)
```

The spread_std comes from the `DiscoveredBasket` discovery-time statistics
(the same distribution the z-score is computed against). The same config
fields are added to `BasketStrategyConfig`.

#### 13.8.4 No new DB columns or streams (ADR-018 D5)

All per-position thresholds travel in `Position.metadata` (already a `dict`
field that flows Signal → Position and is persisted). No migration needed.
Config changes are backward-compatible (defaults 3.0 / 5.0).

#### 13.8.5 Alternatives considered

- **Z-score stop in the risk manager itself**: Adds strategy-awareness and
  per-pair/basket spread state to the risk manager. Over-engineered for the
  benefit.
- **Persist `spread_std` on `DiscoveredPair`**: Optional follow-up
  (T-044f). The live std from the strategy is the right primary input; the
  discovery std would help zero-lookahead backtesting.
- **Spread-unit stop (not PnL%)**: Would require the risk manager to know
  the pair's hedge ratio and current spread. Breaks separation of concerns.

---

## 14. Risks & Future Work

**Current Limitations:**
- Single exchange (Binance) - multi-exchange support would require adapter pattern
- Manual position closing - automated exit logic via strategies or external signals
- ~~No advanced risk management~~ — **Addressed by ADR-018** (per-pair/basket stop-loss and max-holding-period from spread variance). Single global `stop_loss_pct` replaced with per-position thresholds from `Position.metadata`; trailing stop and take-profit remain global (scoped to a future ADR).
- Backtest only via scripts - web UI for backtesting would improve dev workflow

**Future Enhancements:**
- Advanced strategies (ML-based signals, options spreads, high-frequency strategies)
- Multi-exchange support (abstracted exchange interface)
- Performance (async WebSocket multiplexing, database indexing optimization)
- Risk (dynamic position sizing, VaR calculations, portfolio-level hedging)
- Ops (web dashboard for monitoring, Telegram/email alerts, performance analytics)

---


---

## Changelog

| Date       | Version | Changes                                                                                       | Author |
|------------|---------|-----------------------------------------------------------------------------------------------|--------|
| 2026-05-31 | 2.2     | Last refresh prior to the destructive pass                                                     | Dev    |
| 2026-06-03 | 2.3     | § 6 stream keys corrected to match `StreamKey` constants and live code; § 6 documents the `pairs:updated` parser convention (TRACKER T-012/T-013); § 11 file tree refreshed to match the live tree (added `pair_discovery/scheduler.py`, `data_operations/discovered_pairs.py`, `telegram_bot/discovery_*.py`; removed non-existent `data_operations/positions.py`-only listing and stale config files); § 12 duplicate header row fixed; § 2.5 renumbered; added Changelog | Dev |
| 2026-06-11 | 2.4     | Added § 13.5 Position Reconciler (engine / job / scheduler / config / tests) and the `position_reconciler/` package entry in § 11 for TRACKER T-018; documents the deliberate `PositionManager` (not `PortfolioManager`) read path and the detect-only policy | Dev |
| 2026-06-11 | 2.5     | Added § 0 Decision Log linking ADR-001..004; § 13.5 now points to ADR-004 for the two binding decisions (detect-only policy, `PositionManager` read path) per methodology §14; ADR-004 created at `docs/adrs/adr-004-position-reconciler-policy.md` | Dev |
| 2026-06-12 | 2.6     | Added § 0 Decision Log entries for ADR-005 (Binance config unification) and ADR-006 (two-stack testnet/live infra); § 11 (project tree) updated with per-mode infra sub-section (§ 11.1) documenting the four-service docker-compose split, the per-mode env-var pair, and the runner's host/port flip + connect-verify rollback. `infra/t-020-two-stack-testnet-live` branch (T-020a–f). | Dev |
| 2026-06-13 | 2.7     | Added § 0 Decision Log entry for ADR-008 (unified scheduler abstraction). § 11 (project tree) updated: new `src/scheduler/` package (BaseJob + Scheduler); `pair_discovery/scheduler.py` and `position_reconciler/scheduler.py` removed; `market_collector/jobs.py` added. § 13.5.3 rewritten to document the unified `BaseJob` + `Scheduler` abstraction and the deletion of the two wrapper schedulers. `refactor/t-025-unified-scheduler` branch (T-025a–e; planning slice only at this point). | Dev |
| 2026-06-13 | 2.8     | Added § 0 Decision Log entry for ADR-009 (`PairDiscoveryJob` decoupled from `PairsStrategy`). § 11 (project tree) updated: `pair_discovery/job.py` line notes "DB-gated, no strategy reference (T-026; ADR-009)". § 13.5.3 amended: `PairDiscoveryJob` is now a singleton with no strategy reference; the runner does NOT call `set_strategy` / `clear_strategy`; universe config lives on `DiscoveryConfig` (`check_interval_sec` / `universe` / `universe_top_k` / `lookback_days` / `expiry_factor`), not on `PairSourceConfig`. `refactor/t-026-decouple-pair-discovery` branch (T-026; planning slice only at this point). | Dev |
| 2026-06-22 | 2.11    | Added § 0 Decision Log entry for ADR-015 (dry-run mode). § 13.7 (new subsection) documents the `dry_run: bool` flag on `ExecutionConfig`, the execution-engine + position-manager short-circuits, the `Runner.set_dry_run` dispatcher contract, the `PositionReconcilerJob` skip-alerts-when-dry-run guard, the Telegram UI, and the test strategy. `feature/t-039-dry-run` branch (T-039; cut from `development` at `6638f92`). | Dev |
| 2026-06-22 | 2.10    | Added § 0 Decision Log entry for ADR-014 (multi-level pause). § 13.6 (new subsection) documents the `PauseLevel` enum, the gating in `process_pair`, the `Runner.set_pause_level` dispatcher contract, the risk-manager + pair-discovery invariants, the Telegram submenu + 3-way per-strategy button, and the test strategy. `feature/t-038-pause-levels` branch (T-038). |
| 2026-06-25 | 2.12    | Added § 0 Decision Log entry for ADR-017 (multi-instance basket strategy). § 6.5.1 (new subsection) documents running multiple `BasketStrategy` instances (one per basket size k = 3/5/7/10) in one process: why the pipeline's name-keyed isolation makes it cheap, the per-name `strategy_name` + per-name `BasketDiscoveryJob` (`job_id = basket_discovery:{name}`) + per-name `basket_discoveries` config, the operator-facing YAML, the combinatorial-explosion constraint that forces a per-name universe, and the prerequisite fix that wires the `BASKETS_UPDATED`/`BASKETS_INVALIDATE` listeners (a latent T-040 gap). Supersedes ADR-016 § D6's singleton statement only. `feature/multi-instance-basket-strategy` branch (T-043). | Dev |
| 2026-06-26 | 2.13    | Added § 0 Decision Log entry for ADR-018 (spread-based stop-loss). § 13.8 (new subsection) documents the per-pair/basket risk model: risk manager reads `stop_loss_pct` / `max_holding_period` from `Position.metadata` (fallback to global config); strategies stamp these values at position-open using spread variance and half-life. `docs/adrs/adr-018-spread-based-stop-loss.md` (6 binding decisions D1-D6). `TRACKER.md` T-044 filed. | Dev |

> **Known follow-up:** § 6.5 and § 6.6 still contain large blocks of multivariate / trend
> strategy pseudocode that has drifted in details from the live `multivariant_strategy.py`
> and `trend_strategy.py` implementations. The current intent is captured correctly;
> specific formulas and thresholds should be re-verified before they are treated as
> authoritative.
