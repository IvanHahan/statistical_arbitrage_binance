# tracker.md

**Version:** 1.0  
**Last updated:** 2025-11-09  
**Status:** Active — single source of truth for work items; baseline established with T-015+ roadmap for futures migration

---

## Purpose

This document tracks all active tasks for the **Statistical Arbitrage Binance Futures** trading system, their acceptance criteria, status, owners, and evidence of completion. It is the primary reference for "what needs to be done" and is updated continuously throughout the project lifecycle. Tasks align with goals in `scope.md` (v2.0, futures trading focus) and implementation patterns in `design.md` (v1.3, T-014 complete).

---

## Status Glyphs

⚪ **Not started** — Task defined but not yet begun  
🔵 **In progress** — Actively being worked on  
✅ **Done** — Completed and meets acceptance criteria  
⚠️ **Blocked** — Cannot proceed, needs intervention

---

## Active Tasks

### T-015 — Futures API Integration (Spot → Perpetual Futures)

- Owner: Ivan Hahanov / AI Assistant
- Status: 🔵 5% | Dates: started 2025-11-09, expected by 2025-11-20, last touched 2025-11-09
- Scope: scope.md § In Scope (Execution: Atomic pairs trading on perpetual contracts)
- Design: design.md §3.2 (Execution Layer), §3.3 (Testing Strategy)
- Acceptance criteria:
  - Create new `binance_future_client.py` and replace current spot trading api to perpetual futures API (`binance-sdk-derivatives-trading-usds-futures`)
  - Implement `FuturesExecutionEngine` subclass supporting: order placement on perpetuals, leverage configuration (2-5x), isolated/cross margin modes
  - Replicate all pair entry/exit logic from `ExecutionEngine` into futures context (both legs atomic, reversal logic preserved)
  - All 34 existing tests pass unchanged (test suite agnostic to execution backend)
  - Integration tests for futures-specific scenarios: entry with 3x leverage, partial fill handling, liquidation price calculation
  - Futures slippage modeling in backtest (<1ms slippage vs spot ~10ms assumption)
  - No breaking changes to `PairsStrategy`, `RiskManager`, or `PortfolioManager` APIs
- Evidence: [Will be updated as PR is created]
- Dependencies: T-014 must complete (✅ complete), Binance futures API account setup
- Notes: Critical path milestone (M1). This is the foundational work for all subsequent futures enhancements. Conservative leverage (2-5x) rationale in scope.md § Key Strategic Changes. Binance SDK installed per terminal log.

---

### T-016 — Leverage Management Framework

- Owner: Ivan Hahanov / AI Assistant
- Status: ⚪ 0% | Dates: planned start 2025-11-20, expected by 2025-12-10, last touched N/A
- Scope: scope.md § In Scope (Risk Management: Position sizing with leverage constraints)
- Design: design.md §3.2 (Execution Layer, Atomic pairs execution subsection to be extended)
- Acceptance criteria:
  - Extend `ExecutionEngine._calculate_quantity()` to accept leverage parameter (default 2.0, max 5.0 per strategy)
  - Implement `LeverageConfig` dataclass: `pair_id`, `leverage_ratio`, `max_margin_ratio`, `liquidation_buffer`
  - Database schema: Add columns to `active_pairs` table: `leverage_ratio`, `collateral_allocated`, `liquidation_price`
  - RiskManager enforcement: Reject entries if leverage would exceed position limits (20x hard limit, 5x conservative limit)
  - PortfolioManager tracking: Calculate exposure = notional * leverage, enforce daily loss limits with leverage multiplier (1% collateral loss limit)
  - Unit tests: 12 tests covering leverage validation, position sizing, edge cases (leverage=1.0, leverage=5.0, exceeding limits)
  - Integration tests: 3 tests demonstrating full lifecycle (entry with 3x → exit with leverage-adjusted P&L → reversal recovery)
  - No regression in existing 34 tests
- Evidence: [Will be updated]
- Dependencies: T-015 (Futures API integration), design.md enhancement for Leverage Configuration section
- Notes: M3 milestone. Strict leverage caps prevent liquidation risk. Leverage 2-5x per strategy; leverage 1.0 (no leverage) option for conservative pairs. Daily loss limit enforced at portfolio level: if leverage=3x and daily loss=1%, max absolute loss = 3% notional on that trade (acceptable given portfolio hedging).

