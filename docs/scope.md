# scope.md

**Version:** 1.4
**Last updated:** 2026-06-25
**Status:** Active — defines project boundaries and success criteria

---

## Purpose

This document defines what we're building, why we're building it, what success looks like, and what's explicitly out of scope for the Statistical Arbitrage Trading Bot extension. It serves as the reference for all scope decisions, trade-offs, and acceptance criteria during implementation.

---

## Vision

Extend the Statistical Arbitrage Trading Bot with basket cointegration strategies and trend-following capabilities while maintaining the existing pair arbitrage engine. The bot will evolve from handling bivariate relationships (two-asset pairs) to multivariate relationships (3-asset cointegrated baskets via Johansen) and directional trend strategies, enabling detection and exploitation of more complex arbitrage opportunities and momentum-based trades in cryptocurrency markets. This allows traders to capture statistical mispricings across larger baskets of assets and trend-following profits, improving diversification and reducing single-strategy concentration risk.

---

## Goals (what success looks like)

- **Goal 1:** Basket strategy implementation complete with configurable asset baskets (3-asset triples via Johansen cointegration) — the N-asset generalization of the pair strategy. (PCA-on-returns model replaced by ADR-016; see `docs/adrs/adr-016-basket-strategy-johansen.md`.)
- **Goal 2:** Trend-following strategy implementation complete with EMA crossovers, RSI, and ADX indicators for single-asset directional trading
- **Goal 3:** Existing pair strategy remains production-ready and fully backward-compatible; no breaking changes to position tracking or execution engine
- **Goal 4:** All strategies (pair, basket, trend) pass integration tests with live/simulated market data and produce trade signals within expected latency bounds
- **Goal 5:** Strategy configuration schema supports pair, basket, and trend strategies with clear, documented interface
- **Goal 6:** Position Manager correctly handles multi-leg positions (5+ legs) and single-leg trend positions with atomic execution and rollback guarantees
- **Goal 7:** Documentation updated with basket and trend strategy design, statistical assumptions, risk model, and operational runbook
- **Goal 8:** Pair discovery system enables dynamic pair selection via Telegram bot with statistical validation (correlation, cointegration, half-life) and automatic pair rotation

---

## Success Metrics (SLOs)

- **Strategy signal latency:** ≤ 500ms from market data arrival to signal generation (p99)
- **Position creation latency:** ≤ 1s from execution result to Position Manager persistence (p99)
- **Test coverage on new strategy code:** ≥ 85% (unit + integration)
- **Execution atomicity:** 0 partial fills without rollback; 100% multi-leg orders either fully execute or fully reverse
- **Uptime of existing pair strategy:** ≥ 99.5% during basket strategy development
- **Documentation coverage:** All new modules have docstrings; design decisions documented in `design.md`
- **Pair discovery latency:** ≤ 60s for universe of 20-50 assets (REST fetching + computation)
- **Pair expiry accuracy:** No positions opened on expired pairs; existing positions continue to exit normally

---

## In Scope

