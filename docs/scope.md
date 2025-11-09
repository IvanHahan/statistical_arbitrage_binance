# scope.md

**Version:** 2.0  
**Last updated:** 2025-11-09  
**Status:** Active — defines project boundaries and success criteria (Updated: Futures Trading Focus)

---

## Purpose

This document defines what we're building, why we're building it, what success looks like, and what's explicitly out of scope for the **Statistical Arbitrage Binance Futures** trading system.

---

## Vision

Develop an automated statistical arbitrage trading system for Binance cryptocurrency **futures markets** that identifies and exploits price inefficiencies between related perpetual contracts through quantitative analysis and algorithmic execution.

The system will detect temporary price divergences between correlated cryptocurrency pairs (e.g., BTCUSDT vs ETHUSDT perpetuals), execute atomic pairs trades with leverage and short-selling capabilities to capture profit from mean reversion, and manage risk through position sizing, dynamic stop-losses, and portfolio constraints.

The approach combines statistical modeling, real-time market data analysis, beta-adjusted hedging ratios, and automated order execution to generate consistent returns while maintaining strict risk controls and capital efficiency through leveraged futures.

---

## Key Strategic Changes (vs Previous Spot Trading)

**Why Futures for Pairs Arbitrage:**
1. **Efficient Short-Selling**: Futures allow direct short positions without borrow/repay complexity
2. **Higher Capital Efficiency**: Leverage enables larger notional exposure with smaller capital requirement
3. **Reduced Spread**: Futures typically have tighter spreads than spot markets
4. **Liquidity**: Perpetual contracts offer superior liquidity for statistical arbitrage
5. **Atomic Execution**: No separate borrow operations needed; both legs execute simultaneously
6. **Leverage Optimization**: 1-20x leverage available; pair strategies use 2-5x conservatively

**Current Capabilities (from T-014):**
- ✅ Atomic pairs trading with beta-adjusted hedging ratios
- ✅ Time-based exit (configurable max holding period)
- ✅ Mean reversion exit (z-score convergence detection)
- ✅ Reversal logic for partial failure recovery
- ✅ Full portfolio tracking and P&L calculation

**Futures-Specific Enhancement (Target - T-015):**
- ⚪ Native futures API integration (replace spot margin with perpetual contracts)
- ⚪ Leverage configuration per strategy (conservative: 2-5x)
- ⚪ Funding rate management and optimization
- ⚪ Position size scaling based on leverage
- ⚪ Enhanced stop-loss using futures liquidation prices
- ⚪ Isolated vs Cross margin mode selection

---

## Goals (what success looks like)

- Profitable pairs arbitrage in futures markets with positive Sharpe ratio > 1.0
- Real-time market data ingestion and processing with <100ms latency
- Atomic pairs trade execution with beta-adjusted position sizing using 2-5x leverage
- Backtesting framework validating strategies on historical futures data
- Live trading system on Binance Perpetual Futures with performance monitoring
- Risk management preventing daily losses exceeding 1% of portfolio (reduced from 2% due to leverage)
- Funding rate-aware position holding and profit optimization
- Comprehensive logging and analytics for strategy performance analysis

---

## Success Metrics (SLOs)

- **Strategy Performance**: Annual Sharpe ratio ≥ 1.5, maximum drawdown ≤ 10% (with leverage)
- **System Latency**: Market data processing ≤ 100ms (p90), order execution ≤ 500ms (p95)
- **Uptime**: Trading system availability ≥ 99.5% during market hours
- **Risk Management**: Daily VaR breach rate ≤ 5%, position limits never exceeded, liquidation avoidance
- **Data Quality**: Market data completeness ≥ 99.9%, order fill rate ≥ 95%
- **Backtesting Accuracy**: Strategy correlation between backtest and live ≥ 0.8
- **Alert Response**: Critical alerts acknowledged within 5 minutes
- **Capital Efficiency**: ROI on collateral > 50% annualized (with leverage)
- **Funding Rate Impact**: Net P&L positive after deducting funding rate costs

---

## In Scope

- **Market Data**: Real-time price feeds for Binance Perpetual Futures contracts (BTCUSDT, ETHUSDT, etc.)
- **Strategy**: Statistical pairs arbitrage with beta-adjusted hedging for futures
- **Execution**: Atomic pairs trading on perpetual contracts with leverage management
- **Risk Management**: Position sizing with leverage constraints, liquidation protection, daily loss limits
- **Portfolio Management**: Pair-level P&L tracking, funding rate accounting, unrealized P&L
- **Backtesting**: Historical futures data replay with slippage and funding rate modeling
- **Monitoring**: Real-time performance dashboard, metrics collection, alerting system
- **Configuration**: Leverage levels (per pair strategy), entry/exit thresholds, risk parameters, funding rate optimization

---

## Out of Scope (for now)

