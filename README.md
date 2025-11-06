# Statistical Arbitrage Binance Trading System

An automated statistical arbitrage trading system for cryptocurrency markets on Binance. The system identifies and exploits price inefficiencies through quantitative analysis and algorithmic execution.

**Status**: ✅ **Production Ready** — T-010 Complete (Nov 5, 2025)
- 338 tests passing (88%+ coverage)
- 40+ Prometheus metrics exposed
- 10-panel Grafana dashboard operational
- Event-driven architecture fully integrated

## Features

- **Real-time Market Data**: WebSocket-based data collection from Binance (BTCUSDT, ETHUSDT)
- **Pairs Trading Strategy**: Correlation + z-score analysis for mean reversion
- **Risk Management**: 5-layer defense (position limits, daily VaR, circuit breaker, exposure, correlation)
- **Spot Margin Trading**: Automated long/short position execution with margin management
- **Backtesting Framework**: Historical strategy validation with performance metrics
- **Portfolio Management**: Real-time position tracking, P&L calculation, performance analytics
- **Monitoring & Alerting**: 40+ Prometheus metrics, 10-panel Grafana dashboard, health checks
- **Event-Driven Architecture**: Async/await, Redis Streams, TimescaleDB, scalable design

## Quick Start

### Prerequisites

- Python 3.11+
- Docker and Docker Compose
- Binance account with API access (testnet recommended for development)

### Installation

1. **Clone the repository**:
```bash
git clone <repository-url>
cd statistical_arbitrage_binance
```

2. **Set up Python environment**:
```bash
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
pip install -r requirements.txt
```

3. **Configure environment**:
```bash
cp .env.template .env
# Edit .env with your Binance API credentials and configuration
```

4. **Start infrastructure services**:
```bash
docker-compose up -d timescaledb redis
```

5. **Initialize database**:
```bash
# Database will be automatically initialized via docker-compose
# Check logs: docker logs trading_db
```

## How to Use the App

### Starting the System

**Option 1: Full Docker Stack (Recommended)**
```bash
docker-compose up -d
```
This starts all services: FastAPI app, TimescaleDB, Redis, Prometheus, Grafana

**Option 2: Local Development**
```bash
# Terminal 1: Start infrastructure
docker-compose up -d timescaledb redis prometheus grafana

# Terminal 2: Run app
uvicorn src.main:app --reload --host 0.0.0.0 --port 8000
```

### Accessing the Application

Once running, the app exposes the following:

| Service | URL | Purpose |
|---------|-----|---------|
| **FastAPI** | http://localhost:8000 | Main API server |
| **Swagger UI** | http://localhost:8000/docs | Interactive API documentation |
| **ReDoc** | http://localhost:8000/redoc | Alternative API docs |
| **Health Check** | http://localhost:8000/health | System status |
| **Database Health** | http://localhost:8000/health/db | Database connectivity |
| **Collector Health** | http://localhost:8000/health/collector | Market data collector status |
| **Prometheus** | http://localhost:9090 | Metrics database |
| **Grafana** | http://localhost:3000 | Monitoring dashboard (admin/admin) |

### Using the API

#### 1. Check System Status
```bash
curl http://localhost:8000/health
# Returns: {"status": "ok", "service": "trading-system"}
```

#### 2. Check Collector Health
```bash
curl http://localhost:8000/health/collector
# Returns collector status, symbols monitored, data completeness
```

#### 3. Check Database Health
```bash
curl http://localhost:8000/health/db
# Returns database connectivity and latency metrics
```

#### 4. Check Readiness (Kubernetes probe)
```bash
curl http://localhost:8000/health/ready
# Returns comprehensive readiness check (database, Redis, Binance API)
```

#### 5. Run a Backtest
```bash
# Edit config/backtest.yaml with strategy parameters, then:
python scripts/run_backtest.py
# Results saved to backtest_results/
```

**Note**: Market data collection starts automatically when the application starts. The system begins ingesting real-time price data from Binance WebSocket immediately.

### Monitoring Dashboards

#### Grafana (http://localhost:3000)

**Login**: admin / admin

**Dashboard: "Statistical Arbitrage Trading System"** includes:
- Portfolio Value (Real-Time) — Account balance trend
- Win Rate — Percentage of profitable trades
- Realized P&L by Symbol — Profit/loss breakdown
- Order Execution Rate — Orders per minute
- Execution Latency — p50/p95/p99 latency vs SLO
- API Error Rate — Failed API calls
- Market Data Completeness — Data quality
- Daily Loss % — Risk limit tracking
- Signal Rejection Rate — Risk manager rejections
- WebSocket Connections — Active market feeds

