# scope.md

**Version:** 1.0  
**Last updated:** 2025-11-11  
**Status:** Active — defines project boundaries and success criteria

---

## Purpose

This document defines what we're building, why we're building it, what success looks like, and what's explicitly out of scope for the **Statistical Arbitrage Binance Trading System**.

---

## Vision

Build a production-grade, event-driven statistical arbitrage trading system for cryptocurrency markets that autonomously identifies and exploits price inefficiencies through quantitative analysis. The system leverages pairs trading strategies on Binance (spot margin and futures) with robust risk management, real-time monitoring, and institutional-grade observability.

The system solves the problem of manual execution latency and human bias in statistical arbitrage trading by providing:
- Millisecond-latency automated execution
- Disciplined, rule-based risk management
- Full auditability via event streaming architecture
- Comprehensive monitoring and alerting

The approach is event-driven and modular: market data flows through Redis Streams to stateless strategy engines, which emit signals validated by risk managers, executed by client-agnostic engines, and tracked by position managers with PostgreSQL as the source of truth.

---

## Goals (what success looks like)

- **Automated pairs trading**: System identifies cointegrated pairs (BTCUSDT ↔ ETHUSDT), calculates z-scores, and executes mean-reversion trades autonomously
- **Institutional risk controls**: 5-layer defense (signal confidence, position sizing, daily VaR, exposure caps, circuit breaker) prevents catastrophic losses
- **Sub-second execution**: End-to-end latency from signal generation to order placement < 1000ms (p99)
- **High data quality**: Market data completeness > 99.9% with WebSocket failover to REST
- **Production observability**: 40+ Prometheus metrics, 10-panel Grafana dashboard, health endpoints for Kubernetes probes
- **Test-driven quality**: 338+ tests with 88%+ coverage, CI/CD pipeline enforcing quality gates
- **Reproducible backtesting**: Historical strategy validation with configurable parameters and performance analytics

---

## Success Metrics (SLOs)

- **Data completeness**: ≥ 99.9% (p50), measured as ticks received vs. expected
- **Execution latency**: ≤ 500ms (p95) from signal to order placement
- **End-to-end latency**: ≤ 1000ms (p99) from market data to execution result
- **API reliability**: < 1% error rate on Binance API calls
- **Test coverage**: ≥ 80% changed-line coverage on all PRs
- **Win rate**: ≥ 50% (target from strategy optimization, T-011)
- **Sharpe ratio**: > 1.5 (annualized, post-fee)
- **Maximum drawdown**: ≤ 10% of portfolio value
- **Risk compliance**: 0 unplanned violations of daily VaR (2%) or circuit breaker (5%) limits
- **Uptime**: > 99% availability (excluding planned maintenance)

---

## In Scope

**Core Trading System:**
- Real-time market data collection via Binance WebSocket (BTCUSDT, ETHUSDT)
- Pairs trading strategy (correlation analysis, z-score signals, mean reversion)
- Spot margin trading execution (long/short with auto-borrow/repay)
- Futures trading execution (leverage, isolated margin, atomic multi-leg orders)
- Position tracking and P&L calculation (realized + unrealized)
- Portfolio management with performance analytics

**Risk Management:**
- Signal confidence gating (min 0.5 from correlation + z-score)
- Position sizing limits (10% per trade, 20% single position max)
- Daily VaR enforcement (2% loss limit, 95% confidence)
- Portfolio exposure cap (80% total)
- Circuit breaker (emergency stop at 5% loss)
- Automatic margin management and liquidation prevention

**Infrastructure & Observability:**
- Event-driven architecture via Redis Streams
- TimescaleDB storage for market data, positions, trades
- 40+ Prometheus metrics (portfolio, risk, execution, market data)
- 10-panel Grafana dashboard (real-time monitoring)
- Health endpoints (system, database, collector, readiness)
- Docker containerization with multi-service orchestration

**Quality & Testing:**
- 338+ unit and integration tests (88%+ coverage)
- Backtesting framework with historical validation
- Strategy parameter optimization (walk-forward analysis)
- CI/CD pipeline (lint → build → test → coverage → security scans)
- Documentation (design.md, methodology, API docs)

**Configuration & Operations:**
- YAML-based configuration (trading, risk, database, backtest)
- Environment-based secrets management (.env, AWS Secrets Manager)
- Alembic database migrations
- Makefile for common operations
- Docker Compose for local development and production deployment

---

## Out of Scope (for now)

- **Multi-exchange support**: Only Binance (spot margin + futures); no Coinbase, Kraken, etc.
- **Advanced strategies**: No ML-based signals, options spreads, triangular arbitrage
- **Options/derivatives**: No options trading, perpetual swaps beyond basic futures
- **Multi-asset portfolios**: Focus on BTC/ETH pairs only
- **Web UI/trading dashboard**: No custom web interface (Grafana only)
- **Mobile app or notifications**: No Telegram/Slack alerts, mobile apps
- **Automated reporting**: No daily/weekly email reports, PDF generation
- **Multi-user/team support**: Single-user system, no role-based access control
- **Regulatory compliance tools**: No trade reporting, tax calculations, KYC/AML
- **High-frequency trading**: No microsecond latency optimization, FPGA acceleration
- **Vendor lock-in**: No AWS-specific services (Lambda, DynamoDB, etc.) beyond Secrets Manager

---

## Constraints & Assumptions