---

## Backlog (Not Started)

### T-017 — Funding Rate Management & Optimization

- Owner: Ivan Hahanov / AI Assistant
- Status: ⚪ 0% | Dates: planned start 2025-12-01, expected by 2025-12-15, last touched N/A
- Scope: scope.md § In Scope (Portfolio Management: funding rate accounting)
- Design: design.md §3.2 (PortfolioManager, new subsection: Funding Rate Integration)
- Acceptance criteria:
  - Fetch funding rates from Binance API (8-hourly typical): `/fapi/v1/fundingRate`
  - Database: Add `funding_rates` table (symbol, funding_rate, timestamp, next_funding_time)
  - PortfolioManager enhancement: Add `calculate_funding_pnl(pair_id, hours_held)` method returning 3-tuple: (leg1_funding, leg2_funding, net_funding)
  - Strategy: Integrate funding rate P&L into unrealized P&L calculations
  - Configuration: Funding rate threshold (`max_negative_funding_rate` default -0.001) — exit pairs if funding turns too negative
  - Unit tests: 8 tests for funding calculation, negative funding exit logic, edge cases
  - Integration tests: 2 tests showing full pair lifecycle with funding rate accounting
  - Monitoring: Prometheus metrics `trading_funding_rate_earned`, `trading_funding_rate_paid`, `trading_funding_rate_net`
- Evidence: [Will be updated]
- Dependencies: T-015 (Futures API), T-016 (Leverage framework), design.md funding rate section
- Notes: M4 milestone. Funding rates are ~0.01% per 8 hours on quiet days; pairs arb must be profitable after funding. Net funding expected positive on average (pairs have inverse positioning: if BTCUSDT funding +0.01%, ETHUSDT funding +0.008%, the long/short split means we earn on one and pay less on other).

---

### T-018 — Live Futures Trading Deployment

- Owner: Ivan Hahanov / AI Assistant
- Status: ⚪ 0% | Dates: planned start 2025-12-15, expected by 2026-01-01, last touched N/A
- Scope: scope.md § Success Metrics (Live trading system on Binance Perpetual Futures)
- Design: design.md §5 (Deployment) and §6 (Observability, live monitoring)
- Acceptance criteria:
  - API keys provisioned for Binance Perpetual Futures account (testnet first, then mainnet with minimal capital)
  - Docker deployment configuration updated for futures environment (no spot margin references)
  - Risk limits enforced: Daily loss limit 1%, max leverage 5x, position limits per pair
  - Live trading operational on testnet for ≥7 days with zero liquidations and consistent Sharpe > 1.0
  - Graceful shutdown: Position liquidation on emergency stop (10s timeout, then market liquidation)
  - Monitoring dashboard: Real-time P&L, leverage exposure, funding rates, liquidation distance
  - On-call alerting: Liquidation risk (margin ratio < 5%), funding rate anomaly, order failures
  - Evidence: Testnet trading logs, Grafana dashboard screenshots, Prometheus metrics 100% coverage
- Evidence: [Will be updated]
- Dependencies: T-015 (Futures API), T-016 (Leverage), T-017 (Funding rates), design.md §6 Observability complete
- Notes: M5 milestone. Testnet capital minimum $100 USDT; mainnet will use conservative $5-10k collateral for 2-5x leverage ($10-50k notional). Critical: Verify liquidation distance > 50% at all times during live trading.

---

### T-019 — Futures Backtesting with Slippage & Funding Rates

- Owner: Ivan Hahanov / AI Assistant
- Status: ⚪ 0% | Dates: planned start 2025-11-20, expected by 2025-12-10, last touched N/A
- Scope: scope.md § Goals (Backtesting framework validating strategies on historical futures data)
- Design: design.md §3.4 (Backtest Engine, new subsection: Futures-Specific Modeling)
- Acceptance criteria:
  - Extend `BacktestEngine` to support perpetual contracts mode (market_type='perpetual')
  - Implement futures slippage model: 0.5-2ms average (vs spot 10ms baseline) based on order size (small orders = 0.5ms, large = 2ms)
  - Implement funding rate simulation: Historical 8-hour funding rates applied at actual times during backtest
  - Enhanced entry/exit P&L: Include funding costs in realized P&L calculations
  - Backtest output enhancement: CSV report includes `funding_pnl_total`, `leverage_avg`, `max_leverage_peak`
  - Historical data: Fetch 1-year perpetual BTCUSDT/ETHUSDT historical closes + funding rates
  - Validation: Backtest Sharpe ratio > 1.0 on historical (2024-11-09 to 2025-11-09, 1 year)
  - Unit tests: 6 tests for slippage, funding rate application, P&L calculation
  - Integration tests: 2 tests (full backtest run, output validation)
