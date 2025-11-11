# System Design Document

**Project:** Statistical Arbitrage Trading Bot (Binance)  
**Version:** 1.0  
**Last Updated:** 2025-01-11  
**Status:** Initial Design

---

## Table of Contents

1. [Architecture Overview](#architecture-overview)
2. [System Components](#system-components)
3. [Data Flow](#data-flow)
4. [State Management](#state-management)
5. [Technology Stack](#technology-stack)
6. [Component Interfaces](#component-interfaces)
7. [Error Handling & Recovery](#error-handling--recovery)
8. [Security Considerations](#security-considerations)
9. [Performance & Scalability](#performance--scalability)
10. [Risks & Mitigations](#risks--mitigations)

---

## 1. Architecture Overview

### High-Level Architecture

The system follows an **event-driven, layered architecture** with clear separation of concerns:

```
┌─────────────────────────────────────────────────────────────────┐
│                     EXCHANGE LAYER                               │
│  ┌──────────────────┐          ┌──────────────────┐            │
│  │  Binance Futures │          │   Binance Spot   │            │
│  │   WebSocket/REST │          │  WebSocket/REST  │            │
│  └────────┬─────────┘          └────────┬─────────┘            │
└───────────┼─────────────────────────────┼──────────────────────┘
            │                             │
┌───────────┼─────────────────────────────┼──────────────────────┐
│           ▼                             ▼                       │
│  ┌─────────────────┐          ┌─────────────────┐              │
│  │ Future Market   │          │  Spot Market    │              │
│  │   Collector     │          │   Collector     │              │
│  └────────┬────────┘          └────────┬────────┘              │
│  MARKET   │                            │                        │
│  DATA     │         Redis Streams      │                        │
│  LAYER    └────────────┬───────────────┘                        │
│  (Stateless)           │                                        │
└────────────────────────┼─────────────────────────────────────────┘
                         ▼
┌─────────────────────────────────────────────────────────────────┐
│  STRATEGY LAYER (Stateless)                                     │
│  ┌──────────────────────────────────────────────────────────┐  │
│  │  Strategy 1: Pair Arbitrage (Futures)                     │  │
│  │  - Spread calculation                                     │  │
│  │  - Z-score analysis                                       │  │
│  │  - Signal generation: OPEN_PAIR / CLOSE_PAIR             │  │
│  └────────────────────────┬─────────────────────────────────┘  │
│  ┌──────────────────────────────────────────────────────────┐  │
│  │  Strategy 2: [Future Strategy]                           │  │
│  └────────────────────────┬─────────────────────────────────┘  │
└─────────────────────────────┼───────────────────────────────────┘
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│  SIGNAL VALIDATOR (Stateful)                                    │
│  ┌──────────────────────────────────────────────────────────┐  │
│  │  - Query Position Manager for active positions          │  │
│  │  - Check business rules (max pairs, capital limits)     │  │
│  │  - Validate correlation requirements                    │  │
│  │  - Enforce cooldown periods                             │  │
│  │  - Emit: VALIDATED_SIGNAL or REJECTION                  │  │
│  └────────────────────────┬─────────────────────────────────┘  │
└─────────────────────────────┼───────────────────────────────────┘
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│  EXECUTION ENGINE (Stateless)                                   │
│  ┌──────────────────────────────────────────────────────────┐  │
│  │  - Translate signals → exchange orders                   │  │
│  │  - Atomic multi-leg execution (both sides of pair)      │  │
│  │  - Order lifecycle management (retries, partial fills)  │  │
│  │  - Rollback on failure (cancel unfilled legs)           │  │
│  │  - Emit: EXECUTION_RESULT (success/failure)             │  │
│  └────────────────────────┬─────────────────────────────────┘  │
└─────────────────────────────┼───────────────────────────────────┘
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│  POSITION MANAGER (Stateful - Source of Truth)                  │
│  ┌──────────────────────────────────────────────────────────┐  │
│  │  - Listen to execution results                           │  │
│  │  - Persist positions to database                         │  │
│  │  - Maintain in-memory cache of active positions         │  │
│  │  - Track P&L, entry prices, quantities                  │  │
│  │  - Provide query interface for Signal Validator         │  │
│  └────────────────────────┬─────────────────────────────────┘  │
│                            │                                    │
│  ┌────────────────────────┴─────────────────────────────────┐  │
│  │  RISK MANAGER (Co-located)                               │  │
│  │  - Monitor drawdown, stop-loss conditions               │  │
│  │  - Check position concentration                         │  │
│  │  - Emit FORCE_CLOSE signals on breach                   │  │
│  └──────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────┘
```

### Key Architectural Principles

1. **Separation of Stateful and Stateless Components**
   - Stateless: Market collectors, strategies, execution engine (horizontally scalable)
   - Stateful: Signal validator, position manager (single source of truth)

2. **Event-Driven Communication via Redis Streams**
   - Enables audit trails, replay for backtesting
   - Decouples components (independent deployment/scaling)
   - Consumer groups for load balancing

3. **Single Responsibility Per Layer**
   - Each component has one primary concern
   - Clear boundaries prevent feature creep
   - Easier testing and debugging

4. **Fail-Safe Design**
   - Atomic operations for multi-leg orders
   - Rollback mechanisms for partial failures
   - Circuit breakers for exchange connectivity

---

## 2. System Components

### 2.1 Market Data Layer (Stateless)

#### **FutureClient**
**Responsibility:** Interface to Binance Futures WebSocket and REST APIs

**Key Methods:**
- `watch_ticker(symbols: List[str])` → Stream price updates
- `place_order(order: OrderRequest)` → Submit futures order
- `cancel_order(order_id: str)` → Cancel order
- `get_position(symbol: str)` → Query current position
- `set_leverage(symbol: str, leverage: int)` → Configure leverage
- `set_margin_mode(symbol: str, mode: str)` → ISOLATED/CROSSED

**Implementation:**
- Uses Binance Connector SDK (`binance-connector-python`)
- Maintains WebSocket connection pool
- Handles reconnection with exponential backoff
- Rate limiting per exchange rules

#### **SpotClient**
**Responsibility:** Interface to Binance Spot API (future use, hedge legs)

**Key Methods:**
- `watch_ticker(symbols: List[str])`
- `place_order(order: OrderRequest)`
- `get_balance(asset: str)`

#### **MarketCollector**
**Responsibility:** Subscribe to exchange feeds, normalize data, publish to Redis

**Configuration:**
```yaml
collectors:
  futures_collector:
    client: "futures"
    symbols: ["BTCUSDT", "ETHUSDT"]
    stream_name: "market:futures:tickers"
    update_interval_ms: 100
```

**Data Flow:**
1. Subscribe to exchange WebSocket
2. Receive ticker updates: `{ symbol, bid, ask, last, volume, timestamp }`
3. Normalize format
4. Publish to Redis Stream with `XADD`

**Redis Message Schema:**
```json
{
  "symbol": "BTCUSDT",
  "bid": 43250.5,
  "ask": 43251.0,
  "last": 43250.75,
  "volume": 123.45,
  "timestamp": 1705001234567,
  "source": "binance_futures"
}
```

---

### 2.2 Strategy Layer (Stateless)

#### **BaseStrategy (Abstract)**
**Interface:**
```python
class BaseStrategy(ABC):
    @abstractmethod
    async def on_market_data(self, data: MarketData) -> Optional[Signal]:
        """Process market data and generate signal if conditions met."""
        pass
    
    @abstractmethod
    def get_required_symbols(self) -> List[str]:
        """Return list of symbols this strategy needs."""
        pass
```

#### **PairArbitrageStrategy**
**Responsibility:** Detect mean-reversion opportunities in correlated pairs

**Algorithm:**
1. Calculate spread: `spread = price_A - hedge_ratio * price_B`
2. Compute z-score: `z = (spread - mean) / std`
3. Entry signal: `|z| > entry_threshold` (e.g., 2.0)
4. Exit signal: `|z| < exit_threshold` (e.g., 0.5)

**Configuration:**
```yaml
strategies:
  pair_arbitrage_btc_eth:
    type: "PairArbitrageStrategy"
    symbol_long: "BTCUSDT"
    symbol_short: "ETHUSDT"
    lookback_period: 50  # bars for mean/std calculation
    entry_z_score: 2.5
    exit_z_score: 0.5
    min_correlation: 0.85
    position_size_usd: 10000
```

**Signal Output:**
```python
@dataclass
class Signal:
    strategy_id: str
    signal_type: Literal["OPEN_PAIR", "CLOSE_PAIR"]
    symbol_long: str
    symbol_short: str
    target_size_usd: float
    hedge_ratio: float
    confidence: float  # 0-1 score
    metadata: Dict[str, Any]  # z_score, spread, etc.
    timestamp: int
```

**Signal Published to Redis Stream:** `signals:pair_arbitrage`

---

### 2.3 Signal Validator (Stateful)

**Responsibility:** Pre-execution validation of strategy signals

**Why Separate from Position Manager?**
- **Single Responsibility:** Validation logic != position tracking
- **Different Update Patterns:** Validator is hot-path (every signal), PM updates on fills
- **Easier Testing:** Mock Position Manager queries without DB dependencies

**Validation Rules:**
1. **Max Active Pairs:** Reject if `active_pairs >= max_pairs` (default: 1 for v1)
2. **Capital Limits:** Check `total_exposure < max_capital_allocation`
3. **Cooldown Period:** Reject if last close of same pair < `cooldown_seconds`
4. **Correlation Check:** Query recent correlation, reject if < `min_correlation`
5. **Risk Limits:** Check portfolio-level risk metrics from Position Manager

**Data Dependencies:**
- Queries Position Manager: `get_active_positions()`, `get_position_by_symbol()`
- Queries Risk Manager: `check_drawdown()`, `check_concentration()`

**Output:**
- `VALIDATED_SIGNAL` → Forward to Execution Engine
- `REJECTION` → Log reason, emit to monitoring stream

**Redis Streams:**
- Consumes: `signals:pair_arbitrage`
- Produces: `validated_signals:pair_arbitrage` or `rejections`

---

### 2.4 Execution Engine (Stateless)

**Responsibility:** Translate validated signals into exchange orders with atomic guarantees

**Key Features:**

1. **Atomic Multi-Leg Execution:**
   ```python
   async def execute_pair_signal(signal: ValidatedSignal) -> ExecutionResult:
       # Calculate order sizes
       long_qty = calculate_quantity(signal.symbol_long, signal.size_usd)
       short_qty = calculate_quantity(signal.symbol_short, signal.size_usd * signal.hedge_ratio)
       
       # Place orders concurrently
       long_order, short_order = await asyncio.gather(
           place_order(symbol=signal.symbol_long, side="BUY", qty=long_qty),
           place_order(symbol=signal.symbol_short, side="SELL", qty=short_qty)
       )
       
       # Check both filled
       if not (long_order.filled and short_order.filled):
           await rollback(long_order, short_order)
           return ExecutionResult(success=False, error="Partial fill rollback")
       
       return ExecutionResult(success=True, orders=[long_order, short_order])
   ```

2. **Order Lifecycle Management:**
   - Retry failed orders (up to `max_retries`)
   - Poll order status until filled/cancelled/timeout
   - Handle partial fills (cancel remaining, or fill at market if slippage acceptable)

3. **Rollback on Failure:**
   - If one leg fills and other fails → cancel filled leg or reverse trade
   - Emit ROLLBACK event to Position Manager

4. **Order Types:**
   - Default: Limit orders (better price control)
   - Optional: Market orders (faster fill, more slippage)
   - Post-only orders for maker rebates

**Configuration:**
```python
class ExecutionConfig:
    order_timeout_seconds: int = 30
    max_retries: int = 3
    poll_interval_ms: int = 100
    use_market_orders: bool = False
    slippage_tolerance_bps: int = 10  # 0.1%
    latency_target_ms: float = 500
```

**Redis Streams:**
- Consumes: `validated_signals:pair_arbitrage`
- Produces: `execution_results`

---

### 2.5 Position Manager (Stateful)

**Responsibility:** Single source of truth for all open positions

**State Storage:**
- **Primary:** PostgreSQL (ACID guarantees, complex queries)
- **Cache:** Redis (fast lookups for Signal Validator)

**Schema (PostgreSQL):**
```sql
CREATE TABLE positions (
    position_id UUID PRIMARY KEY,
    strategy_id VARCHAR(50) NOT NULL,
    symbol_long VARCHAR(20) NOT NULL,
    symbol_short VARCHAR(20) NOT NULL,
    entry_time TIMESTAMP NOT NULL,
    close_time TIMESTAMP,
    status VARCHAR(20) NOT NULL,  -- OPEN, CLOSED, FAILED
    
    -- Entry details
    entry_price_long DECIMAL(18, 8),
    entry_price_short DECIMAL(18, 8),
    quantity_long DECIMAL(18, 8),
    quantity_short DECIMAL(18, 8),
    hedge_ratio DECIMAL(10, 6),
    
    -- Exit details
    exit_price_long DECIMAL(18, 8),
    exit_price_short DECIMAL(18, 8),
    
    -- P&L
    realized_pnl_usd DECIMAL(18, 2),
    unrealized_pnl_usd DECIMAL(18, 2),
    
    -- Metadata
    metadata JSONB,
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX idx_positions_status ON positions(status);
CREATE INDEX idx_positions_strategy ON positions(strategy_id, status);
```

**Key Operations:**

1. **On Execution Success:**
   ```python
   async def on_execution_result(result: ExecutionResult):
       if result.success:
           position = Position(
               strategy_id=result.strategy_id,
               symbol_long=result.orders[0].symbol,
               entry_price_long=result.orders[0].avg_price,
               # ... populate from result
               status="OPEN"
           )
           await db.insert(position)
           await redis.hset(f"position:{position.id}", position.to_dict())
   ```

2. **Query Interface for Signal Validator:**
   ```python
   async def get_active_positions(strategy_id: str) -> List[Position]:
       # Check Redis cache first
       cached = await redis.smembers(f"active_positions:{strategy_id}")
       if cached:
           return [await redis.hgetall(f"position:{pid}") for pid in cached]
       
       # Fallback to DB
       positions = await db.query(
           "SELECT * FROM positions WHERE strategy_id = $1 AND status = 'OPEN'",
           strategy_id
       )
       # Warm cache
       await self._cache_positions(positions)
       return positions
   ```

3. **P&L Calculation:**
   - **Realized P&L:** Calculated on position close
   - **Unrealized P&L:** Updated periodically from market data
   - Stored in `positions` table, aggregated for reporting

**Risk Manager (Co-located):**

**Responsibility:** Monitor positions for risk breaches, emit force-close signals

**Checks (runs every 1 second):**
1. **Per-Position Stop Loss:**
   ```python
   if position.unrealized_pnl_usd < -position.size_usd * stop_loss_pct:
       emit_signal(Signal(type="FORCE_CLOSE", position_id=position.id))
   ```

2. **Portfolio Drawdown:**
   ```python
   total_pnl = sum(p.unrealized_pnl for p in active_positions)
   if total_pnl < -max_drawdown_usd:
       emit_signal(Signal(type="CLOSE_ALL"))
   ```

3. **Position Concentration:**
   - Check if any single pair > 50% of total capital
   - Reject new positions if breached

**Configuration:**
```yaml
risk_manager:
  stop_loss_pct: 0.05  # 5% per position
  max_drawdown_usd: 5000
  max_position_concentration: 0.5
  check_interval_seconds: 1
```

---

## 3. Data Flow

### 3.1 Normal Trading Flow

```
1. Market Data Ingestion
   Binance WebSocket → MarketCollector → Redis Stream (market:futures:tickers)

2. Signal Generation
   Strategy (consumes market data) → Calculate spread/z-score → Emit Signal → Redis Stream (signals:pair_arbitrage)

3. Signal Validation
   SignalValidator (consumes signals) → Query PositionManager → Check rules → Emit ValidatedSignal → Redis Stream (validated_signals)

4. Order Execution
   ExecutionEngine (consumes validated signals) → Place orders → Wait for fills → Emit ExecutionResult → Redis Stream (execution_results)

5. Position Tracking
   PositionManager (consumes execution results) → Update DB → Update Redis cache → Emit PositionUpdate

6. Risk Monitoring (Continuous Loop)
   RiskManager → Query active positions → Check P&L/drawdown → Emit FORCE_CLOSE if breach
```

### 3.2 Error Flow: Partial Fill Rollback

```
1. ExecutionEngine places BUY order for BTCUSDT (fills)
2. ExecutionEngine places SELL order for ETHUSDT (fails due to insufficient margin)
3. ExecutionEngine detects failure → Initiates rollback:
   - Cancels any pending orders
   - Places reverse order: SELL BTCUSDT (undo the filled leg)
4. Emit ExecutionResult(success=False, error="Rollback completed")
5. PositionManager logs failed execution attempt (no position created)
6. SignalValidator may have cooldown before retry
```

### 3.3 Risk-Triggered Close

```
1. RiskManager detects position P&L < -5% stop loss
2. Emit Signal(type="FORCE_CLOSE", position_id=123)
3. Signal bypasses normal validation (high priority)
4. ExecutionEngine closes position (market orders for speed)
5. PositionManager updates position status to CLOSED, records realized P&L
```

---

## 4. State Management

### 4.1 Stateful Components

| Component | State Type | Storage | Cache | Recovery Strategy |
|-----------|-----------|---------|-------|-------------------|
| **Signal Validator** | Active positions, cooldowns | In-memory (query PM) | N/A | Query Position Manager on startup |
| **Position Manager** | Open/closed positions, P&L | PostgreSQL | Redis (active positions) | Load from DB on startup |
| **Risk Manager** | Portfolio metrics | Computed from PM | N/A | Recompute from Position Manager |

### 4.2 Consistency Guarantees

1. **Position State:**
   - PostgreSQL is source of truth (ACID)
   - Redis cache is eventually consistent (1-second lag acceptable)
   - On cache miss → fallback to DB, warm cache

2. **Order Execution:**
   - Use database transactions for position creation
   - Idempotent execution results (deduplicate by `client_order_id`)

3. **Signal Processing:**
   - Redis Streams consumer groups ensure at-least-once delivery
   - Idempotency keys prevent duplicate signal processing

---

## 5. Technology Stack

### Core Technologies

| Component | Technology | Rationale |
|-----------|-----------|-----------|
| **Language** | Python 3.11+ | Rich ecosystem (asyncio, binance SDK), team familiarity |
| **Message Broker** | Redis Streams | Low latency, built-in persistence, consumer groups |
| **Database** | PostgreSQL 15 | ACID, complex queries, proven reliability |
| **Cache** | Redis | Sub-ms latency for position lookups |
| **Exchange Client** | Binance Connector SDK | Official Binance SDK, native support for futures/spot, WebSocket support |
| **Web Framework** | FastAPI | Async, monitoring endpoints, OpenAPI docs |
| **Task Scheduler** | APScheduler | In-process scheduling for risk checks |
| **Testing** | pytest + pytest-asyncio | Async test support, rich plugin ecosystem |
| **Monitoring** | Prometheus + Grafana | Industry standard, rich visualization |
| **Logging** | structlog | JSON logs, context preservation |

### External Services

- **Binance Futures API** (primary exchange)
- **Binance Spot API** (future use)
- **Telegram Bot API** (alerts, optional)

### Infrastructure (Deployment)

- **Container Runtime:** Docker
- **Orchestration:** Docker Compose (initial), Kubernetes (production scale)
- **CI/CD:** GitHub Actions
- **Secrets:** AWS Secrets Manager or HashiCorp Vault

---

## 6. Component Interfaces

### 6.1 Redis Stream Message Schemas

#### Market Data Stream: `market:futures:tickers`
```json
{
  "symbol": "BTCUSDT",
  "bid": 43250.5,
  "ask": 43251.0,
  "last": 43250.75,
  "volume": 123.45,
  "timestamp": 1705001234567,
  "source": "binance_futures"
}
```

#### Strategy Signal Stream: `signals:pair_arbitrage`
```json
{
  "signal_id": "uuid-v4",
  "strategy_id": "pair_arbitrage_btc_eth",
  "signal_type": "OPEN_PAIR",
  "symbol_long": "BTCUSDT",
  "symbol_short": "ETHUSDT",
  "target_size_usd": 10000.0,
  "hedge_ratio": 15.2,
  "confidence": 0.85,
  "metadata": {
    "z_score": 2.7,
    "spread": 125.3,
    "correlation": 0.92
  },
  "timestamp": 1705001234567
}
```

#### Validated Signal Stream: `validated_signals:pair_arbitrage`
```json
{
  "validated_signal_id": "uuid-v4",
  "original_signal_id": "uuid-v4",
  "validation_timestamp": 1705001234600,
  "validator_checks_passed": ["max_pairs", "capital_limit", "correlation"],
  ...signal fields...
}
```

#### Execution Result Stream: `execution_results`
```json
{
  "execution_id": "uuid-v4",
  "signal_id": "uuid-v4",
  "success": true,
  "orders": [
    {
      "symbol": "BTCUSDT",
      "side": "BUY",
      "order_id": "binance_order_123",
      "avg_price": 43251.0,
      "filled_qty": 0.231,
      "commission": 0.00023,
      "latency_ms": 450
    },
    {
      "symbol": "ETHUSDT",
      "side": "SELL",
      "order_id": "binance_order_124",
      "avg_price": 2845.5,
      "filled_qty": 3.51,
      "commission": 0.0035,
      "latency_ms": 480
    }
  ],
  "total_latency_ms": 480,
  "timestamp": 1705001235080
}
```

### 6.2 Python Interfaces

#### BaseStrategy Protocol
```python
from typing import Protocol, List, Optional
from dataclasses import dataclass

class BaseStrategy(Protocol):
    async def on_market_data(self, data: MarketData) -> Optional[Signal]:
        """Process market update, return signal if conditions met."""
        ...
    
    def get_required_symbols(self) -> List[str]:
        """Return symbols this strategy needs to subscribe to."""
        ...
    
    async def initialize(self) -> None:
        """One-time setup (load historical data, etc.)."""
        ...
```

#### PositionManager Interface
```python
class IPositionManager(Protocol):
    async def get_active_positions(self, strategy_id: str) -> List[Position]:
        """Query all open positions for a strategy."""
        ...
    
    async def create_position(self, execution_result: ExecutionResult) -> Position:
        """Create new position from successful execution."""
        ...
    
    async def close_position(self, position_id: str, execution_result: ExecutionResult) -> None:
        """Mark position as closed, calculate realized P&L."""
        ...
    
    async def update_unrealized_pnl(self, position_id: str, current_prices: Dict[str, float]) -> None:
        """Update unrealized P&L based on current market prices."""
        ...
```

---

## 7. Error Handling & Recovery

### 7.1 Exchange Connectivity Errors

**Problem:** WebSocket disconnection, API rate limits, 429 errors

**Mitigation:**
- Exponential backoff reconnection (1s, 2s, 4s, ..., max 60s)
- Circuit breaker pattern: stop trading if connection unstable (3 failures in 5 min)
- Fallback to REST API if WebSocket fails
- Queue pending orders, retry after reconnection

### 7.2 Partial Order Fills

**Problem:** One leg of pair fills, other leg fails

**Mitigation:**
- Rollback mechanism: reverse filled leg immediately
- Emit `ExecutionResult(success=False, rollback=True)`
- Log rollback events for post-mortem analysis
- Alert operator if rollback fails (manual intervention needed)

### 7.3 Database Failures

**Problem:** PostgreSQL connection lost, position state uncertain

**Mitigation:**
- Use connection pool with health checks
- Retry transient errors (connection timeout, deadlock)
- **Critical:** Stop trading if DB unavailable for >30 seconds
- On recovery: reconcile Redis cache with DB (DB is source of truth)

### 7.4 Redis Stream Lag

**Problem:** Consumer group falls behind, signals delayed

**Mitigation:**
- Monitor consumer lag with `XPENDING`
- Alert if lag > 10 seconds
- Scale consumers horizontally (multiple processes in consumer group)
- Set max stream length (trim old messages after 1 hour)

### 7.5 Strategy Logic Bugs

**Problem:** Strategy emits invalid signals (e.g., NaN z-score)

**Mitigation:**
- Input validation in Signal Validator (reject malformed signals)
- Schema validation with Pydantic models
- Comprehensive unit tests with edge cases
- Dry-run mode: log signals without executing

---

## 8. Security Considerations

### 8.1 API Key Management

- **Storage:** AWS Secrets Manager (production), `.env` file (local dev)
- **Rotation:** Auto-rotate every 90 days
- **Permissions:** Read-only keys for market data, trade-enabled keys for execution
- **Scope:** Use IP whitelist on Binance API keys

### 8.2 Order Validation

- **Pre-Trade Checks:**
  - Max order size (prevent fat-finger errors)
  - Min notional value (exchange requirement)
  - Symbol validation (prevent typo trades)

### 8.3 Logging & Audit

- **Sensitive Data:** Never log API keys, full order details in plain text
- **Audit Trail:** All signals, validations, executions logged to append-only storage
- **Compliance:** Retain logs for 7 years (regulatory requirement)

---

## 9. Performance & Scalability

### 9.1 Latency Targets

| Component | Target Latency (p99) | Measurement |
|-----------|---------------------|-------------|
| Market data ingestion | < 50ms | WebSocket → Redis publish |
| Strategy signal generation | < 100ms | Market update → Signal emit |
| Signal validation | < 50ms | Query PM + rule checks |
| Order execution | < 500ms | Signal → Both legs filled |
| End-to-End (market update → position open) | < 1000ms | Full pipeline |

### 9.2 Throughput Requirements

- **Market Data:** 100 updates/sec (multiple symbols)
- **Signal Generation:** 1-10 signals/min (pair arbitrage is low frequency)
- **Order Execution:** 1 order/sec (rate limited by exchange)

### 9.3 Scalability Plan

**Horizontal Scaling (Stateless Components):**
- Market Collectors: Run multiple instances for different symbol groups
- Strategies: Deploy per-strategy instances (CPU-bound calculations)
- Execution Engine: Single instance initially (order sequencing), scale with sharding later

**Vertical Scaling (Stateful Components):**
- Position Manager: Single instance (DB handles concurrency)
- PostgreSQL: Read replicas for queries, primary for writes

**Bottleneck Analysis:**
- **Initial Bottleneck:** Strategy computation (z-score, correlation)
- **Mitigation:** Pre-compute rolling statistics, cache historical data in Redis

---

## 10. Risks & Mitigations

### 10.1 Technical Risks

| Risk | Impact | Probability | Mitigation |
|------|--------|-------------|------------|
| Exchange API downtime | Cannot trade | Medium | Multi-exchange support (future), stop-loss orders on exchange |
| Partial fills creating imbalance | Directional exposure | Medium | Atomic rollback, post-trade reconciliation |
| Strategy logic bug (bad signals) | Capital loss | Low | Extensive backtesting, dry-run mode, max loss limits |
| Database corruption | Position state loss | Low | Daily backups, write-ahead logging, ACID guarantees |

### 10.2 Market Risks

| Risk | Impact | Probability | Mitigation |
|------|--------|-------------|------------|
| Correlation breakdown | Strategy fails | Medium | Real-time correlation monitoring, auto-pause if < threshold |
| Flash crash | Stop-loss triggered | Low | Wide stop-loss bands, position size limits |
| Liquidity crunch | Cannot exit position | Low | Monitor order book depth, limit position size |

### 10.3 Operational Risks

| Risk | Impact | Probability | Mitigation |
|------|--------|-------------|------------|
| Config error (wrong leverage) | Over-leverage | Medium | Config validation, staging environment testing |
| Accidental multiple deployments | Duplicate trades | Low | Deployment locks, health check endpoints |
| Key personnel unavailable | Cannot respond to issues | Low | Runbook documentation, automated alerts |

---

## 11. Open Questions & Future Work

### Open Questions (Need Resolution Before Implementation)

1. **Database Choice Confirmation:**
   - PostgreSQL for Position Manager? Or MongoDB for flexibility?
   - **Decision Needed:** Confirm schema stability requirements

2. **Backtesting Integration:**
   - Should we design for historical replay from day 1?
   - **Decision Needed:** Clarify if backtesting is v1 requirement

3. **Multi-Exchange Support:**
   - Design for single exchange initially, or abstract from start?
   - **Decision Needed:** Future roadmap for exchange diversity

### Future Enhancements (Post-V1)

1. **Advanced Strategies:**
   - Statistical arbitrage across 3+ assets
   - Machine learning-based signal generation
   - Options spread strategies

2. **Performance Optimizations:**
   - In-memory OLAP database for real-time analytics (ClickHouse)
   - GPU-accelerated strategy calculations
   - Co-location with exchange servers

3. **Risk Management:**
   - Value-at-Risk (VaR) calculations
   - Stress testing framework
   - Dynamic position sizing based on volatility

4. **Operational:**
   - Web dashboard for monitoring (React + WebSocket)
   - Telegram bot for mobile alerts
   - Automated reporting (daily P&L, Sharpe ratio)

---

## Document History

| Version | Date | Author | Changes |
|---------|------|--------|---------|
| 1.0 | 2025-01-11 | GitHub Copilot | Initial design document |

---

**Next Steps:**
1. Review and approve this design document
2. Create `scope.md` to define business objectives and success metrics
3. Create `tracker.md` with initial task breakdown
4. Set up development environment (Docker Compose, Redis, PostgreSQL)
5. Implement `FutureClient` + `MarketCollector` (data ingestion foundation)