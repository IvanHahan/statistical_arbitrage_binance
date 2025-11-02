# Statistical Arbitrage Binance Trading System

An automated statistical arbitrage trading system for cryptocurrency markets on Binance. The system identifies and exploits price inefficiencies through quantitative analysis and algorithmic execution.

## Features

- **Real-time Market Data**: WebSocket-based data collection from Binance
- **Statistical Arbitrage**: Pairs trading and mean reversion strategies  
- **Risk Management**: Position sizing, stop-loss, and portfolio limits
- **Backtesting Framework**: Historical strategy validation
- **Automated Execution**: Order management with proper risk controls
- **Performance Monitoring**: Comprehensive metrics and alerting
- **Event-Driven Architecture**: Scalable and fault-tolerant design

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
├── collectors/     # Market data collection
├── strategies/     # Trading strategies
├── risk/          # Risk management
├── execution/     # Order management
├── data/          # Data models and storage
├── monitoring/    # System monitoring
├── backtest/      # Backtesting framework
└── utils/         # Shared utilities

tests/             # Test files mirror src structure
config/            # Configuration files
scripts/           # Utility scripts
docs/              # Documentation
```

### Running Tests

```bash
pytest tests/ -v --cov=src --cov-report=html
```

### Code Quality

```bash
# Linting
flake8 src tests

# Type checking  
mypy src

# Formatting
black src tests
```

## Trading Strategies

### Pairs Trading

Statistical arbitrage between correlated cryptocurrency pairs (e.g., BTC/ETH) using:

- Cointegration analysis for pair selection
- Z-score based entry/exit signals
- Mean reversion assumption
- Risk-adjusted position sizing

### Configuration Example

```yaml
trading:
  pairs_trading_lookback: 50
  zscore_entry: 2.0
  zscore_exit: 0.5
  symbols:
    - "BTCUSDT"  
    - "ETHUSDT"
  pairs:
    - ["BTCUSDT", "ETHUSDT"]
```

## Risk Management

Comprehensive risk controls including:

- **Position Limits**: Maximum position size per trade and portfolio
- **Loss Limits**: Daily VaR, maximum drawdown, stop-loss levels
- **Circuit Breakers**: Emergency stops on excessive losses
- **Correlation Risk**: Limits on correlated position exposure

## Monitoring

System monitoring includes:

- **Performance Metrics**: Sharpe ratio, drawdown, win rate
- **Risk Metrics**: VaR, portfolio exposure, correlation risk
- **System Health**: API connectivity, database status, latency
- **Alerting**: Critical alerts for system failures and risk violations

Access monitoring dashboards:
- Prometheus: http://localhost:9090
- Grafana: http://localhost:3000 (admin/admin)

## Security

- **API Keys**: Never commit secrets; use environment variables
- **Network Security**: All external API calls use HTTPS
- **Data Privacy**: No sensitive data in logs or monitoring  
- **Access Control**: Database and Redis authentication required

## License

This project is for educational and research purposes only. Use at your own risk.

## Disclaimer

Trading cryptocurrencies involves substantial risk of loss. This software is provided as-is without warranty. The developers are not responsible for any financial losses incurred through use of this system.