- Evidence: [Will be updated]
- Dependencies: T-015 (Futures API structure), historical data availability
- Notes: M6 milestone. Slippage justification: Perpetual futures have better depth/spread than spot; use conservative 0.5-2ms estimate. Funding rates available from Binance (free API). Backtest runs offline; comparison with live performance (T-018 evidence) target correlation ≥ 0.8 (design.md § Success Metrics).

---

### T-020 — [tech-debt] Database Schema Migration for Futures

- Owner: Ivan Hahanov / AI Assistant
- Status: ⚪ 0% | Dates: planned start 2025-11-15, expected by 2025-11-25, last touched N/A
- Scope: scope.md § Constraints (daily loss limits, funding rate tracking)
- Design: design.md (data layer to be reviewed)
- Acceptance criteria:
  - Create Alembic migration: Add columns to `active_pairs` table
    - `leverage_ratio` (numeric, default 1.0)
    - `collateral_allocated` (numeric)
    - `liquidation_price` (numeric)
    - `margin_ratio_current` (numeric, calculated on entry)
  - Create new `funding_rates` table schema:
    - `symbol` (varchar), `funding_rate` (numeric), `timestamp` (datetime), `next_funding_time` (datetime)
    - Index on (symbol, timestamp) for fast lookups
  - Create new `trading_configs` table for leverage and leverage_config settings:
    - `pair_id`, `strategy_name`, `leverage_ratio`, `max_margin_ratio`, `liquidation_buffer`, `created_at`
  - Alembic migration scripts: Forward + downgrade functionality
  - Existing migrations remain unchanged (no breaking changes)
  - Test: Apply migration to fresh database, verify schema, rollback + reapply successful
- Evidence: [Will be updated]
- Dependencies: None (can start immediately after T-015 design review)
- Notes: Should start in parallel with T-015 so schema is ready. Alembic migration 0004_add_futures_support.py expected location. No data loss risk (new columns, new tables).

---

### T-021 — [feature] Mean Reversion Exit Signal Enhancement (Dynamic Thresholds)

- Owner: Ivan Hahanov / AI Assistant
- Status: ⚪ 0% | Dates: planned start 2025-12-01, expected by 2025-12-15, last touched N/A
- Scope: scope.md § Goals (exploit mean reversion)
- Design: design.md §3.2 (Strategy Layer, Mean reversion exit subsection)
- Acceptance criteria:
  - Implement dynamic z-score exit threshold: `exit_threshold = entry_threshold / 2` (if entered at z=-2.5, exit at z=-1.25)
  - Adaptive thresholds based on correlation: High correlation (>0.9) → tighter exit (threshold / 3), Low correlation (0.7-0.8) → looser exit
  - Track historical reversion speeds: Calculate average time to z-score 0.5 from entry
  - Unit tests: 6 tests covering threshold calculation, correlation logic, edge cases
  - Integration tests: 2 tests (full entry→exit lifecycle with dynamic thresholds)
  - Performance comparison: Backtest results with fixed vs dynamic thresholds (expect +5-15% Sharpe improvement)
- Evidence: [Will be updated]
- Dependencies: T-015 (Futures API), T-019 (Backtesting with futures), existing beta-reversion logic in design.md
- Notes: Optimization feature, not blocking. Expected to improve Sharpe by capturing earlier exits on high-correlation pairs while protecting low-correlation pairs from noise.

---

### T-022 — [feature] Liquidation Price Monitoring & Dynamic Stop-Loss