**Strategy Development:**
- Basket cointegration strategy implementation (Johansen cointegration on k=3 triples with correlation pre-screen; live spread = `w · log(prices)` z-scored against discovery-time mean/std — replaces the PCA-on-returns model per ADR-016; discovery mirrors the pair discovery architecture with a `BasketDiscoveryJob` + `discovered_baskets` table)
- Multi-instance basket strategies — multiple `BasketStrategy` instances in one process, one per basket size (k = 3, 5, 7, 10), each with its own discovery loop / discovered baskets / positions / Telegram controls. Isolation is name-keyed end to end (`strategy_name` per instance); per-name `basket_discoveries` config lets each size carry its own universe. No new DB migration / stream keys. See ADR-017.
- Trend-following strategy implementation (EMA crossovers, RSI, ADX indicators)
- Configurable asset basket support (3-10 assets per basket; multiple sizes run concurrently as separate `basket_strategy_<size>` instances per ADR-017)
- Single-asset trend strategy with momentum indicators
- Entry/exit logic based on statistical thresholds, correlation regime, and technical indicators
- Portfolio-level P&L tracking across multi-leg and single-leg positions
- **Pair discovery system:** Statistical pair selection via correlation, ADF cointegration, and half-life analysis; manual discovery via Telegram bot; optional auto-discovery with automatic pair rotation
- **Pair lifecycle (manual + auto):** Pairs are auto-discovered on a schedule (default 900s tick), persist with a flat 48h default expiry (`DiscoveryConfig.default_expiry_hours`; see ADR-013 D2), and become OBSOLETE in memory when `expires_at` passes. Operators can manually invalidate a pair from the Telegram bot (`📋 Pairs` submenu under `Status`; per-active-pair `🚫 Invalidate` button with two-tap confirm; see ADR-013 D1). Manual invalidation soft-deletes the row by setting `expires_at = now()` (the row falls out of `get_active_pairs` immediately; the next auto-discovery cycle wipes it) and pushes a `pairs:invalidate` event the strategy consumes to flip its in-memory state. Hard-delete happens lazily via `on_position_closed` once the last open position closes.
- **Multi-level pause for the pair strategy (T-038; see ADR-014):** `PairsStrategy` exposes a `PauseLevel` enum (`NONE` / `ENTRIES` / `ENTRIES_AND_EXITS`) orthogonal to `is_listening`. The consumer keeps running in all levels so the `PriceTracker` candle deques keep accumulating ("I won't lose the accumulated prices" — operator requirement). The risk manager stays armed in all states (SL/TP/timeout still fire); the pair-discovery job keeps running in partial-pause states. Operators choose the level from a per-strategy submenu (3 explicit pause options: `⏸️ Pause new entries` / `⏸️ Pause entries+exits` / `⏹ Shut`); the existing `Runner.pause_strategy` is the "⏹ Shut" full-stop path and is unchanged. `Runner.set_pause_level(name, level)` is the single dispatcher for the partial-pause levels + the resume-to-full transition.
- **Dry-run mode for safe live testing (T-039; see ADR-015):** A global `dry_run: bool = False` flag on `ExecutionConfig` (binds from the `EXECUTION__DRY_RUN` env var or `execution: {dry_run: true}` in the YAML; **startup-only, no runtime mutation** per ADR-015 D1 + D5) that lets the operator run the app against **Binance Live** for market data, account info, and position information, but **never places real orders, never changes leverage / margin, and never persists position state**. The operator changes the mode by editing the env file and restarting the container — same model as `MODE` (per ADR-011 / ADR-012). Composes with the existing `execution_mode` enum: `exchange + dry_run=true` is the new "live data, no orders" mode; `exchange + dry_run=false` is the current real-live default; `paper + dry_run=true` is a self-contained simulation with `[DRY-RUN]` log markers; `paper + dry_run=false` is the current `paper` default. The execution engine is the order-placement boundary (`_execute_leg` / `_rollback` short-circuit on `dry_run=true`; fabricate a `FILLED` `Order` with `order_id="DRYRUN-<uuid>"` + `avg_price` from `leg.price` or a `bookTicker` pull); the position manager is the persistence boundary (`create_position` / `close_position` / `_store_pnl_in_redis` / `_cleanup_redis_pnl` short-circuit on `dry_run=true`; build the `Position` in memory; publish `positions:opened` / `positions:closed` events normally). The risk manager stays armed in all states (SL/TP/timeout logs still fire — the operator sees the "would-have-fired" log lines). `PositionReconcilerJob` skips alert publishing on `dry_run=true`. A loud startup banner is logged once at engine `__init__` so the operator sees the dry-run state immediately in the container logs. New `dry_run_simulated_orders{side,symbol}` Prometheus counter (exposed via `/metrics`; non-zero only in dry-run). No Telegram UI, no `Runner.set_dry_run` dispatcher, no `set_dry_run` setter on any component, no flip-ON guard — the no-runtime-mutation invariant is structural and is pinned by `tests/unit/test_runner_no_runtime_dry_run.py`. No DB migration; no new column; no new Redis stream; no new module under `src/`; no per-strategy dry-run (a global flag, matches the `MODE` env-var pattern; per-strategy would need a new ADR).
- **Per-pair/basket risk from spread variance (T-044; see ADR-018):** Replace the risk manager's single global `stop_loss_pct` and `max_holding_period` with per-position thresholds derived from pair/basket discovery statistics. Risk manager reads `stop_loss_pct` and `max_holding_period` from `Position.metadata` (fallback to global config). Strategies stamp these values at position-open: pairs use `stop_loss_spread_multiplier × live_std_spread / avg_entry_price` and `half_life_multiplier × half_life_hours`; baskets use discovery `spread_std` and half-life. No DB migration, no new streams — metadata-only. New config fields: `stop_loss_spread_multiplier: float = 3.0`, `half_life_multiplier: float = 5.0` on strategy configs. See ADR-018.