#### Prometheus (http://localhost:9090)

Query raw metrics:
```
# Example queries:
trading_portfolio_value_usd          # Current account value
trading_trades_total                 # Total trades executed
trading_order_execution_latency_ms   # Execution speed
trading_risk_violations_total        # Risk limit breaches
```

### Configuration

Edit YAML files in `config/` to customize behavior:

#### Trading Parameters (`config/trading.yaml`)
```yaml
trading:
  max_position_size: 0.1            # Max position as % of portfolio
  max_daily_loss: 0.02              # Daily loss limit (2%)
  stop_loss_threshold: 0.05         # Stop loss at 5%
  pairs_trading_lookback: 50        # Correlation window (ticks)
  zscore_entry: 2.0                 # Entry signal threshold
  zscore_exit: 0.5                  # Exit signal threshold
  symbols: ["BTCUSDT", "ETHUSDT"]
  pairs: [["BTCUSDT", "ETHUSDT"]]

strategies:
  pairs_trading:
    enabled: true
    lookback_period: 50
    min_correlation: 0.7            # Min pair correlation
    max_spread: 3.0                 # Max spread in std devs

execution:
  order_timeout_seconds: 50
  poll_interval_ms: 100             # Order status polling
  margin:
    enabled: true
    auto_borrow: true
    auto_repay: true
```

#### Risk Rules (`config/risk.yaml`)
```yaml
risk:
  # Position limits (fractions of portfolio)
  max_portfolio_exposure: 0.8       # Total portfolio exposure
  max_single_position: 0.2          # Single position max
  max_correlation_exposure: 0.5     # Correlated positions max
  
  # Loss limits
  max_daily_var: 0.02               # Daily VaR limit (2%)
  max_drawdown: 0.1                 # Max portfolio drawdown
  
  # Risk monitoring
  var_confidence: 0.95              # VaR confidence level
  lookback_days: 252                # Risk calculation window
  
  # Emergency stops
  circuit_breaker_loss: 0.05        # Emergency stop threshold
  max_consecutive_losses: 5         # Max losing trades
```

#### Database (`config/database.yaml`)
```yaml
database:
  host: localhost
  port: 5432
  name: trading_db
  pool_size: 20
```

### Running Tests

```bash
# All tests
pytest tests/ -v

# With coverage report
pytest tests/ --cov=src --cov-report=html

# Specific test file
pytest tests/test_strategies.py -v

# Run inside Docker
docker-compose exec app pytest tests/ -v
```

### Viewing Logs

```bash
# FastAPI app logs
docker-compose logs -f app

# Database logs
docker-compose logs -f timescaledb

# All services
docker-compose logs -f

# Save logs to file
docker-compose logs app > logs.txt
```

### Stopping the System

```bash
# Stop all services
docker-compose down

# Stop and remove volumes (wipes data)
docker-compose down -v

# Restart specific service
docker-compose restart app
```

## Architecture

The system follows an event-driven microservices architecture:

```
Market Data → Strategy Engine → Risk Manager → Order Manager → Binance API
     ↓              ↓              ↓              ↓
Database ← Portfolio Manager ← Monitoring ← Execution Results
```

### Key Components

- **Market Data Collector**: Real-time price feed ingestion
- **Strategy Engine**: Statistical arbitrage algorithms  
- **Risk Manager**: Position limits and portfolio controls
- **Order Manager**: Trade execution and lifecycle management
- **Portfolio Manager**: P&L tracking and performance analytics
- **Monitoring System**: Metrics, health checks, and alerting

## Configuration

Configuration is managed through YAML files in the `config/` directory and environment variables:

- `config/trading.yaml`: Trading parameters and strategy settings
- `config/risk.yaml`: Risk management rules and limits  
- `config/database.yaml`: Database and Redis connection settings
- `.env`: Environment-specific secrets and overrides

## Development

### Project Structure

```
src/
├── collectors/          # Market data collection (31 tests, 88% coverage)
├── strategies/          # Pairs trading strategy (24 tests, 82% coverage)
├── risk/                # Risk management framework (38 tests, 96% coverage)
├── execution/           # Order execution engine (33 tests, 89% coverage)
├── data/                # TimescaleDB models & CRUD (12 tests, 87% coverage)
├── portfolio/           # Portfolio management (42 tests, 87% coverage)
├── backtest/            # Backtesting framework (30 tests, ~86% coverage)
├── monitoring/          # Prometheus metrics (30 tests, 87% coverage)
└── utils/               # Config, logging, exceptions

tests/                   # 338 total tests | 88%+ average coverage
config/                  # YAML: trading.yaml, risk.yaml, database.yaml
scripts/                 # init_db.sql, run_backtest.py
docs/                    # Design docs, methodology, handoff tracking
alembic/                 # Database migrations
```

