# System Design Document

**Project:** Statistical Arbitrage Trading Bot (Binance)  
**Version:** 2.0  
**Last Updated:** 2025-11-21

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



### Execution Engine (Stateless)
Single unified engine configurable by client type (Futures/Spot).
- Client-agnostic abstraction over BinanceClient
- Validates configuration based on market type (futures requires leverage/margin_mode, spot forbids them)
- Atomic multi-leg execution with concurrent leg processing
- Automatic rollback on any leg failure
- Retries with exponential backoff for transient failures
- Order lifecycle: polling with configurable timeout, partial fill handling

### Position Manager (Stateful)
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

## 4. State Management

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
| Cache | In-memory dict | Sub-microsecond cache for hot positions |
| Exchange | BinanceFuturesClient, BinanceSpotClient | Official APIs |
| Web | FastAPI | Async, health checks, monitoring endpoints |
| Testing | pytest + pytest-asyncio | Native async support |
| Monitoring | Prometheus + Grafana | Industry standard metrics & dashboards |

---

## 6. Key Interfaces

### Redis Streams

**Market Data** (`market:tickers`):
```json
{"symbol": "BTCUSDT", "bid": 43250.5, "ask": 43251.0, "last": 43250.75, "volume": 1234.5, "timestamp": 1705001234567}
```

**Signal** (`signals:pair_arbitrage`):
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

**Execution Result** (`execution:results`):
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

### Domain Models

Core data models defined in `src/domain.py` using Pydantic for validation and serialization:

- **Order:** Filled trading order (symbol, side, quantity, price, latency)
- **TradeLeg:** Single leg of multi-leg signal (symbol, side, quantity, price, hedge ratio)
- **Signal:** Trading signal with atomic multi-leg execution (id, strategy, signal_type, legs, confidence)
- **ExecutionResult:** Result of atomic multi-leg execution (success, orders, latency, error)
- **TickData:** Market tick data from WebSocket (symbol, bid/ask/last, volume, timestamp)
- **PositionLeg:** Individual leg of an open position (symbol, side, entry/exit prices, P&L)
- **Position:** Aggregated multi-leg position (legs, entry/exit timestamps, status, P&L)

**Key Design Decisions:**
- Pydantic validation on all models for type safety and serialization
- Millisecond timestamps (consistent with Binance API)
- Multi-leg atomicity enables complex strategies with atomic execution
- Concurrent leg execution (not sequential) for speed
- Position tracking separates expected, realized, and unrealized P&L
- Strategy referenced by name for loose coupling

---

## 7. Position & Risk Management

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

