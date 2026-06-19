# scope.md

**Version:** 1.2
**Last updated:** 2026-06-19
**Status:** Active — defines project boundaries and success criteria

---

## Purpose

This document defines what we're building, why we're building it, what success looks like, and what's explicitly out of scope for the Statistical Arbitrage Trading Bot extension. It serves as the reference for all scope decisions, trade-offs, and acceptance criteria during implementation.

---

## Vision

Extend the Statistical Arbitrage Trading Bot with advanced multivariate statistical strategies and trend-following capabilities while maintaining the existing pair arbitrage engine. The bot will evolve from handling bivariate relationships (two-asset pairs) to multivariate relationships (3+ correlated assets) and directional trend strategies, enabling detection and exploitation of more complex arbitrage opportunities and momentum-based trades in cryptocurrency markets. This allows traders to capture statistical mispricings across larger baskets of assets and trend-following profits, improving diversification and reducing single-strategy concentration risk.

---

## Goals (what success looks like)

- **Goal 1:** Multivariate strategy implementation complete with configurable asset baskets (3-5 assets per basket) using Principal Component Analysis (PCA) or cointegration for statistical relationships
- **Goal 2:** Trend-following strategy implementation complete with EMA crossovers, RSI, and ADX indicators for single-asset directional trading
- **Goal 3:** Existing pair strategy remains production-ready and fully backward-compatible; no breaking changes to position tracking or execution engine
- **Goal 4:** All strategies (pair, multivariate, trend) pass integration tests with live/simulated market data and produce trade signals within expected latency bounds
- **Goal 5:** Strategy configuration schema supports pair, multivariate, and trend strategies with clear, documented interface
- **Goal 6:** Position Manager correctly handles multi-leg positions (5+ legs) and single-leg trend positions with atomic execution and rollback guarantees
- **Goal 7:** Documentation updated with multivariate and trend strategy design, statistical assumptions, risk model, and operational runbook
- **Goal 8:** Pair discovery system enables dynamic pair selection via Telegram bot with statistical validation (correlation, cointegration, half-life) and automatic pair rotation

---

## Success Metrics (SLOs)

- **Strategy signal latency:** ≤ 500ms from market data arrival to signal generation (p99)
- **Position creation latency:** ≤ 1s from execution result to Position Manager persistence (p99)
- **Test coverage on new strategy code:** ≥ 85% (unit + integration)
- **Execution atomicity:** 0 partial fills without rollback; 100% multi-leg orders either fully execute or fully reverse
- **Uptime of existing pair strategy:** ≥ 99.5% during multivariate development
- **Documentation coverage:** All new modules have docstrings; design decisions documented in `design.md`
- **Pair discovery latency:** ≤ 60s for universe of 20-50 assets (REST fetching + computation)
- **Pair expiry accuracy:** No positions opened on expired pairs; existing positions continue to exit normally

---

## In Scope

**Strategy Development:**
- Multivariate statistical strategy implementation (PCA + z-score entry/exit, or cointegration-based)
- Trend-following strategy implementation (EMA crossovers, RSI, ADX indicators)
- Configurable asset basket support (3-5 assets per basket, extensible to more)
- Single-asset trend strategy with momentum indicators
- Entry/exit logic based on statistical thresholds, correlation regime, and technical indicators
- Portfolio-level P&L tracking across multi-leg and single-leg positions
- **Pair discovery system:** Statistical pair selection via correlation, ADF cointegration, and half-life analysis; manual discovery via Telegram bot; optional auto-discovery with automatic pair rotation
- **IBKR stock pair-trading:** A second independent trading process for Interactive Brokers stocks, sharing the same codebase but running as a separate bot with its own Telegram bot (see ADR-011)

**System Integration:**
- Extend existing execution engine to handle 5+ leg orders atomically
- Update Position Manager to track multi-leg positions and single-leg trend positions with proper accounting
- Add multivariate and trend strategy configuration schemas (YAML or dataclass)
- Support strategy switching (pair ↔ multivariate ↔ trend) without redeployment

**Testing & Validation:**
- Unit tests for statistical calculations (PCA, cointegration, z-scores) and technical indicators (EMA, RSI, ADX, ATR)
- Integration tests with live market collector and execution engine
- Backtesting suite to validate strategy performance on historical data
- Risk model validation (correlation breakdowns, regime changes, trend reversals)

**Documentation:**
- Update `design.md` with multivariate and trend strategy architecture
- Add strategy configuration examples (YAML templates)
- Operational runbook: monitoring, alerting, parameter tuning
- Risk disclaimers and statistical/technical assumptions

---

## Out of Scope (for now)

- **High-frequency optimization:** Sub-100ms latency targets; current 500ms+ is acceptable for statistical arbitrage
- **Machine learning enhancements:** Adaptive thresholds, ML-based regime detection (future extension)
- **Multi-venue support (other than IBKR):** Spot/options on Binance and additional exchanges beyond Binance + IBKR are deferred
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
- Statistical relationships (PCA eigenvectors, cointegration vectors) remain stable across short trading windows (minutes to hours)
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
| AI Assistant | Developer/Implementer | Design multivariate strategy, implement code, run tests, document decisions |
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
- **M2:** ✅ Core multivariate strategy implementation (PCA, z-score entry/exit) + unit tests — was 2025-12-05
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
| Existing Position Manager refactoring (multi-leg support) | In Progress | Self | High — multivariate strategy cannot launch without this |
| Execution Engine stability (pair strategy) | Stable | Existing codebase | Medium — any bugs in atomicity affect multivariate |
| Market Collector reliability | Stable | Existing codebase | Medium — data quality issues affect signal generation |
| Binance Futures API availability | Stable | Binance | High — trading cannot proceed without API access |
| PostgreSQL database schema (no breaking changes) | Agreed | Database team/self | Low — migrations backwards-compatible |