- Owner: Ivan Hahanov / AI Assistant
- Status: ⚪ 0% | Dates: planned start 2025-12-10, expected by 2026-01-01, last touched N/A
- Scope: scope.md § Constraints & Assumptions (System must handle margin calls and liquidation risks gracefully)
- Design: design.md §3.2 (Risk Management, new subsection: Liquidation Price Monitoring)
- Acceptance criteria:
  - On pair entry: Calculate `liquidation_price = entry_price * (1 - 1/leverage)` for long, `entry_price * (1 + 1/leverage)` for short
  - Store liquidation prices in `active_pairs` table (T-020 schema)
  - Monitor: If `current_price` approaches liquidation (within 10% buffer), execute stop-loss exit
  - Dynamic stop-loss: Exit if `distance_to_liquidation < liquidation_buffer` (buffer stored per strategy config)
  - Alerts: Prometheus metric `trading_liquidation_distance_pct` with alerting threshold 15%
  - Unit tests: 6 tests for liquidation price calculation, distance monitoring, exit triggering
  - Integration tests: 2 tests (pair with liquidation buffer breach → automatic exit)
  - No false liquidation exits (validation: 100 randomized price paths → confirm stop-loss only triggers when buffer breached)
- Evidence: [Will be updated]
- Dependencies: T-015 (Futures API), T-016 (Leverage framework), T-020 (schema with liquidation_price)
- Notes: Critical safety feature. Liquidation buffer default 10% (conservative); can be tuned per pair strategy. Example: 3x leverage, entry $100 → liquidation at $66.67, buffer breach at $73.33 (distance = 10/73.33 = 13.6%, triggers alert).

---

### T-023 — [tech-debt] Code Cleanup: Spot References Removal

- Owner: Ivan Hahanov / AI Assistant
- Status: ⚪ 0% | Dates: planned start 2025-12-01, expected by 2025-12-15, last touched N/A
- Scope: scope.md § Out of Scope (removed spot trading references)
- Design: design.md (codebase cleanup to align with futures-only direction)
- Acceptance criteria:
  - Remove or deprecate spot-margin-specific code: CCXT references, spot margin mode detection, borrow/repay logic
  - Update all docstrings: Replace "spot market" with "perpetual futures" or "futures"
  - Update config files: Remove spot-specific settings, add futures defaults (leverage=2, margin_mode='isolated')
  - Verify: No spot-related imports in execution paths (grep for 'spot', 'margin_trading', 'borrow')
  - Unit tests: No tests reference spot trading; all tests use futures mock data
  - Code review: Ensure 100% spot references cleaned (spot trading commented, deprecated, or removed)
- Evidence: [Will be updated]
- Dependencies: T-015 (Futures API migration complete), all active T-015 code merged
- Notes: Cleanup task post-MVP. Improves codebase clarity. Does not affect functionality; purely code health.

---

### T-024 — [tech-debt] Documentation Update: API Reference for Futures

- Owner: Ivan Hahanov / AI Assistant
- Status: ⚪ 0% | Dates: planned start 2025-12-15, expected by 2026-01-01, last touched N/A
- Scope: scope.md (not in scope section, but part of documentation quality)
- Design: design.md §3 (modules), new subsection: Futures API Integration Reference
- Acceptance criteria:
  - Create `docs/FUTURES_API_REFERENCE.md` documenting:
    - Order types (LIMIT, MARKET) specific to futures (time_in_force=IOC/GTC, post_only, reduce_only)
    - Position modes (One-way, Hedge mode) and when to use each
    - Leverage configuration API calls and responses
    - Margin modes (Isolated vs Cross) and implications
    - Liquidation price calculation formulas
    - Funding rate API endpoints and update frequency
  - Add examples: Code snippets for common operations (place limit order, set leverage, get liquidation price)
  - Add troubleshooting: Common errors (insufficient balance, liquidation, rate limit) and resolutions
  - Link from design.md §3 Execution Layer
- Evidence: [Will be updated]
- Dependencies: T-015 (Futures API integration complete)
- Notes: Documentation-only task. Supports onboarding and troubleshooting. Can be started after T-015 API calls are finalized.

---

## Blocked Tasks

*None currently blocked as of 2025-11-09. T-015 (Futures API Integration) is critical path; if Binance API changes or account access issues arise, this may become blocked.*

---

## Completed Tasks

### T-014 — Atomic Pairs Trading with Beta Integration & Time-Based Exit