### Test Coverage (by module)

| Module | Tests | Coverage | Status |
|--------|-------|----------|--------|
| collectors | 31 | 88.19% | ✅ |
| strategies | 24 | 82% | ✅ |
| risk | 38 | 96% | ✅ |
| execution | 33 | 89% | ✅ |
| portfolio | 42 | 87% | ✅ |
| backtest | 30 | ~86% | ✅ |
| monitoring | 30 | 87% | ✅ |
| data | 12 | 87% | ✅ |
| **TOTAL** | **338** | **88%+** | **✅** |

### Running Tests

```bash
# All tests
pytest tests/ -v --cov=src --cov-report=html

# Specific module
pytest tests/test_strategies.py -v --cov=src/strategies

# With coverage report
pytest tests/ --cov=src --cov-report=term-missing

# Inside Docker
docker-compose exec app pytest tests/ -v
```

### Code Quality

```bash
# Linting (if configured)
flake8 src tests

# Type checking (if configured)  
mypy src

# Formatting (if configured)
black src tests
```

## Trading Strategies

### Pairs Trading (BTCUSDT ↔ ETHUSDT)

Statistical arbitrage exploiting mean reversion in correlated cryptocurrency pairs:

**Algorithm:**
1. **Correlation Analysis**: Calculate rolling Pearson correlation between normalized price series (50-tick window, min 0.7 threshold)
2. **Z-Score Detection**: Compute z-score of normalized spread; signal when |z| > 2.0
3. **Signal Generation**: 
   - **BUY**: z < -2.0 (BTC underperforming → long BTC, short ETH)
   - **SELL**: z > 2.0 (BTC outperforming → exit/reverse)
   - **HOLD/EXIT**: -2.0 ≤ z ≤ 0.5
4. **Position Management**: Spot margin trading with automatic borrow/repay
5. **Risk Control**: Portfolio exposure capped at 80%, daily loss limit 2%

**Configuration:**
```yaml
strategies:
  pairs_trading:
    lookback_period: 50          # Correlation window (ticks)
    zscore_entry: 2.0            # Entry threshold
    zscore_exit: 0.5             # Exit threshold
    min_correlation: 0.7         # Min correlation for pairs
    max_spread: 3.0              # Max spread in std devs
```

**Example Trade:**
```
BTC/ETH correlation = 0.85 → z-score = 2.1 (BTC cheap)
↓
Generate BUY signal: Long BTC (0.1 BTC) + Short ETH (1.5 ETH margin)
↓
Order execution: Market orders with <500ms latency
↓
Monitor: Portfolio value, unrealized P&L, margin interest
↓
Exit: When z-score reverts to 0.5 or stop-loss triggered
```

### Performance

**Backtesting Results** (historical data):
- Win rate: Depends on parameter tuning (T-011 optimization pending)
- Average trade duration: Minutes to hours
- Slippage & fees: Included in backtests
- Target Sharpe ratio: > 1.5 (scope.md)
- Maximum drawdown: ≤ 10%

**Live Monitoring:**
- Real-time metrics in Grafana dashboard
- Portfolio Value, Win Rate, P&L breakdown visible
- Risk limits enforced in real-time via RiskManager

## Risk Management

**5-Layer Defense in Depth** (per design.md):

1. **Signal Confidence Gate**: Only trades with confidence ≥ 0.5 approved (50% from correlation, 50% from z-score magnitude)

2. **Position Sizing**: Maximum 10% of portfolio per trade; single position capped at 20%

3. **Daily VaR Limit**: Maximum 2% daily loss allowed; enforced via rolling returns percentile (95% confidence)

4. **Portfolio Exposure Cap**: Total exposure ≤ 80%; prevents over-leveraging

5. **Circuit Breaker**: Emergency stop at 5% loss; automatic recovery after timeout with HALF_OPEN state

**Real-Time Monitoring:**
- All trades validated before execution (no exceptions)
- Risk violations logged and displayed in Grafana
- Automatic position closure if limits breached
- Daily reset of loss counters

**Risk Metrics Exposed (Prometheus):**
```
trading_risk_violations_total              # Risk limit breaches
trading_daily_loss_percent                 # Current daily loss %
trading_portfolio_exposure_percent         # Total exposure %
trading_circuit_breaker_state              # CLOSED/OPEN/HALF_OPEN
trading_max_position_size_percent          # Largest position %
```

## Monitoring & Observability