---

## Switching Modes (Testnet ↔ Live)

The trading bot runs against either Binance testnet or live. The
mode is selected by the `BINANCE_TESTNET` environment variable and
flipped at runtime via the Telegram `/mode` command (or
`Runner.switch_mode()` programmatically).

**Configuration contract** (binding — see ADR-005 § Decision 1):
- `Settings.binance` is the single source of truth. There is no
  `Settings.binance_rest`; a separate field is structurally forbidden.
- All credentials live in `Settings.binance`:
  `testnet_api_key`, `testnet_api_secret`, `live_api_key`,
  `live_api_secret`. The active key pair is selected by the `testnet`
  boolean (property `api_key` / `api_secret`).
- Env-var naming uses pydantic-settings'
  `env_prefix = "binance_"` (so top-level fields are
  `BINANCE_TESTNET_API_KEY`, `BINANCE_LIVE_API_KEY`, etc.) plus
  `env_nested_delimiter = "__"` (so sub-fields of nested configs are
  `BINANCE_RATE_LIMIT_CONFIG__LIMIT_PER_MINUTE`).
  Legacy names (`BINANCE_API_KEY`, `BINANCE_SECRET_KEY`,
  `BINANCE_API_SECRET`, `BINANCE_USE_TESTNET`) are **not**
  recognised and produce silent no-ops if set.
- The credential guard rejects empty strings and `your_*` placeholders
  at `BinanceClient.__init__` time. A bot started against a template
  `.env` file must fail fast, not silently authenticate to nothing.
- Switching modes serialises on `Runner._mode_lock`. A
  same-value call is a no-op that never takes the lock; a
  different-value call from a concurrent caller raises `RunnerBusy`
  rather than racing on shared component state.

**Per-mode infrastructure** (binding — see ADR-006):
- The local docker-compose defines four services — `timescaledb-testnet`
  (host port 5432), `timescaledb-live` (host port 5433), `redis-testnet`
  (host port 6379), `redis-live` (host port 6380) — so testnet and live
  share no PostgreSQL cluster and no `redis-server` process. A
  `FLUSHDB` typo or a misbehaving migration in one mode can no
  longer affect the other. The DB-name suffix trick
  (`trading_testnet` / `trading_live`) is **gone**; the topology is
  the identity. `POSTGRES_DB` is the same on both TimescaleDB
  containers (`trading_db`); the host port differs.
- `DatabaseConfig` and `RedisConfig` carry explicit per-mode pairs
  (`testnet_host` / `testnet_port` / `testnet_db_name` /
  `live_host` / `live_port` / `live_db_name` and
  `testnet_host` / `testnet_port` / `live_host` / `live_port`
  respectively) plus a `testnet: bool` flag the runner flips on
  `Runner.switch_mode`. The existing `host` / `port` / `name` /
  `url` attributes are derived `@property` views that read from
  the active pair. The runner is the only legitimate writer of
  the flag. Env-var binding uses the project-wide
  `env_nested_delimiter = "__"` (ADR-005 § Decision 2): the
  canonical names are `DATABASE__TESTNET_HOST`,
  `DATABASE__LIVE_HOST`, `REDIS__TESTNET_HOST`, `REDIS__LIVE_HOST`,
  etc.
- `Runner.switch_mode` flips the `testnet` flag on both configs
  (host/port follows from the derived properties), then runs a
  `SELECT 1` / `PING` round-trip against the new container
  **before** committing `self.mode = new_mode`. A connect failure
  rolls the flag back to its previous value, closes the
  half-initialised pool, and re-raises the underlying
  `asyncpg.PostgresError` / `redis.exceptions.ConnectionError` so
  the Telegram `handle_switch_mode` handler can surface a clear
  error. The runner is left on the previous mode (the old
  container's resources are still available; a follow-up
  `Runner.start()` re-opens them).
- Default mode is **testnet** when `BINANCE_TESTNET` is unset.
  `DatabaseConfig()` / `RedisConfig()` with no env vars connect to
  `localhost:5432` / `localhost:6379` (the local testnet stack).
  The operator opts into live by setting `BINANCE_TESTNET=false`
  AND ensuring the live stack is up (`make docker-up-live`). This
  was confirmed with the operator on 2026-06-12.

**Why this is in scope:** every other section of this document
assumes the bot can run in either mode without operator-side
ceremony. The current implementation has four independent defects
that block that (see TRACKER T-019a-f + ADR-005 for the full list).
The contract above is the acceptance criteria for closing the gap.

---

## Success Definition (End-of-Scope Validation)

A successful completion of this scope means:

1. ✅ Multivariate strategy successfully identifies and trades statistical arbitrage opportunities on 3-5 asset baskets
2. ✅ Trend-following strategy successfully identifies and trades momentum opportunities on single assets
3. ✅ Pair strategy continues to operate without disruption; existing positions close normally
4. ✅ All integration tests pass (collector → strategy → execution → position manager) for all three strategy types
5. ✅ No data loss or position tracking errors across strategy transitions
6. ✅ Operator can configure, launch, monitor, and stop all strategies (pair, multivariate, trend) from YAML config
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