**System Integration:**
- Extend existing execution engine to handle 5+ leg orders atomically
- Update Position Manager to track multi-leg positions and single-leg trend positions with proper accounting
- Add basket and trend strategy configuration schemas (YAML or dataclass)
- Support strategy switching (pair ↔ basket ↔ trend) without redeployment

**Testing & Validation:**
- Unit tests for statistical calculations (Johansen cointegration, z-scores, hedge-ratio sizing) and technical indicators (EMA, RSI, ADX, ATR)
- Integration tests with live market collector and execution engine
- Backtesting suite to validate strategy performance on historical data
- Risk model validation (correlation breakdowns, regime changes, trend reversals)

**Documentation:**
- Update `design.md` with basket and trend strategy architecture
- Add strategy configuration examples (YAML templates)
- Operational runbook: monitoring, alerting, parameter tuning
- Risk disclaimers and statistical/technical assumptions

---

## Out of Scope (for now)

- **High-frequency optimization:** Sub-100ms latency targets; current 500ms+ is acceptable for statistical arbitrage
- **Machine learning enhancements:** Adaptive thresholds, ML-based regime detection (future extension)
- **Multi-venue support:** Focusing on Binance Futures only; Spot, options, other exchanges deferred
- **Portfolio optimization:** Cross-strategy position sizing or correlation hedging across strategies
- **Real-time parameter tuning:** Strategy thresholds are configured at startup; live tuning deferred
- **Regulatory compliance:** Tax accounting, audit trails, MiFID II features (team/business responsibility)
- **UI/dashboard enhancements:** Monitoring remains via existing Prometheus/Grafana setup

---

## Constraints & Assumptions

**Constraints:**
- Must maintain backward compatibility with existing pair strategy; no breaking changes to core interfaces
- Binance Futures API rate limits: ≤ 1200 requests/minute; strategy logic cannot exceed this
- PostgreSQL as source of truth; Redis for event streaming (no database changes)
- Maximum position legs: 5 per position (technical limit in execution engine)
- Deployment runs in single Docker container (no orchestration changes)

**Assumptions:**
- Statistical relationships (cointegration vectors) remain stable across short trading windows (minutes to hours)
- Correlation structures are observable from 1-min or 5-min candle data (e.g., 100-period lookback)
- Market microstructure (spreads, slippage) remains consistent with pair strategy model
- No flash crashes or extreme volatility regimes exceed position manager's risk limits
- Human operator monitors strategy performance and can manually stop trading if needed
- Python async ecosystem (asyncio) remains primary concurrency model

---

## Stakeholders

| Stakeholder | Role | Responsibility |
|-------------|------|----------------|
| You (Trader/Operator) | Owner | Define trading objectives, approve strategy configs, monitor live performance, manually intervene if needed |
| AI Assistant | Developer/Implementer | Design basket strategy, implement code, run tests, document decisions |
| Existing Position Manager | Actor (dependency) | Persist multi-leg positions, track P&L, provide state queries |
| Execution Engine | Actor (dependency) | Execute atomic multi-leg orders, handle rollback on failures |

---

## Risks (initial)

- **Statistical regime breakdown** → Mitigation: Monitor z-score distributions, alert if mean/std deviate significantly; add circuit breaker to pause trading if correlation drops below threshold
- **Execution complexity (5+ legs)** → Mitigation: Extensive integration tests; staged rollout with paper trading first; operator can manually cancel in-flight orders
- **Position Manager scalability with multi-leg positions** → Mitigation: Profile DB queries; add indices on position_id, status; benchmark 100+ active positions
- **Data quality/missing candles** → Mitigation: Validate data before feeding to strategy; skip signals if data freshness < 5s
- **Backward compatibility break** → Mitigation: Feature flag existing pair strategy; run both strategies in parallel during transition; canary deployment

---

## Milestones

> All milestones below were completed by 2026-05-30 (see TRACKER.md T-001 … T-011).
> They are kept here as a record of the original delivery plan and to anchor future
> scope expansions. Live capital deployment (M7) is still gated on operator go-live,
> not on engineering work.

