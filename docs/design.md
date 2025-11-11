# System Design Document

**Project:** Statistical Arbitrage Trading Bot (Binance)  
**Version:** 1.2  
**Last Updated:** 2025-11-11

---

## 1. Architecture Overview

Event-driven, layered architecture with Redis Streams messaging:

**Flow:** Exchange → Market Collector → Strategy → Signal Validator → Execution Engine → Position Manager  
**Monitoring:** Risk Manager (market-driven) queries Position Manager

**Principles:**
- Stateless (scalable): Collectors, strategies, execution engine
- Stateful (single instance): Validators, position/risk managers
- Event-driven via Redis Streams (audit, replay, decoupling)
- Fail-safe: Atomic multi-leg orders, rollback, circuit breakers

---

## 2. Components

### Market Data Collector (Stateless)
Configurable for any exchange client (Futures/Spot). Normalizes tickers → Redis Stream.
- 1 instance per market type, multiple symbols supported
- Output: `market:futures:tickers` or `market:spot:tickers`

### Strategy Layer (Stateless)

**PairArbitrageStrategy:**
- Spread = price_A - hedge_ratio × price_B
- Z-score = (spread - mean) / std
- Entry: |z| > threshold, Exit: |z| < threshold
- Output: `Signal(OPEN/CLOSE)` with multi-leg support → `signals:pair_arbitrage`

### Signal Validator (Stateful)
Pre-execution validation: max pairs, capital limits, cooldowns, correlation.
- Queries Position Manager for state
- Output: `VALIDATED_SIGNAL` or `REJECTION`

### Execution Engine (Stateless)
Client-agnostic order execution with atomic guarantees.
- Configurable for futures (leverage, margin mode) or spot
- Atomic multi-leg execution, rollback on partial fills
- Order lifecycle: retries, timeouts, partial fill handling

**Config:**
```python
ExecutionConfig(
    order_timeout_seconds=30,
    max_retries=3,
    leverage_ratio=3.0,  # None for spot
    margin_mode="ISOLATED"
)
```

### Position Manager (Stateful)
Single source of truth for positions.
- **Storage:** PostgreSQL (ACID), Redis cache (fast lookups)
- **Operations:** Create on execution success, close on exit, track P&L
- **Interface:** Query for active positions (Signal Validator, Risk Manager)

**Schema:**
```sql
CREATE TABLE positions (
    position_id UUID PRIMARY KEY,
    strategy_id VARCHAR(50),
    strategy_type VARCHAR(50),
    entry_time TIMESTAMP,
    close_time TIMESTAMP,
    status VARCHAR(20),  -- OPEN, CLOSED, FAILED
    total_realized_pnl DECIMAL(18,2),
    total_unrealized_pnl DECIMAL(18,2),
    metadata JSONB
);

CREATE TABLE position_legs (
    leg_id UUID PRIMARY KEY,
    position_id UUID REFERENCES positions(position_id),
    symbol VARCHAR(20),
    side VARCHAR(10),  -- LONG, SHORT
    entry_price DECIMAL(18,8),
    quantity DECIMAL(18,8),
    exit_price DECIMAL(18,8),
    realized_pnl DECIMAL(18,2),
    unrealized_pnl DECIMAL(18,2)
);
```

### Risk Manager (Stateful, Market-Driven)
Monitors positions via market data for risk breaches.
- **Consumes:** `market:*:tickers` (calculates unrealized P&L in real-time)
- **Queries:** Position Manager for active positions
- **Checks:** Stop loss, portfolio drawdown, consecutive losses, daily loss limits
- **Output:** `RiskSignal(FORCE_CLOSE, CLOSE_ALL, PAUSE_TRADING)` to `signals:risk_manager`

**Config:**
```yaml
risk_manager:
  stop_loss_pct: 0.05
  max_drawdown_usd: 5000
  max_daily_loss_usd: 2000
  consecutive_loss_limit: 3
```

---

## 3. Data Flow