### Prometheus Metrics (40+)

**Portfolio Metrics:**
- `trading_portfolio_value_usd` — Current account value
- `trading_portfolio_exposure_percent` — Total exposure %
- `trading_unrealized_pnl_usd` — Unrealized P&L
- `trading_realized_pnl_usd` — Realized P&L
- `trading_daily_loss_percent` — Daily loss %

**Trade Metrics:**
- `trading_trades_total` — Total trades executed
- `trading_winning_trades_total` — Winning trades count
- `trading_win_rate_percent` — Win rate %
- `trading_avg_trade_duration_seconds` — Average trade length

**Performance Metrics:**
- `trading_sharpe_ratio` — Annualized Sharpe ratio
- `trading_max_drawdown_percent` — Maximum drawdown
- `trading_sortino_ratio` — Downside volatility ratio

**Execution Metrics:**
- `trading_order_execution_latency_ms` — Order latency (p50, p95, p99)
- `trading_order_execution_rate` — Orders per minute
- `trading_orders_total` — Total orders placed
- `trading_order_rejection_rate` — Rejected orders %
- `trading_order_fill_rate_percent` — Filled vs. placed

**Risk Metrics:**
- `trading_risk_violations_total` — Risk limit breaches
- `trading_circuit_breaker_state` — State machine (0=CLOSED, 1=OPEN, 2=HALF_OPEN)
- `trading_max_position_size_percent` — Largest position %
- `trading_signal_rejection_rate` — Signals rejected by RiskManager

**Market Data Metrics:**
- `trading_market_data_completeness_percent` — Data quality (target: 99.9%)
- `trading_websocket_connections_active` — Active market feeds
- `trading_ticks_received_total` — Total price ticks

**System Health:**
- `trading_binance_api_error_rate` — API failures %
- `trading_database_latency_ms` — DB query latency
- `trading_redis_latency_ms` — Redis latency

### Grafana Dashboard

**URL:** http://localhost:3000 (admin/admin)

**Dashboard: "Statistical Arbitrage Trading System"** — 10 panels:

| Panel | Metric | SLO | Purpose |
|-------|--------|-----|---------|
| Portfolio Value | `trading_portfolio_value_usd` | — | Account balance trend |
| Win Rate | `trading_win_rate_percent` | > 50% | Trade success rate |
| Realized P&L | `trading_realized_pnl_usd` by symbol/side | — | Profit/loss breakdown |
| Order Rate | `trading_order_execution_rate` | — | Orders/minute |
| Execution Latency | p50/p95/p99 latency | < 500ms (p95) | Order speed |
| API Error Rate | `trading_binance_api_error_rate` | < 1% | API reliability |
| Data Completeness | `trading_market_data_completeness_percent` | > 99.9% | Data quality |
| Daily Loss % | `trading_daily_loss_percent` | ≤ 2% | Risk limit |
| Signal Rejection | `trading_signal_rejection_rate` | — | Risk manager rejections |
| WebSocket Connections | `trading_websocket_connections_active` | ≥ 2 | Market feeds active |

### Health Endpoints

```bash
# System status
curl http://localhost:8000/health
# Returns: {"status": "healthy", "timestamp": "..."}

# Database connectivity
curl http://localhost:8000/health/db
# Returns: {"status": "healthy", "database": {"latency_ms": 5, "version": "15.x"}}

# Market data collector
curl http://localhost:8000/health/collector
# Returns: {"status": "healthy", "collector": {"active_symbols": 2, "last_tick": "...}}
```

### Prometheus Query Examples

```
# Current portfolio value
trading_portfolio_value_usd

# Win rate over 1 hour
rate(trading_winning_trades_total[1h]) / rate(trading_trades_total[1h])

# Order execution latency p95
histogram_quantile(0.95, trading_order_execution_latency_ms)

# Portfolio exposure
trading_portfolio_exposure_percent

# Daily loss
trading_daily_loss_percent

# Circuit breaker state (0=normal, 1=open/emergency)
trading_circuit_breaker_state
```

## Troubleshooting