- Owner: Ivan Hahanov / AI Assistant
- Status: ✅ 100% | Dates: started 2025-10-XX, completed 2025-11-08
- Scope: scope.md § In Scope (Strategy: atomic pairs with beta-adjusted hedging)
- Design: design.md §3.2 (Strategy Layer, Execution Layer, Portfolio Manager Layer)
- Acceptance criteria:
  - ✅ Atomic pairs entry: Both legs execute immediately (leg1 success + leg2 success or full reversal)
  - ✅ Beta-adjusted hedging: Leg2 quantity = leg1_quantity * abs(beta) where beta = covariance(symbol1, symbol2) / variance(symbol2)
  - ✅ Time-based exit: Configurable `max_holding_period` (default 24h); exit after time expiry
  - ✅ Mean reversion exit: |z-score| < threshold (0.5 default) exits pair
  - ✅ Beta reuse optimization: Entry z-score calculation reused for exit (polyfit once, store in database)
  - ✅ Reversal logic: If leg2 entry fails, immediately reverse leg1 to prevent orphaned position
  - ✅ PortfolioManager pair tracking: PairPosition dataclass with dual-leg P&L, unrealized P&L methods
  - ✅ All 34 tests passing: 8 time-exit + 11 integration + 15 portfolio tests
  - ✅ 100% coverage on modified code paths
- Evidence: PR #XX merged (pending; test results available), 34/34 tests passing, design.md §3.2 documenting complete architecture
- Dependencies: None (foundational for futures migration)
- Notes: Spot margin trading version complete; futures migration (T-015) will reuse 95% of this logic on perpetual contracts backend. Handoff: T-014 ready for T-015 dependency.

---

### T-013 — [tech-debt] Code Cleanup & Test Suite Expansion

- Owner: Ivan Hahanov / AI Assistant
- Status: ✅ 100% | Dates: completed before 2025-11-09
- Scope: support for T-014
- Design: design.md §3.3 (Testing Strategy)
- Acceptance criteria:
  - ✅ Test suite: 34 tests, >80% coverage
  - ✅ Integration tests: Entry/exit/reversal scenarios
  - ✅ Portfolio tests: PairPosition tracking
- Evidence: design.md documents 34/34 passing tests
- Dependencies: None
- Notes: Complete

---

### T-012 — Production Deployment Framework (Security & Secrets Management)

- Owner: Ivan Hahanov / AI Assistant
- Status: ✅ 100% | Dates: completed before 2025-11-09
- Scope: scope.md § Constraints (all secrets remain in local environment or AWS)
- Design: design.md §4.3 (Data Protection)
- Acceptance criteria:
  - ✅ MVP: GitHub Secrets for CI/CD
  - ✅ Production path: AWS Secrets Manager migration
  - ✅ Rotation: Monthly API keys, quarterly passwords
  - ✅ Masking: Logs + GitHub Actions output
- Evidence: T-012-COMPLETION-SUMMARY.md, design.md §4.3 updated with full details
- Dependencies: None
- Notes: Security framework in place; futures API keys follow same pattern.

---

### T-011 — Parameter Optimization for Pairs Strategy

- Owner: Ivan Hahanov / AI Assistant
- Status: ✅ 100% | Dates: completed before 2025-11-09
- Scope: scope.md § Goals (Backtesting framework validating strategies)
- Design: design.md §3.4 (Backtest Engine)
- Acceptance criteria:
  - ✅ Backtesting engine: Replay historical data, execute strategies
  - ✅ Parameter sweep: z-score thresholds, correlation minimums, exit thresholds
  - ✅ Output: Backtest reports (Sharpe, drawdown, win rate)
  - ✅ Performance: Sharpe > 1.0 on historical data
- Evidence: design_t011_parameter_optimization.md, reports in optimization_reports/
- Dependencies: None
- Notes: Spot trading version complete; T-019 will extend this for futures-specific slippage/funding.

---

## Task Numbering & Priority

**Current highest number:** T-024  
**Next task:** T-025  

**Priority Queue (as of 2025-11-09):**
1. **T-015** — Critical path (Futures API) — Target 2025-11-20
2. **T-020** — Parallel with T-015 (Schema migration) — Target 2025-11-25
3. **T-016** — Dependent on T-015 (Leverage framework) — Target 2025-12-10
4. **T-019** — Parallel with T-016 (Backtesting) — Target 2025-12-10
5. **T-017** — Dependent on T-016 (Funding rates) — Target 2025-12-15
6. **T-018** — Dependent on T-017 (Live trading) — Target 2026-01-01