**Normal Trading:**
1. Exchange → Collector → `market:*:tickers`
2. Strategy → Signal → `signals:*`
3. Validator → Queries PM → `validated_signals:*`
4. Execution → Places orders → `execution:results`
5. Position Manager → Updates DB/cache
6. Risk Manager → Queries PM → Calculates P&L → `FORCE_CLOSE` if breach

**Partial Fill Rollback:**
1. One leg fills, other fails → Engine reverses filled leg
2. Emits `ExecutionResult(success=False, rollback=True)`
3. No position created

---

## 4. State Management

| Component | State | Storage | Cache | Recovery |
|-----------|-------|---------|-------|----------|
| Signal Validator | Active positions, cooldowns | Query PM | N/A | Query PM on startup |
| Position Manager | Positions, P&L | PostgreSQL | Redis | Load from DB |
| Risk Manager | Unrealized P&L, drawdown | In-memory | N/A | Query PM + market data |

**Consistency:** PostgreSQL = source of truth (ACID), Redis = eventually consistent (1s lag OK)

---

## 5. Technology Stack

| Component | Technology | Rationale |
|-----------|-----------|-----------|
| Language | Python 3.11+ | Async, ecosystem |
| Messaging | Redis Streams | Low latency, persistence |
| Database | PostgreSQL 15 | ACID, complex queries |
| Cache | Redis | Sub-ms lookups |
| Exchange | Binance Connector SDK | Official SDK |
| Web | FastAPI | Async, monitoring |
| Testing | pytest + pytest-asyncio | Async support |
| Monitoring | Prometheus + Grafana | Industry standard |

---

## 6. Key Interfaces

### Redis Streams

**Market Data** (`market:futures:tickers`):
```json
{"symbol": "BTCUSDT", "bid": 43250.5, "ask": 43251.0, "last": 43250.75, "timestamp": 1705001234567, "source": "binance_futures"}
```

**Signal** (`signals:pair_arbitrage`):
```json
{
  "signal_id": "uuid",
  "strategy": {
    "strategy_id": "pair_btc_eth",
    "strategy_type": "pair_arbitrage",
    "parameters": {"entry_z_score": 2.5, "exit_z_score": 0.5}
  },
  "signal_type": "OPEN",
  "legs": [
    {"symbol": "BTCUSDT", "side": "BUY", "target_size_usd": 10000, "hedge_ratio": 1.0},
    {"symbol": "ETHUSDT", "side": "SELL", "target_size_usd": 10000, "hedge_ratio": 15.2}
  ],
  "confidence": 0.85,
  "metadata": {"z_score": 2.7},
  "timestamp": 1705001234567
}
```

**Execution Result** (`execution:results`):
```json
{
  "execution_id": "uuid",
  "signal_id": "uuid",
  "success": true,
  "orders": [
    {"leg_index": 0, "symbol": "BTCUSDT", "side": "BUY", "order_id": "123", "avg_price": 43251.0, "filled_qty": 0.231, "commission": 0.00023, "latency_ms": 450},
    {"leg_index": 1, "symbol": "ETHUSDT", "side": "SELL", "order_id": "124", "avg_price": 2845.5, "filled_qty": 3.51, "commission": 0.0035, "latency_ms": 480}
  ],
  "total_latency_ms": 480,
  "timestamp": 1705001235080
}
```

**Risk Signal** (`signals:risk_manager`):
```json
{
  "signal_id": "uuid",
  "signal_type": "FORCE_CLOSE",
  "position_id": "uuid",
  "reason": "stop_loss_breach",
  "metadata": {"unrealized_pnl": -523.45, "threshold": -500.0},
  "priority": "HIGH",
  "timestamp": 1705001234567
}
```

### Python Protocols