- **M1:** ✅ Multivariate strategy design finalized and documented in `design.md` — was 2025-11-28
- **M2:** ✅ Core multivariate strategy implementation (PCA, z-score entry/exit) + unit tests — was 2025-12-05. **Superseded by ADR-016 (2026-06-25):** the PCA-on-returns model is replaced by Johansen cointegration baskets (`BasketStrategy`); see T-040.
- **M3:** ✅ Integration with execution engine (5-leg orders) + integration tests passing — was 2025-12-12
- **M4:** ✅ Position Manager handles multi-leg positions correctly; backtest validation — was 2025-12-19
- **M5:** ✅ Paper trading validation (live market data, no real positions) — was 2025-12-26
- **M6:** ✅ Documentation complete and operator runbook tested — was 2026-01-02
- **M7:** 🟡 Live trading with real capital (staged rollout, small position sizes) — was 2026-01-09; engineering complete, gated on operator go-live
- **M8:** ✅ Pair discovery system (manual + auto modes) with Telegram bot integration — was 2026-05-26
- **M9:** ✅ Auto-discovery scheduler with expiry-based pair rotation — was 2026-05-30

---

## Dependencies

| Dependency | Status | Owner/Note | Risk if Blocked |
|------------|--------|-----------|-----------------|
| Existing Position Manager refactoring (multi-leg support) | In Progress | Self | High — basket strategy cannot launch without this |
| Execution Engine stability (pair strategy) | Stable | Existing codebase | Medium — any bugs in atomicity affect basket |
| Market Collector reliability | Stable | Existing codebase | Medium — data quality issues affect signal generation |
| Binance Futures API availability | Stable | Binance | High — trading cannot proceed without API access |
| PostgreSQL database schema (no breaking changes) | Agreed | Database team/self | Low — migrations backwards-compatible |

---

## Per-mode deployment (Testnet + Live; binding — see ADR-012)

The trading bot is deployed as **one image, two services** in
`docker-compose.yml`, each pointing at a different env file. The
single-image architecture with the runtime `Runner.switch_mode`
flip is gone; the `MODE=testnet|live` env var lives in the env
file (not the image), and each service selects its env file at
compose time.

**Per-service contract** (binding — see ADR-012 § D1, D4; ADR-011 §
D3, D4, D5):
- `app-testnet` (port 8000, container `trading_app_testnet`) uses
  the single `trading-engine:<sha>` image with
  `env_file: - .env.testnet`; it connects to `timescaledb-testnet`
  (host port 5432) and `redis-testnet` (host port 6379) and uses
  the testnet Binance endpoint + testnet Telegram bot.
- `app-live` (port 8001, container `trading_app_live`) uses the
  same `trading-engine:<sha>` image with
  `env_file: - .env.live`; it connects to `timescaledb-live`
  (host port 5433) and `redis-live` (host port 6380) and uses
  the live Binance endpoint + live Telegram bot.
- The two services share no containers, no volumes (except a
  shared `trading_logs` volume for log persistence), no
  credentials, no Telegram bot, and no chat. Testnet alerts and
  live alerts never interleave in the same conversation. Each
  service's env file carries only its own creds — the testnet env
  file never has live creds and vice versa.

**Configuration contract** (binding — see ADR-011 § D3, D4, D5;
ADR-012 § D1):
- `Settings.binance` carries a single set of credential fields
  (`api_key` / `api_secret`) bound from `BINANCE_API_KEY` /
  `BINANCE_API_SECRET`. The prior T-019e `BINANCE_TESTNET_API_KEY`
  / `BINANCE_LIVE_API_KEY` env-var names are no longer recognised
  (clean break).
- `DatabaseConfig` has direct `host` / `port` fields bound from
  `DATABASE_HOST` / `DATABASE_PORT`. The per-mode pair
  (`testnet_host` / `testnet_port` / `testnet_db_name` /
  `live_host` / `live_port` / `live_db_name`) and the `testnet:
  bool` flag are gone. The `name` / `url` `@property` views stay
  (cheap and used by tests).
- `RedisConfig` has direct `host` / `port` fields bound from
  `REDIS_HOST` / `REDIS_PORT`. The per-mode pair and the
  `testnet: bool` flag are gone. The `url` `@property` view stays.
- `TelegramConfig` carries a single set of fields (`bot_token` /
  `api_id` / `api_hash` / `chat_id`) bound from
  `TELEGRAM_BOT_TOKEN` / `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` /
  `TELEGRAM_CHAT_ID`. There is no per-mode pair on the config
  (the original ADR-011 D5 8 per-mode + `active()` design was
  reverted in `c6549e5` to a 4 single-set design matching the
  Binance / DB / Redis collapse). Each env file carries its own
  bot's creds: `.env.testnet` has the testnet bot token + chat
  ID; `.env.live` has the live bot token + chat ID. Each image
  registers its own bot with BotFather.