- Trading on spot markets or other exchanges
- High-frequency trading strategies requiring microsecond latency
- Machine learning or AI-based predictive models
- Options strategies or expiring quarterly/monthly contracts
- Cross-exchange arbitrage opportunities
- Manual trading interfaces or discretionary trading tools
- Regulatory compliance beyond Binance API terms of service
- Multi-currency portfolio hedging or forex strategies
- Market making or liquidity provision
- Futures strategies unrelated to pairs arbitrage (e.g., directional bets)

---

## Constraints & Assumptions

**Constraints:**
- Must comply with Binance API rate limits and terms of service
- Cannot exceed account leverage limits (typically 20x but conservative at 2-5x for pairs)
- System must handle margin calls and liquidation risks gracefully
- All secrets (API keys) remain in local environment only (or AWS Secrets Manager in production)
- Daily loss limits enforced at portfolio level (1% of collateral)
- Funding rates must be tracked and P&L adjusted accordingly

**Assumptions:**
- Binance Perpetual Futures API provides reliable market data and order execution
- Cryptocurrency perpetual contracts exhibit statistical arbitrage opportunities (correlated pairs)
- Network connectivity is stable with <50ms latency to Binance servers
- Trading account has sufficient collateral for intended leverage (e.g., $10k for $50-100k notional at 5x)
- Market microstructure allows profitable execution after transaction costs and funding rates
- Funding rates are manageable and occasionally profitable (not consistently negative)
- Leverage levels (2-5x) are achievable without systemic liquidation risk

---

## Stakeholders

| Stakeholder | Role | Responsibility |
|-------------|------|----------------|
| Ivan Hahanov | Owner/Developer | Design system, implement futures integration, manage risk |
| AI Assistant | Developer | Implement features per methodology, code generation, testing |
| Binance | Platform Provider | Perpetual futures market data, order execution, collateral management |

---

## Risks & Mitigations

| Risk | Impact | Mitigation |
|------|--------|-----------|
| **Liquidation Risk** | Margin call could force position closure at unfavorable prices | Conservative leverage (2-5x), daily loss limits, liquidation price monitoring |
| **Funding Rate Risk** | Negative funding rates reduce profitability | Real-time funding rate tracking, position holding optimization, strategy adjustment |
| **Market Gap Risk** | Sudden price moves could break correlation assumptions | Time-based stop-loss (24h max hold), mean reversion exit, daily VaR limits |
| **API Downtime** | Trading halts if Binance API unavailable | Monitoring, graceful shutdown, position liquidation safeguards |
| **Execution Risk** | Slippage on order fills reduces profit margins | Realistic futures slippage modeling in backtest, market order sizing |
| **Leverage Risk** | Overleverage amplifies losses | Strict leverage caps per pair, automated de-leverage on limits breach |
| **Data Quality** | Missing or erroneous market data | Anomaly detection, data validation, fallback to cached prices |

---

## Milestones (revised for futures migration)

- **M1**: Futures API integration and testing — Target: 2025-11-20
- **M2**: Futures-native pairs strategy implementation — Target: 2025-12-01
- **M3**: Leverage and margin management framework — Target: 2025-12-10
- **M4**: Funding rate tracking and optimization — Target: 2025-12-15
- **M5**: Live futures trading with monitoring — Target: 2026-01-01
- **M6**: Strategy optimization on futures historical data — Target: 2026-01-31

---

## Dependencies

- **Binance Futures API Access**: Available, owned by Binance, critical dependency
- **Perpetual Futures Market Data**: Available, owned by Binance, critical for strategy
- **Python Trading Libraries**: Available (binance-connector, pandas, numpy), low risk
- **Database Infrastructure**: Available (TimescaleDB), low risk
- **Network Connectivity**: Available, owned by ISP, medium risk if connection issues
- **Collateral Availability**: Depends on trading account funding, critical for leverage

---

## Non-Goals (what we explicitly won't do)

- This is not a general futures trading platform for all strategies
- This is not a directional futures trading system (long/short individual assets)
- This is not a social trading or copy-trading system
- This is not a portfolio management system for manual trades
- This is not a research platform for fundamental analysis
- This is not a market making or liquidity provision system for futures
- This is not a compliance or regulatory reporting framework
- This is not a multi-user or client-facing trading application
- This is not an options trading platform
- This is not a perpetual funding rate arbitrage system (only pairs arbitrage)

---

## Changelog

| Date | Version | Changes | Author |
|------|---------|---------|--------|
| 2025-11-09 | 2.0 | **Major Revision**: Migrated from spot trading to futures trading focus. Added rationale for futures arbitrage (capital efficiency, short-selling, liquidity). Updated vision, goals, and SLOs for perpetual contracts. Added leverage management, funding rate optimization, and liquidation risk mitigations. Removed spot margin trading references. Added futures-specific milestones and constraints. | Ivan Hahanov |
| 2024-11-02 | 1.0 | Initial scope defined for spot trading | Ivan Hahanov |


---

**This document ensures clear boundaries and success criteria for the Statistical Arbitrage Binance trading system project.**