**Constraints:**
- Must use Python 3.11+ for async/await support and type hints
- Must use Binance Connector SDK (official) for exchange connectivity
- Must use PostgreSQL for ACID compliance (no NoSQL for positions)
- Must use Redis Streams for event bus (no Kafka, RabbitMQ)
- Docker required for local development and deployment
- Secrets never committed to Git (enforcement via .gitignore and pre-commit hooks)
- No external dependencies requiring paid licenses (open-source only)
- Position limits enforced at code level (not just configuration)

**Assumptions:**
- AI assistant cannot execute code; human operator runs commands and provides outputs
- Binance API availability > 99.9% with documented rate limits
- Testnet environment available for development and testing
- Users have basic understanding of trading, margin, and risk management
- Market data feed quality sufficient for strategy (no exotic instruments)
- PostgreSQL and Redis infrastructure available (Docker or managed services)
- English as working language for documentation and logs
- Git and PR-based workflow with code review

---

## Stakeholders

| Stakeholder | Role | Responsibility |
|-------------|------|----------------|
| Ivan Hahanov | Owner/Lead | Defines scope, approves architecture, implements features |
| AI Assistant (GitHub Copilot) | Actor | Implements features per methodology, generates code, validates design |
| DevOps/Infra Team | Support | Provides Docker/K8s infrastructure (if deployed to cloud) |
| QA/Test Lead | Advisor | Reviews test coverage, validates quality gates |
| Risk Management | Advisor | Validates risk limits, approves circuit breaker logic |
| Trading Strategist | Advisor | Validates strategy logic, parameter selection, backtesting |
| End Users (Traders) | Actors | Use system for live trading, provide feedback on performance |

---

## Risks (initial)

- **Exchange downtime** → Mitigation: WebSocket reconnection with exponential backoff, REST API fallback, circuit breaker halts trading if >3 failures in 5 minutes
- **Correlation breakdown** → Mitigation: Real-time correlation monitoring, auto-pause if correlation < 0.7, daily parameter recalibration
- **Partial order fills** → Mitigation: Atomic multi-leg execution with rollback, retry logic, alert on rollback failure
- **Database unavailable** → Mitigation: Stop trading if DB down >30s, reconcile cache from DB on recovery, health checks in K8s probes
- **Redis lag** → Mitigation: Monitor XPENDING, alert if lag >10s, scale consumers horizontally
- **Configuration errors** → Mitigation: Pydantic schema validation, staging environment tests, dry-run mode
- **API key leakage** → Mitigation: Secrets in .env (local) or AWS Secrets Manager (prod), never logged, 90-day rotation, IP whitelist
- **Market volatility spikes** → Mitigation: Circuit breaker at 5% loss, max drawdown 10%, VaR enforcement
- **Insufficient test coverage** → Mitigation: 80% coverage gate in CI, pre-commit hooks, peer review on all PRs
- **Backtesting overfitting** → Mitigation: Walk-forward validation, out-of-sample testing, parameter sensitivity analysis

---

## Milestones (target dates, adjust as needed)

- **M1**: Core event-driven architecture (Redis Streams, PostgreSQL, FastAPI) — Completed: 2025-10-15
- **M2**: Pairs trading strategy implementation with spot margin execution — Completed: 2025-10-22
- **M3**: Risk management framework (5-layer defense) — Completed: 2025-10-28
- **M4**: Monitoring and observability (Prometheus, Grafana, 40+ metrics) — Completed: 2025-11-05
- **M5**: Testing and CI/CD (338 tests, 88% coverage, quality gates) — Completed: 2025-11-05
- **M6**: Futures execution engine (leverage, atomic multi-leg) — Completed: 2025-11-11
- **M7**: Strategy parameter optimization (walk-forward, sensitivity analysis) — Target: 2025-11-18
- **M8**: Production readiness (security audit, load testing, runbooks) — Target: 2025-11-25
- **M9**: Live trading validation (testnet → small live trades → full deployment) — Target: 2025-12-05

---

## Dependencies

- **Binance API access**: Available, owned by Binance, medium risk if downtime or rate limit changes
- **Docker infrastructure**: Available, owned by DevOps, low risk (local fallback available)
- **PostgreSQL 15+**: Available, owned by DBA team (if cloud-hosted), low risk
- **Redis 7+**: Available, owned by DevOps, low risk
- **Prometheus/Grafana**: Available, owned by Monitoring team, low risk (can deploy locally)
- **Testnet environment**: Available, owned by Binance, low risk (free tier)
- **Historical market data**: Available via Binance REST API, low risk (cached locally for backtests)
- **CI/CD pipeline**: Pending, owned by DevOps, medium risk if not available (can run locally via pytest)
- **Secrets management (AWS Secrets Manager)**: Optional, owned by Security team, low risk (local .env fallback)

---

## Non-Goals (what we explicitly won't do)

- This is not a general-purpose trading platform (no support for stocks, forex, commodities)
- This is not a portfolio management system for multiple users or teams
- This is not a financial advisory service (no investment recommendations, wealth management)
- This is not a market maker or liquidity provider (directional trading only)
- This is not a high-frequency trading system (latency target is milliseconds, not microseconds)
- This is not a research platform for strategy backtesting (focus on production deployment)
- This is not a compliance or regulatory reporting tool (no tax calculations, audit trails for SEC/FINRA)
- This is not a blockchain/DeFi protocol (centralized exchange only)

---

## Changelog

| Date | Version | Changes | Author |
|------|---------|---------|--------|
| 2025-11-11 | 1.0 | Initial scope defined based on README, design.md, and project structure | Ivan Hahanov |

---

**End of scope.md**