- The credential guard (ADR-005 § D3) rejects empty strings and
  `your_*` placeholders at `BinanceClient.__init__` time. A bot
  started against a template `.env` file must fail fast, not
  silently authenticate to nothing.

**Per-mode infrastructure** (binding — see ADR-006 § D1, preserved
unchanged by ADR-011 + ADR-012):
- The local docker-compose defines four infrastructure services —
  `timescaledb-testnet` (port 5432), `timescaledb-live` (port
  5433), `redis-testnet` (port 6379), `redis-live` (port 6380) —
  so testnet and live share no PostgreSQL cluster and no
  `redis-server` process. A `FLUSHDB` typo or a misbehaving
  migration in one mode can no longer affect the other. The
  DB-name suffix trick (`trading_testnet` / `trading_live`) is
  **gone**; the topology is the identity. `POSTGRES_DB` is the
  same on both TimescaleDB containers (`trading_db`); the host
  port differs.
- The four infrastructure services are unchanged from T-020; only
  the per-service *binding* to one of the two stacks changes.
  The `app-testnet` service's `.env.testnet` sets
  `DATABASE_HOST=timescaledb-testnet` and `REDIS_HOST=redis-testnet`;
  the `app-live` service's `.env.live` sets
  `DATABASE_HOST=timescaledb-live` and `REDIS_HOST=redis-live`.

**No runtime mode switch** (binding — see ADR-011 § D2):
- `src/runner.py` no longer carries a `Mode` enum, a
  `Runner._mode_lock`, a `RunnerBusy` exception, or a
  `Runner.switch_mode` method. The Telegram UI no longer carries
  a `/mode` command, a `handle_switch_mode` handler, a
  `handle_mode_status` handler, a `_get_mode_label` keyboard
  helper, or the `[🧪 Testnet | 🔄 Switch to …]` row in the
  persistent reply keyboard.
- The "switch" workflow becomes: stop the old container, restart
  the new compose service with the right env file. The operator
  may have both running simultaneously for cross-validation; the
  cross-mode flip is a `docker compose restart app-testnet` (or
  `app-live`), not an in-process state mutation.
- A static-guard test
  (`tests/unit/test_runner_no_switch_mode.py`) asserts that
  `src/runner.py` does not contain the strings `"switch_mode"`,
  `"Mode.TESTNET"`, `"Mode.LIVE"`, or `"RunnerBusy"`.
  Re-introducing them requires either deleting the test (caught
  by code review) or superseding ADR-011 + ADR-012 with a new
  ADR (per methodology §14).

**Default mode is testnet when `MODE` is unset.** `Settings()`
with no `MODE` env var binds to `"testnet"`; an operator who
wants to start a live service must set `MODE=live` in
`.env.live` (the env file used by `app-live`).

**Why this is in scope:** every other section of this document
assumes the bot can run in either mode without operator-side
ceremony. The pre-ADR-011 single-image + runtime-flip
implementation had three operator-visible problems (accidental
mode flips in production; two Telegram bots forced into one
chat; the runtime switch was a workaround for single-image
limits). The two-image model with no runtime switch addresses
all three; the per-image contract above is the acceptance
criteria for the new model.

---

## Success Definition (End-of-Scope Validation)

A successful completion of this scope means:

1. ✅ Basket strategy successfully identifies and trades cointegration arbitrage opportunities on 3-asset baskets (Johansen; replaces PCA-on-returns per ADR-016)
2. ✅ Trend-following strategy successfully identifies and trades momentum opportunities on single assets
3. ✅ Pair strategy continues to operate without disruption; existing positions close normally
4. ✅ All integration tests pass (collector → strategy → execution → position manager) for all three strategy types
5. ✅ No data loss or position tracking errors across strategy transitions
6. ✅ Operator can configure, launch, monitor, and stop all strategies (pair, basket, trend) from YAML config
7. ✅ Documentation is clear enough for a future operator to understand strategy logic and troubleshoot issues
8. ✅ Live paper trading for ≥ 1 week shows reasonable trade signals with no crashes

---

## Status snapshot (2026-06-03)

- M1–M6, M8, M9: complete and verified by the test suite. M7 remains operator-gated.
- The original 8-goal list and the SLO block remain the **delivery contract** for any future
  regression: new work must not lower coverage below 85 % on strategy code, must not break the
  atomic-execution guarantee (100 % multi-leg roll-back), and must keep pair-expiry semantics
  (no entries on expired pairs, exits continue normally).
- T-010 (Metrics and Observability for Discovery) is the next backlog item.