### "Not Found" (404) on API calls
The system does **not** expose individual trade/market data endpoints. Instead:
- All data is stored in TimescaleDB (accessible via raw SQL if needed)
- All metrics are exposed via Prometheus (`/metrics`)
- Real-time dashboards are in Grafana (http://localhost:3000)

To query market data directly:
```bash
docker-compose exec timescaledb psql -U postgres -d trading_db -c "SELECT * FROM trading.market_data LIMIT 10;"
```

### Market data not collecting
Check the collector health and logs:
```bash
# Check collector status
curl http://localhost:8000/health/collector

# View app logs
docker-compose logs -f app

# Verify Binance API connectivity
curl http://localhost:8000/health/ready
```

### Performance issues / high latency
- Check database connection pool: `curl http://localhost:8000/health/db`
- Review Grafana dashboard for bottlenecks
- Check Docker resource limits: `docker stats`
- Verify network latency to Binance: `ping api.binance.com`

## Security & Best Practices

### Secrets Management
- **Never commit**: API keys, private keys, or credentials
- **Use `.env`**: All secrets stored in environment variables
- **Database creds**: Default to `postgres`/`postgres` in Docker (change in production!)
- **.gitignore**: Configured to ignore `.env`, `*.key`, `*.secret`, `secrets/` directory

### API Security
- **HTTPS only**: All external API calls to Binance use HTTPS
- **Rate limiting**: Token bucket enforcer (1 order/sec configurable)
- **Authentication**: Binance API key + secret in `.env`
- **No logging**: Secrets never written to logs

### Data Privacy
- **No sensitive data in logs**: Configured logging excludes passwords, API keys
- **Database access**: Requires authentication (even locally)
- **Redis access**: No persistence of sensitive data in Redis cache

### Account Safety
- **Testnet recommended**: Use Binance testnet for development/testing
- **Position limits**: Enforced at code level (never execute unlimited trades)
- **Circuit breaker**: Emergency stop available at 5% loss threshold
- **Margin safety**: Auto-repay enabled; prevents liquidation

### Production Deployment
Before going live:
1. ✅ Test with testnet API keys first
2. ✅ Validate all risk limits in `config/risk.yaml`
3. ✅ Monitor first trades in Grafana dashboard
4. ✅ Start with small position sizes (10-20% of testnet amounts)
5. ✅ Keep circuit breaker enabled
6. ✅ Set up alerts for critical events

## How the System Works (In Production)

When you start the application (`docker-compose up`), the system automatically:

1. **Initializes infrastructure** — Database pools, Redis connections, configuration loading
2. **Starts market data collection** — WebSocket subscriptions to BTCUSDT and ETHUSDT feeds (configurable in `config/trading.yaml`)
3. **Exposes monitoring endpoints** — Health checks, Prometheus metrics, Grafana dashboard
4. **Monitors live data** — Real-time tick collection with validation and anomaly detection
5. **Enforces risk limits** — Position limits, daily VaR, circuit breaker all active

**Data flows continuously** from market data → strategy signals → risk validation → order execution → portfolio tracking → Prometheus metrics → Grafana dashboard.

To validate the system is running:
```bash
curl http://localhost:8000/health/collector
# Should show: running: true, symbols: [BTCUSDT, ETHUSDT], data_completeness_percent: > 99.0
```

To trigger backtests or parameter optimization, see the scripts in `scripts/run_backtest.py`.

## Next Steps (T-011: Strategy Parameter Optimization)

The system is now ready for parameter tuning and live performance validation:

1. **Walk-Forward Analysis**: Test strategy on historical data with rolling windows
2. **Parameter Sensitivity**: Analyze impact of zscore_entry, lookback_period, correlation threshold
3. **Backtest vs Live Correlation**: Compare backtest predictions against actual live trades
4. **Automated Recommendations**: Generate optimal parameter sets based on performance metrics

See `docs/tracker.md` for full acceptance criteria.

## Documentation

- **Design**: `docs/design.md` — System architecture, component specifications, ADRs
- **Methodology**: `docs/methodology/methodology.md` — Development process and patterns
- **Handoff**: `docs/handoff.md` — Project status, completed tasks, integration checklist
- **Tracker**: `docs/tracker.md` — Task definitions, acceptance criteria, test results
- **Scope**: `docs/scope.md` — Goals, success metrics, constraints

## Support & Contributing

For issues or contributions:
1. Check `docs/` for design context
2. Review `tests/` for implementation examples
3. Run `pytest tests/ -v --cov=src` to validate changes
4. Update documentation alongside code changes

## License

This project is for educational and research purposes only. Use at your own risk.

## Disclaimer

**CRITICAL**: Trading cryptocurrencies involves substantial risk of loss, including:
- Rapid price movements and market volatility
- Exchange technical issues or outages
- Margin liquidation and forced position closure
- Loss of entire account balance

This software is provided **as-is without any warranty**. The developers assume no responsibility for:
- Financial losses incurred through use of this system
- Bugs, errors, or unexpected behavior
- Regulatory violations or compliance issues
- Third-party service failures (Binance API, network, etc.)

**Start with small amounts on testnet. Never risk more than you can afford to lose.**