```python
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Literal
from datetime import datetime

@dataclass
class MarketData:
    symbol: str
    bid: float
    ask: float
    last: float
    volume: float
    timestamp: int
    source: str  # "binance_futures" or "binance_spot"

@dataclass
class StrategyMetadata:
    strategy_id: str
    strategy_type: str  # "pair_arbitrage", "momentum", "triangular"
    parameters: Dict[str, any] = field(default_factory=dict)

@dataclass
class TradeLeg:
    symbol: str
    side: Literal["BUY", "SELL"]
    target_size_usd: float
    hedge_ratio: Optional[float] = None
    expected_price: Optional[float] = None
    metadata: Dict[str, any] = field(default_factory=dict)

@dataclass
class Signal:
    signal_id: str
    strategy: StrategyMetadata
    signal_type: Literal["OPEN", "CLOSE", "FORCE_CLOSE", "REBALANCE"]
    legs: List[TradeLeg]
    confidence: float
    metadata: Dict[str, any] = field(default_factory=dict)
    timestamp: int = field(default_factory=lambda: int(time.time() * 1000))

@dataclass
class OrderInfo:
    leg_index: int
    symbol: str
    side: Literal["BUY", "SELL"]
    order_id: str
    avg_price: float
    filled_qty: float
    commission: float
    latency_ms: int

@dataclass
class ExecutionResult:
    execution_id: str
    signal_id: str
    success: bool
    orders: List[OrderInfo]
    total_latency_ms: int
    error: Optional[str] = None
    timestamp: int = field(default_factory=lambda: int(time.time() * 1000))

@dataclass
class PositionLeg:
    symbol: str
    side: Literal["LONG", "SHORT"]
    entry_price: float
    quantity: float
    exit_price: Optional[float] = None
    realized_pnl: Optional[float] = None
    unrealized_pnl: Optional[float] = None

@dataclass
class Position:
    position_id: str
    strategy: StrategyMetadata
    legs: List[PositionLeg]
    entry_time: datetime
    close_time: Optional[datetime] = None
    status: Literal["OPEN", "CLOSED", "FAILED"] = "OPEN"
    total_realized_pnl: Optional[float] = None
    total_unrealized_pnl: Optional[float] = None
    metadata: Dict[str, any] = field(default_factory=dict)

@dataclass
class RiskSignal:
    signal_id: str
    signal_type: Literal["FORCE_CLOSE", "CLOSE_ALL", "PAUSE_TRADING"]
    position_id: Optional[str]
    reason: str
    metadata: Dict[str, any] = field(default_factory=dict)
    priority: str = "HIGH"
    timestamp: int = field(default_factory=lambda: int(time.time() * 1000))

class BaseStrategy(Protocol):
    async def on_market_data(self, data: MarketData) -> Optional[Signal]: ...
    def get_required_symbols(self) -> List[str]: ...

class IPositionManager(Protocol):
    async def get_active_positions(self, strategy_id: str) -> List[Position]: ...
    async def create_position(self, execution_result: ExecutionResult) -> Position: ...
    async def close_position(self, position_id: str, execution_result: ExecutionResult) -> None: ...
```

---

## 7. Error Handling

| Error | Mitigation |
|-------|-----------|
| WebSocket disconnect | Exponential backoff, circuit breaker (3 failures/5min), REST fallback |
| Partial fills | Rollback filled leg, emit failure, alert on rollback failure |
| DB unavailable | Stop trading if >30s down, reconcile cache from DB on recovery |
| Redis lag | Monitor XPENDING, alert if >10s, scale consumers |
| Invalid signals | Schema validation (Pydantic), reject malformed, dry-run mode |

---

## 8. Security

- **API Keys:** AWS Secrets Manager (prod), .env (dev), 90-day rotation, IP whitelist
- **Validation:** Max order size, min notional, symbol validation
- **Logging:** Never log keys, append-only audit, 7-year retention

---

## 9. Performance

**Latency Targets (p99):**
- Market ingestion: <50ms | Signal gen: <100ms | Validation: <50ms | Execution: <500ms
- End-to-end: <1000ms

**Throughput:** 100 updates/sec (market), 1-10 signals/min, 1 order/sec

**Scaling:**
- Horizontal: Collectors, strategies (stateless)
- Vertical: Position Manager, PostgreSQL (read replicas)

---

## 10. Project Structure