---

## Task Types (Tags)

Used to categorize tasks:
- `[feature]` — New functionality
- `[bug]` — Fix for defect
- `[tech-debt]` — Refactoring, cleanup, improvement
- `[docs]` — Documentation-only changes
- `[infra]` — CI/CD, deployment, infrastructure
- `[research]` — Spike, investigation, proof-of-concept

---

## Acceptance Criteria Quality Guidelines

**Good acceptance criteria are:**
- ✅ **Specific** — Clear what "done" looks like
- ✅ **Measurable** — Can be objectively verified
- ✅ **Testable** — Can write a test to prove it
- ✅ **Aligned with DoD** — Meets methodology.md §6 requirements

**Examples from this tracker:**
- ✅ "All 34 existing tests pass unchanged" (T-015)
- ✅ "Daily loss limit 1% enforced; if limit breached, all pairs liquidated" (T-016)
- ✅ "Backtesting Sharpe > 1.0 on 1-year historical data" (T-019)

---

## Dependencies & Critical Path

**Dependency Graph:**
```
T-014 ✅ (Complete)
    ↓
T-015 (Futures API) [CRITICAL PATH] ← 2025-11-20
    ├─→ T-020 (Schema migration) ← 2025-11-25
    │   ├─→ T-016 (Leverage) ← 2025-12-10
    │   │   ├─→ T-017 (Funding rates) ← 2025-12-15
    │   │   └─→ T-022 (Liquidation monitoring) ← 2026-01-01
    │   └─→ T-019 (Futures backtesting) ← 2025-12-10
    │       └─→ T-021 (Dynamic thresholds) ← 2025-12-15
    └─→ T-018 (Live futures trading) ← 2026-01-01
        └─→ T-024 (Documentation) ← 2026-01-01

T-023 (Code cleanup) [Low priority, post-MVP] ← 2025-12-15
```

**Critical Path Milestones (from scope.md):**
- M1 (2025-11-20): T-015 complete → Futures API integration live
- M2 (2025-12-01): T-016 + T-019 → Leverage framework + backtesting ready
- M3 (2025-12-10): T-017 → Funding rate management operational
- M4 (2025-12-15): T-022 → Liquidation safeguards active
- M5 (2026-01-01): T-018 → Live futures trading on testnet
- M6 (2026-01-31): T-021 + optimization → Production-ready on mainnet

---

## Status Updates & Handoff Protocol

**Update Frequency:** Daily during active work, weekly during parallel work phases

**Handoff Format (from methodology.md §4):**
When handing off between sessions, include:
1. **Context Summary** (2-3 sentences)
2. **Active Task** (T-XXX title + acceptance criteria subset)
3. **Progress** (% complete, key blocker if any)
4. **Evidence** (Links to PRs, CI runs, test results)
5. **Next Steps** (What happens next session)
6. **Questions/Risks** (Anything uncertain)

**Example Handoff** (end of current session):
> Session 7 complete: T-014 ✅ (100%), documentation synced (design.md v1.3, scope.md v2.0). T-015 (Futures API integration) planned start 2025-11-09, target 2025-11-20. Binance futures SDK installed. No blockers. Next: Begin T-015 implementation (migrate execution engine to perpetuals API).

---

## Legend

| Symbol | Meaning |
|--------|---------|
| ⚪ | Not started |
| 🔵 | In progress |
| ✅ | Done |
| ⚠️ | Blocked |
| [feature] | New functionality |
| [bug] | Defect fix |
| [tech-debt] | Refactoring/cleanup |
| [docs] | Documentation |
| [infra] | Infrastructure |
| [research] | Investigation/spike |

---

## Cross-Document References

- **scope.md** (v2.0): Project vision, goals, success metrics, constraints for futures trading
- **design.md** (v1.3): Technical architecture, implementation patterns, testing strategy (current through T-014)
- **handoff.md**: Session-by-session progress tracking and context passing
- **methodology.md**: Process gates, acceptance criteria rules, Definition of Done (§5-6)
- **DOCUMENTATION_UPDATE_SUMMARY.md**: Summary of recent documentation changes (design.md v1.2→1.3, scope.md v1.0→2.0)

---

**End of tracker.md v1.0**