```
statistical_arbitrage_binance/
├── README.md, pyproject.toml, requirements.txt, Dockerfile, docker-compose.yml
├── config/                     # YAML configs (trading, database, backtest, risk, prometheus)
│   ├── backtest.yaml           # Backtest parameters
│   ├── trading.yaml            # Trading configuration
│   ├── database.yaml           # DB connection settings
│   ├── risk.yaml               # Risk thresholds
│   ├── prometheus.yml          # Metrics config
│   └── grafana/                # Dashboards & provisioning
├── alembic/                    # Database migrations
├── docs/                       # Documentation
├── logs/                       # Application logs
├── scripts/                    # Helper scripts (DB init, backtesting)
├── src/
│   ├── main.py                 # FastAPI entry point & Runner
│   ├── domain.py               # Domain models (Signal, Position, Order, TickData, etc.)
│   │
│   ├── market_collector/       # Stateless: WebSocket market data ingestion
│   │   ├── __init__.py
│   │   ├── collector.py        # Main collector with callback registration
│   │   ├── data_model.py       # TickData and CollectorMetrics
│   │   └── data_validator.py   # Anomaly detection
│   │
│   ├── strategies/             # Stateless: Signal generation
│   │   ├── base_strategy.py    # Abstract base strategy interface
│   │   ├── pair_strategy.py    # Pair arbitrage strategy implementation
│   │   ├── price_tracker.py    # EMA-smoothed price tracking
│   │   └── __init__.py         # Strategy factory
│   │
│   ├── execution.py            # Stateless: Atomic multi-leg order execution
│   │
│   ├── position_manager.py     # Stateful: Position tracking and P&L calculation
│   │
│   ├── infra/                  # External integrations
│   │   ├── __init__.py
│   │   ├── db.py               # PostgreSQL connection pool
│   │   ├── redis_client.py     # Redis connection & operations
│   │   ├── exchange/           # Exchange clients
│   │   │   ├── __init__.py
│   │   │   └── binance_*.py    # Binance Futures/Spot clients
│   │   └── __init__.py
│   │
│   ├── data_operations/        # Database CRUD operations
│   │   └── positions.py        # Position CRUD
│   │
│   ├── streams/                # Event bus abstraction
│   │   ├── publisher.py        # BasePublisher, RedisPublisher
│   │   ├── consumer.py         # BaseConsumer, RedisStreamConsumer
│   │   └── __init__.py
│   │
│   ├── monitoring/             # Observability
│   │   └── metrics.py          # Prometheus counter/histogram definitions
│   │
│   └── utils/                  # Utilities
│       ├── config.py           # Settings & YAML loading
│       ├── logging.py          # Async logging setup
│       ├── exceptions.py       # Custom exceptions
│       └── __init__.py
│
└── tests/
    ├── conftest.py             # Pytest fixtures (mocks, test data)
    ├── unit/                   # Unit tests
    │   ├── test_execution_engine.py
    │   ├── test_position_crud.py
    │   └── ...
    └── integration/            # Integration tests
        ├── test_binance_futures_client_integration.py
        ├── test_market_collector_integration.py
        └── ...
```

---

## 12. Module Responsibilities

| Module | Responsibility | Stateful? |
|--------|---------------|-----------|
| `main.py` | FastAPI app, Runner initialization, lifecycle | No |
| `domain.py` | Core domain models & data validation | No |
| `market_collector/` | WebSocket market data ingestion, normalization | No |
| `strategies/base_strategy.py` | Abstract strategy interface | No |
| `strategies/pair_strategy.py` | Pair arbitrage signal generation | No |
| `strategies/price_tracker.py` | EMA-smoothed price history & correlation | No |
| `execution.py` | Atomic multi-leg order execution with rollback | No |
| `position_manager.py` | Position lifecycle & P&L tracking | Yes |
| `infra/exchange/` | Exchange API abstraction (Binance) | No |
| `infra/db.py` | Database connection pooling | No |
| `infra/redis_client.py` | Redis connection & stream operations | No |
| `data_operations/positions.py` | Position CRUD operations | No |
| `streams/publisher.py` | Redis stream publishing abstraction | No |
| `streams/consumer.py` | Redis stream consuming abstraction | No |
| `monitoring/metrics.py` | Prometheus metrics definitions | No |
| `utils/config.py` | YAML config loading & Settings | No |
| `utils/logging.py` | Async logging setup | No |
| `utils/exceptions.py` | Custom exception classes | No |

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

## 14. Risks & Future Work

**Current Limitations:**
- Single exchange (Binance) - multi-exchange support would require adapter pattern
- Manual position closing - automated exit logic via strategies or external signals
- No advanced risk management - strategies should emit FORCE_CLOSE signals
- Backtest only via scripts - web UI for backtesting would improve dev workflow

**Future Enhancements:**
- Advanced strategies (ML-based signals, options spreads, high-frequency strategies)
- Multi-exchange support (abstracted exchange interface)
- Performance (async WebSocket multiplexing, database indexing optimization)
- Risk (dynamic position sizing, VaR calculations, portfolio-level hedging)
- Ops (web dashboard for monitoring, Telegram/email alerts, performance analytics)