```
statistical_arbitrage_binance/
├── README.md, pyproject.toml, requirements.txt, Dockerfile, docker-compose.yml, Makefile
├── alembic/                    # DB migrations
├── config/                     # YAML configs (database, trading, backtest, risk, prometheus)
│   └── grafana/                # Dashboards & provisioning
├── logs/, optimization_reports/
├── scripts/                    # init_db.sql, run_backtest.py, optimize_strategy.py
├── src/
│   ├── main.py                 # Entry point
│   ├── domain.py               # All domain models (Signal, Position, MarketData, etc.)
│   │
│   ├── collectors/             # Stateless: Market data ingestion
│   │   └── market_data.py      # Configurable collector (futures/spot)
│   │
│   ├── strategies/             # Stateless: Signal generation
│   │   ├── base.py
│   │   └── pairs_trading.py
│   │
│   ├── validators/             # Stateful: Pre-execution validation
│   │   └── signal_validator.py # Capital limits, max pairs, cooldowns
│   │
│   ├── execution/              # Stateless: Order placement
│   │   ├── base.py
│   │   └── futures.py
│   │
│   ├── managers/               # Stateful: State tracking
│   │   ├── position.py         # Position & P&L (DB + cache)
│   │   └── risk.py             # Market-driven risk monitoring
│   │
│   ├── infra/                  # External I/O & infrastructure
│   │   ├── binance_futures.py
│   │   ├── binance_spot.py
│   │   ├── database.py
│   │   └── redis.py
│   │
│   ├── streams/                # Event bus abstraction
│   │   ├── publisher.py
│   │   ├── consumer.py
│   │   └── topics.py           # Stream naming constants
│   │
│   ├── monitoring/
│   │   └── metrics.py          # Prometheus metrics
│   │
│   └── utils/
│       ├── config.py
│       ├── logging.py
│       └── exceptions.py
│
└── tests/
    ├── unit/, integration/     # Organized by module tested
    └── fixtures/               # Test data (market_data.json, signals.json)
```

### Docker Infrastructure

**Services:** App (FastAPI:8000), TimescaleDB (Postgres:5432), Redis (Streams:6379), Prometheus (Metrics:9090), Grafana (Dashboards:3000)

**Dependencies:** `timescaledb + redis (healthy)` → `app` → `prometheus` → `grafana`

**Volumes:** Persistent storage for all services, hot reload for `src/` in dev

---

## 11. Module Responsibilities

| Module | Responsibility | Stateful? |
|--------|---------------|-----------|
| `domain.py` | Core domain models & protocols | No |
| `collectors/` | Market data ingestion & normalization | No |
| `strategies/` | Signal generation | No |
| `validators/` | Pre-execution validation (max pairs, capital, cooldowns) | Yes |
| `execution/` | Order execution (client-agnostic, atomic) | No |
| `managers/position.py` | Position & P&L tracking (DB + cache) | Yes |
| `managers/risk.py` | Market-driven risk monitoring & breaches | Yes |
| `infra/` | External integrations (Binance, DB, Redis) | No |
| `streams/` | Redis Streams abstraction & topics | No |
| `monitoring/` | Metrics & observability | No |
| `utils/` | Config, logging, exceptions | No |

**Stream Naming:**
- `market:futures:tickers`, `market:spot:tickers`
- `signals:pairs_trading`, `signals:risk_manager`
- `signals:validated`, `execution:results`

---

## 12. Observability

**Prometheus Metrics:**
- Counters: `signals_generated_total`, `orders_executed_total`, `positions_opened_total`
- Histograms: `execution_latency_seconds`, `strategy_calculation_duration`
- Gauges: `active_positions`, `unrealized_pnl_usd`

**Grafana Dashboards:**
- Trading Overview (positions, P&L, win rate)
- System Performance (latency, throughput, errors)

---

## 13. Risks & Future Work

**Key Risks:**
- Exchange downtime → Multi-exchange support (future)
- Correlation breakdown → Real-time monitoring, auto-pause
- Config errors → Validation, staging tests

**Future Enhancements:**
- Advanced strategies (ML-based signals, options spreads)
- Performance (ClickHouse for analytics, GPU acceleration)
- Risk (VaR calculations, stress testing, dynamic sizing)
- Ops (Web dashboard, Telegram alerts, automated reporting)
