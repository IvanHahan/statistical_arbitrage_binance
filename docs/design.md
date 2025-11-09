# design.md

**Version:** 1.3  
**Last updated:** 2025-11-09  
**Status:** Living document — updated as architecture evolves; current through T-014 (Atomic Pairs Trading with Beta Integration & Time-Based Exit)  
**Authority:** Technical decisions source of truth; must align with `scope.md`

---

## Purpose

This document defines the technical architecture, design patterns, and implementation guidelines for the **Statistical Arbitrage Binance** trading system. It answers "how are we building this?" and serves as the reference for all code decisions during implementation and PR reviews.

---

## 1. Architecture Overview

### 1.1 System Context

- Automated statistical arbitrage trading system for cryptocurrency pairs on Binance
- Integrates with: Binance REST API, WebSocket streams, local database, monitoring systems
- Serves: Automated trading strategies, risk management, performance analytics
- Does not handle: Manual trading interfaces, multi-exchange operations, regulatory reporting

### 1.2 High-Level Architecture

Architecture style: Event-driven microservices with real-time data processing

Diagram:
```
┌─────────────────┐    ┌──────────────────┐    ┌─────────────────┐
│   Market Data   │    │   Strategy       │    │   Risk Manager  │
│   Collector     │───▶│   Engine         │───▶│                 │
└─────────────────┘    └──────────────────┘    └─────────────────┘
         │                       │                       │
         ▼                       ▼                       ▼
┌─────────────────┐    ┌──────────────────┐    ┌─────────────────┐
│   Database      │    │  Execution       │    │   Portfolio     │
│   (TimeSeries)  │    │   Engine         │────│   Manager       │
└─────────────────┘    └──────────────────┘    └─────────────────┘
         │                       │                       │
         │              ┌────────┴─────────┐            │
         │              ▼                  ▼            │
         │        ┌─────────────┐   ┌──────────────┐   │
         │        │active_pairs │   │Pair Tracking │   │
         │        │   Table     │   │(PairPosition)│   │
         │        └─────────────┘   └──────────────┘   │
         │                                               │
         └───────────────────────────────────────────────┘
                                 ▼
                    ┌──────────────────┐
                    │   Binance API    │
                    │   Interface      │
                    └──────────────────┘
```

**Pair Trading Lifecycle** (Entry → Exit):
```
PAIR_ENTRY Signal Generated (PairsStrategy)
    ├─ z_score < -2.0 OR z_score > 2.0 (entry threshold)
    ├─ Correlation > 0.7 (statistical significance)
    └─ No active pair exists (database check)
        ↓
RiskManager validates (no active pair, sufficient balance, position limits)
        ↓
ExecutionEngine._execute_pair_entry():
    ├─ Execute leg1 (BUY symbol1 or SELL symbol1) → wait for fill
    ├─ Execute leg2 (SELL symbol2 or BUY symbol2) → wait for fill
    ├─ If leg2 fails: _reverse_leg(leg1) immediately (atomic safety)
    ├─ Record to active_pairs table with beta value
    └─ Call PortfolioManager.record_pair_entry()
        ↓
Pair OPEN (tracked in database + PortfolioManager)
        ↓
PairsStrategy monitors for exit signals (3 possible triggers):
    1. Time-based: (current_time - entry_time) > max_holding_period (default 24h)
    2. Mean reversion: |z_score| < exit_threshold (0.5 default) 
    3. Stop-loss: Pair P&L drops below threshold (future enhancement)
    [Priority: Time-based → Mean reversion → Stop-loss]
        ↓
PAIR_EXIT Signal Generated (reuses same beta from active pair)
        ↓
ExecutionEngine._execute_pair_exit():
    ├─ Fetch active pair details + beta from database
    ├─ Create closing orders (reverse entry sides)
    ├─ Execute leg1_close + leg2_close
    ├─ Calculate realized P&L
    ├─ Update active_pairs status to CLOSED
    └─ Call PortfolioManager.record_pair_exit()
        ↓
Pair CLOSED (P&L recorded, available for analysis)
```

**Signal Flow** (Event-Driven):
```
Market Data Update (WebSocket)
        ↓
MarketDataCollector validates & stores
        ↓
Publish market_data:{symbol} event (Redis Streams)
        ↓
Strategy.on_tick() consumes price data
        ↓
Strategy.analyze() generates signal (BUY/SELL/HOLD with z-score, correlation)
        ↓
Publish market_data:signals event (Redis Streams)
        ↓
SignalConsumer consumes from Redis Stream (consumer group pattern)
        ↓
RiskManager.validate_signal() gates with multi-layer rules
        ↓ Approval/Rejection + Risk Score
        ↓
ExecutionEngine.execute_signal() (if approved)
        ├─→ _create_order_from_signal() : Map signal to Order (UUID4 client_order_id)
        ├─→ margin_setup() : If SHORT, borrow asset via MarginManager
        ├─→ place_order() : Submit with rate limiting
        ├─→ _poll_order_status() : 100ms polling until FILLED/FAILED/CANCELLED/EXPIRED
        └─→ record_trade() : Store in TimescaleDB with correlation_id
                ↓
        Trade history & P&L tracking
```


Component responsibilities:
- **Market Data Collector**: Ingests real-time price feeds, manages WebSocket connections
- **Strategy Engine**: Implements statistical arbitrage algorithms, generates signals
- **Risk Manager**: Enforces position limits, stop-losses, portfolio constraints
- **Order Manager**: Executes trades, handles order lifecycle, manages fills
- **Portfolio Manager**: Tracks positions, P&L, performance metrics
- **Database**: Stores historical data, trades, performance analytics

### 1.3 Technology Stack

| Layer | Technology | Version | Rationale |
|-------|-----------|---------|-----------|
| Runtime | Python | 3.11+ | Rich ecosystem for quantitative finance, NumPy/Pandas |
| Framework | FastAPI | 0.104+ | Async support, automatic OpenAPI, type hints |
| Database | TimescaleDB | 2.11+ | Time-series optimization for market data |
| Cache | Redis | 7.2+ | Real-time data caching, pub/sub for events |
| Message Queue | Redis Streams | 7.2+ | Event streaming for trade signals |
| API Client | CCXT | 4.1+ | Standardized exchange API interface |
| Backtesting | Backtrader | 1.9+ | Comprehensive backtesting framework |
| Monitoring | Prometheus | 2.47+ | Metrics collection and alerting |
| logging | loguru | top | local logging |
| Testing | Pytest | 7.4+ | Comprehensive testing with fixtures |

Constraints:
- ✅ Must respect Binance API rate limits (1200 req/min for spot trading)
- ✅ Use async/await for all I/O operations
- ✅ Implement circuit breakers for external API calls
- ❌ Avoid synchronous database operations in hot paths
- ❌ No hardcoded trading parameters (all configurable)

---

## 2. Design Principles

### 2.1 Core Principles

**1. Fail Safe**
- What it means: System failures should never result in uncontrolled risk exposure
- How we apply it: All trading operations have timeouts, position limits, and emergency stops
- Example: If risk manager becomes unavailable, trading halts immediately

**2. Event-Driven Architecture**
- What it means: Components communicate through well-defined events, not direct calls
- How we apply it: Market data triggers strategy signals, signals trigger risk checks, approvals trigger orders
- Example: Price update → strategy evaluation → risk validation → order placement

**3. Idempotency**
- What it means: Repeated operations produce the same result without side effects
- How we apply it: All order operations use client order IDs, state transitions are atomic
- Example: Retrying a failed order placement doesn't create duplicate positions

**4. Configuration Over Code**
- What it means: Trading parameters, thresholds, and strategies are configurable without code changes
- How we apply it: Strategy parameters, risk limits, and API settings in configuration files
- Example: Changing position size limits requires only config update, not deployment

**5. Defense in Depth**
- What it means: Multiple layers of risk protection, not relying on single safeguards
- How we apply it: Strategy-level stops + portfolio-level limits + account-level monitoring
- Example: Individual trade stop-loss + daily VaR limit + emergency circuit breaker

### 2.2 Error Handling Strategy

**Error types:**
- **Operational**: Network failures, API rate limits, market data gaps → Strategy: Retry with exponential backoff, degrade gracefully
- **Business Logic**: Invalid signals, risk violations, insufficient balance → Strategy: Log and skip, alert operator
- **Critical**: Database connection loss, exchange connectivity → Strategy: Halt trading, emergency alerts

**Error response format:**
```json
{
  "error": {
    "code": "RISK_VIOLATION",
    "message": "Position size exceeds portfolio limit",
    "details": {
      "requested_size": 1000,
      "max_allowed": 500,
      "current_exposure": 300
    },
    "timestamp": "2025-11-02T10:30:00Z",
    "correlation_id": "req_123456"
  }
}
```

**Never expose:**
- API keys or authentication details
- Internal system architecture details
- Account balances in external logs

### 2.3 Logging Strategy

**Format:** Structured JSON for programmatic analysis

**Log levels:**
- **ERROR**: System failures, trading halts, risk violations - Example: "Risk manager failed to validate trade"
- **WARN**: Degraded performance, retry attempts, threshold approaches - Example: "API rate limit at 80%"
- **INFO**: Trading activities, strategy signals, configuration changes - Example: "Strategy generated BUY signal for BTCUSDT"
- **DEBUG**: Market data updates, internal calculations - Example: "Calculated spread: 0.025%"

**Always log:**
- ✅ All trading decisions and order placements
- ✅ Risk management actions and violations
- ✅ API calls with request/response details
- ✅ Strategy signals and calculations

**Never log:**
- ❌ API keys, secrets, authentication tokens (per methodology.md §8)
- ❌ Complete market data feeds (too verbose, use sampling)
- ❌ Personal account details in production logs

**Correlation:** Each trading session gets unique session_id, each API request gets request_id

---

## 3. Module Design

### 3.1 Directory Structure

```
statistical_arbitrage_binance/
├── src/
│   ├── collectors/          # Market data collection modules
│   │   ├── __init__.py
│   │   ├── binance_collector.py
│   │   └── data_validator.py
│   ├── strategies/          # Trading strategy implementations
│   │   ├── __init__.py
│   │   ├── pairs_trading.py
│   │   ├── mean_reversion.py
│   │   └── base_strategy.py
│   ├── trading/            # Signal consumption and routing
│   │   ├── __init__.py
│   │   └── signal_consumer.py
│   ├── risk/               # Risk management system
│   │   ├── __init__.py
│   │   ├── position_sizer.py
│   │   ├── risk_manager.py
│   │   └── portfolio_limits.py
│   ├── execution/          # Order management and execution
│   │   ├── __init__.py
│   │   ├── order_manager.py
│   │   ├── binance_client.py
│   │   └── execution_engine.py
│   ├── data/               # Data models and storage
│   │   ├── __init__.py
│   │   ├── models.py
│   │   ├── database.py
│   │   └── repositories.py
│   ├── monitoring/         # System monitoring and alerts
│   │   ├── __init__.py
│   │   ├── metrics.py
│   │   ├── health_checks.py
│   │   └── alerting.py
│   ├── backtest/          # Backtesting framework
│   │   ├── __init__.py
│   │   ├── engine.py
│   │   └── analysis.py
│   └── utils/             # Shared utilities
│       ├── __init__.py
│       ├── config.py
│       ├── logging.py
│       └── exceptions.py
├── tests/                 # Test files mirror src structure
├── config/               # Configuration files
│   ├── trading.yaml
│   ├── risk.yaml
│   └── database.yaml
├── scripts/              # Utility scripts
├── docs/                # Documentation
└── requirements.txt     # Dependencies
```

**Conventions:**
- Test files located alongside source files with `test_` prefix
- Each module has `__init__.py` exporting public API only
- Configuration files use YAML for readability and comments
- All classes use PascalCase, functions use snake_case

### 3.2 Layer Responsibilities

**Data Collection Layer (collectors/):**

Purpose: Ingests and validates real-time market data from Binance

Responsibilities:
- ✅ Maintain WebSocket connections for real-time price feeds
- ✅ Handle reconnection and error recovery
- ✅ Validate data integrity and detect anomalies
- ✅ Store tick data in time-series database
- ✅ Publish market data events via Redis Streams
- ✅ Monitor data quality and completeness metrics
- ❌ Should NOT make trading decisions
- ❌ Should NOT directly communicate with strategy layer

**Implementation** (T-004 - Market Data Collector System):
- MarketDataCollector class manages WebSocket subscriptions via BinanceClient
- DataValidator class performs multi-level anomaly detection:
  - Z-score outlier detection (3.0 σ threshold)
  - Volume spike detection (3.0x mean volume)
  - Timestamp gap detection (5.0s threshold)
  - Price jump detection (10% single-tick change)
- TickData dataclass: symbol, timestamp, price, volume, bid, ask, quality_flags
- Event publishing: market_data:{symbol} streams with full context (bid/ask, anomalies, quality_flags)
- Graceful degradation: Validation flags returned with data; anomalies logged but collection continues (fail-soft per design.md §2.1)
- Metrics: Data completeness tracking (ticks_stored / ticks_received), uptime, anomaly counts
- Configuration: Symbols and validation thresholds in `config/trading.yaml`

Code pattern:
```python
class MarketDataCollector:
    async def start(self, symbols: List[str]):
        """Start collecting data for specified symbols."""
        
    async def on_price_update(self, symbol: str, price_data: Dict):
        """Handle incoming price update."""
        validation_result = await self.validator.validate(price_data)
        await self.db.insert_tick(symbol, price_data, validation_result)
        await self._publish_event(symbol, price_data, validation_result)
```


**Strategy Layer (strategies/):**

Purpose: Implements trading algorithms and generates buy/sell signals

Responsibilities:
- ✅ Analyze market data and generate trading signals
- ✅ Calculate position sizes and entry/exit prices
- ✅ Maintain strategy state and parameters
- ✅ Emit trading signals through event system (Redis Streams)
- ✅ Track strategy metrics for monitoring and performance analysis
- ❌ Should NOT directly place orders
- ❌ Should NOT access raw market data (use processed data only)

**Implementation** (T-005 - Pairs Trading Strategy, enhanced with T-014):

**Entry Signal Generation:**
- PairsStrategy class analyzes price spread deviation using z-scores and correlation
- Correlation threshold (0.7) ensures statistical significance before signal generation
- Z-score calculation: (spread - mean_spread) / std_spread, normalized across both assets independently
- Beta calculation: `np.polyfit(prices2, prices1, 1)` (linear regression slope)
  - Beta represents: `symbol1_price = beta * symbol2_price`
  - Used for leg2 quantity adjustment: `leg2_qty = (position_size_usd / price2) * abs(beta)`
  - Stored in database for audit trail and exit reuse (T-014 Session 6)
- Signal types for PAIR_ENTRY: z_score < -2.0 (BUY symbol1, SELL symbol2) or z_score > 2.0 (SELL symbol1, BUY symbol2)
- Event publishing: Signals emitted to `market_data:signals` Redis Stream with full metadata (z_score, correlation, confidence, beta, metadata)

**Exit Signal Generation** (T-014 Session 7 - Time-Based Exit):
- Checks active pair status via `_check_active_pair()` → returns (has_active, entry_time, beta)
- Beta reuse: When active pair exists, reuses stored beta instead of recalculating (avoids redundant polyfit)
- Three exit triggers (priority order):
  1. **Time-based exit**: `(current_time - entry_time) > max_holding_period` (default 24h, configurable)
  2. **Mean reversion exit**: `|z_score| < exit_threshold` (0.5 default) — spread converged
  3. **Stop-loss exit** (future): Pair P&L drops below threshold — planned enhancement
- Signal type: PAIR_EXIT with same z_score and beta for consistency
- Graceful degradation: If Redis unavailable, logs warning but strategy continues
- Configuration: All thresholds in `config/trading.yaml` (lookback_period, zscore_entry/exit, min_correlation, max_holding_period, etc.)

**Risk Management Layer (risk/):**

Purpose: Enforces portfolio limits and validates all trading decisions

Responsibilities:
- ✅ Validate proposed trades against risk limits (defense in depth approach)
- ✅ Calculate portfolio exposure and Value at Risk (VaR)
- ✅ Implement circuit breakers and emergency stops
- ✅ Monitor real-time portfolio metrics
- ✅ Rate risk signals with composite confidence scoring
- ❌ Should NOT generate trading signals
- ❌ Should NOT execute orders directly

**Implementation** (T-006 - Risk Management Framework):
- Multi-layer validation: 5 layers (per-position stops → position limits → daily VaR → portfolio exposure → circuit breaker)
- RiskManager class with core methods: validate_signal(), update_portfolio_metrics(), calculate_var()
- Pair-aware validation: For PAIR_ENTRY signals, validates combined exposure of both legs (2 × position_size_usd)
- Position limits: max_position_size (10% portfolio default), max_portfolio_exposure (50% default)
- Daily VaR limit: 2% portfolio limit with 95% confidence historical calculation
- Circuit breaker: State machine (HEALTHY → WARNING → TRIP) with recovery logic
- Risk scoring: Composite metric (40% exposure, 30% signal confidence, 30% correlation) for trade quality assessment
- Configuration: `config/trading.yaml` `risk_management` section with 8 configurable parameters

**Execution Layer (execution/):**

Purpose: Manages order lifecycle and communicates with Binance API

Responsibilities:
- ✅ Place, modify, and cancel orders on Binance
- ✅ Handle order fills and partial fills
- ✅ Maintain order status and trade history
- ✅ Implement idempotent operations to prevent duplicate orders
- ✅ Support spot margin trading for short positions (borrow/repay operations)
- ✅ Enforce rate limiting and polling timeouts
- ✅ Pre-order risk validation gate (no order without approval)
- ✅ Execute atomic pairs trades with reversal on partial failure
- ✅ Integrate with PortfolioManager for pair tracking
- ❌ Should NOT make risk decisions independently
- ❌ Should NOT generate signals

**Implementation** (T-007 - Order Execution Engine, enhanced with T-014):

**Single-Leg Execution** (unchanged):
- ExecutionEngine class with idempotent order operations via UUID4 client_order_id
- Order lifecycle state machine: PENDING → FILLED/CANCELLED/FAILED/EXPIRED
- Polling-based order status: 100ms intervals with 50s timeout (achieves <500ms SLO for typical trades)
- Rate limiting: Token bucket (1 order/sec default, configurable via trading.yaml)

**Atomic Pairs Execution** (T-014):
- `_execute_pair_entry()` method:
  - Validates no active pair exists (database check)
  - Risk validation gate (risk_manager.validate_signal)
  - Executes leg1 (BUY/SELL symbol1) → wait for fill
  - Executes leg2 (SELL/BUY symbol2 with beta-adjusted quantity) → wait for fill
  - **If leg2 fails after leg1 fills**: Immediately calls `_reverse_leg(leg1)` (atomic safety)
  - Records to active_pairs table with beta value and entry metadata
  - Calls `portfolio_manager.record_pair_entry(pair_id, symbol1/2, side1/2, qty1/2, entry_price1/2, z_score, correlation)`

- `_execute_pair_exit()` method:
  - Fetches active pair details from database (including beta)
  - Creates closing orders (reverses entry sides: BUY→SELL, SELL→BUY)
  - Executes both closing legs
  - Calculates realized P&L
  - Updates active_pairs status to CLOSED
  - Calls `portfolio_manager.record_pair_exit(pair_id, current_prices)`

- Beta-based quantity adjustment:
  - `_calculate_quantity()` accepts optional `beta` parameter
  - For leg1: `quantity = position_size_usd / price` (no adjustment)
  - For leg2: `quantity = (position_size_usd / price) * abs(beta)` (beta-adjusted)
  - Beta applied BEFORE `_round_quantity()` to respect Binance precision requirements
  - `_create_order_from_leg()` passes beta only for leg2, None for leg1

- Margin borrow/repay via MarginManager nested class for short position support
- RiskManager integration: execute_signal() calls risk_manager.validate_signal() before order placement (fail-safe)
- Trade persistence: All trades recorded in TimescaleDB with correlation_id for audit trail
- Configuration: `config/trading.yaml` `execution` section (order_timeout_seconds, poll_interval_ms, margin settings, max_holding_period, etc.)

**Portfolio Manager Layer** (T-014 - Pair Tracking):

Purpose: Tracks pair positions, calculates P&L per pair, records trade lifecycle

Responsibilities:
- ✅ Track active pairs separately from individual leg positions
- ✅ Calculate pair-level unrealized P&L (both legs combined)
- ✅ Record pair entry/exit with metadata (z_score, correlation, entry_time)
- ✅ Calculate realized P&L on pair exit
- ✅ Emit Prometheus metrics: `trading_active_pairs`, `trading_pairs_pnl_unrealized`
- ❌ Should NOT generate trading signals
- ❌ Should NOT validate risk limits

**Implementation** (T-014 - Portfolio Manager Pair Tracking):

**Data Structure** - `PairPosition` dataclass:
```python
@dataclass
class PairPosition:
    pair_id: str                    # Unique pair identifier
    symbol1: str                    # Primary symbol (e.g., 'BTCUSDT')
    symbol2: str                    # Secondary symbol (e.g., 'ETHUSDT')
    
    # Leg 1 (typically long position)
    leg1_quantity: float
    leg1_entry_price: float
    leg1_side: str                  # 'BUY' or 'SELL'
    
    # Leg 2 (typically short position, beta-adjusted)
    leg2_quantity: float
    leg2_entry_price: float
    leg2_side: str                  # 'BUY' or 'SELL'
    
    # Pair metadata
    entry_time: datetime
    z_score_entry: float            # Entry z-score for signal quality
    correlation_entry: float        # Entry correlation for statistical significance
    beta_entry: float               # Beta used for this pair's leg2 quantity
    
    # P&L calculation methods
    def unrealized_pnl_at(self, symbol1_price: float, symbol2_price: float) -> float:
        """Calculate combined P&L for both legs at current prices"""
        leg1_pnl = (symbol1_price - leg1_entry_price) * leg1_quantity
        if leg1_side == 'SELL': leg1_pnl = -leg1_pnl
        
        leg2_pnl = (symbol2_price - leg2_entry_price) * leg2_quantity
        if leg2_side == 'SELL': leg2_pnl = -leg2_pnl
        
        return leg1_pnl + leg2_pnl
    
    @property
    def total_exposure(self) -> float:
        """Total notional value of both legs"""
        return (leg1_quantity * leg1_entry_price) + (leg2_quantity * leg2_entry_price)
```

**Methods**:
- `record_pair_entry(pair_id, symbol1/2, side1/2, qty1/2, entry_price1/2, z_score, correlation, beta)`:
  - Creates PairPosition instance
  - Validates no duplicate pair_id (prevents double-opening)
  - Stores in `active_pairs: Dict[str, PairPosition]`
  - Emits Prometheus metric: `trading_active_pairs.inc()`

- `record_pair_exit(pair_id, current_prices: Dict[symbol, price])`:
  - Fetches active pair from `active_pairs` dict
  - Calculates realized P&L: `unrealized_pnl_at(symbol1_price, symbol2_price)`
  - Creates ClosedTrade entry with custom P&L
  - Updates balance and lifetime stats
  - Removes from active_pairs dict
  - Emits Prometheus metric: `trading_pnl_total`

- `get_pair_unrealized_pnl(pair_id, symbol1_price, symbol2_price)` → float:
  - Returns unrealized P&L for specific pair

- `get_all_pairs_unrealized_pnl(current_prices: Dict)` → float:
  - Returns total unrealized P&L across all active pairs

- `get_pair_summary()` → Dict:
  - Returns detailed dict with all active pair info (symbols, sides, quantities, prices, z_score, correlation, exposure)

**Prometheus Integration**:
- `trading_active_pairs`: Gauge metric, updated on pair entry/exit
- `trading_pairs_pnl_unrealized`: Gauge metric, tracked across all active pairs
- Both metrics facilitate dashboard monitoring of pair positions

**Signal Consumer Layer (trading/):**

Purpose: Bridges strategy signals and order execution through Redis Streams; implements reliable message consumption with at-least-once delivery semantics

Responsibilities:
- ✅ Consume trading signals from Redis Streams (market_data:signals topic)
- ✅ Parse and validate signal format (signal type, pair, z-score, correlation, confidence)
- ✅ Route signals to RiskManager for gating and approval
- ✅ Convert approved signals to Order objects with proper parameters
- ✅ Submit orders to ExecutionEngine with full audit trail
- ✅ Record executed trades in PortfolioManager for P&L tracking
- ✅ Implement consumer group pattern for fault tolerance and scaling
- ✅ Handle graceful shutdown and message acknowledgment
- ✅ Export metrics for monitoring (signals_processed, orders_executed, orders_failed, success_rate)
- ❌ Should NOT generate or validate signals themselves
- ❌ Should NOT enforce risk decisions (defers to RiskManager)
- ❌ Should NOT modify order execution logic

**Implementation** (T-008+ - Signal Consumer & Production Deployment):
- SignalConsumer class (430 LOC) with async/await architecture for non-blocking I/O
- Configuration: SignalConsumerConfig with 6 parameters (redis_stream_key, consumer_group, consumer_name, read_timeout_ms, poll_batch_size, position_size_usd, enable_trading)
- Consumer group pattern: Redis Streams XREADGROUP ensures at-least-once delivery, automatic rebalancing across multiple consumer instances
- Consumer initialization: `_ensure_consumer_group()` creates consumer group if needed (BUSYGROUP error ignored)
- Main loop: `start()` spawns async consumption loop with error recovery (5s backoff on exception, CancelledError shutdown)
- Batch processing: `_consume_batch()` reads up to poll_batch_size signals (default 10) with block_timeout_ms (default 1000ms)
- Signal parsing: `_parse_signal()` converts Redis bytes to typed dict with validation (signal type enum, pair format, numeric fields)
- Metadata parsing: Flexible handling of JSON or dict repr metadata strings
- Risk gating: Direct RiskManager integration (validate_signal with signal_type, pair, confidence, metadata)
- Order generation: Signal-to-Order conversion (`_signal_to_side()` maps BUY/SELL, `_calculate_quantity()` uses position_size_usd with price estimation)
- Trade recording: add_trade() to PortfolioManager with signal correlation/z-score context
- Message acknowledgment: Always acknowledge after processing (success or error) to prevent message loss; failures logged for operator review
- Metrics export: Prometheus metrics via execution_orders_placed and execution_orders_failed (labels: symbol, order_type, reason)
- State tracking: Counters for signals_processed, orders_executed, orders_failed; get_metrics() for real-time dashboard export
- Configuration: `config/trading.yaml` `trading` section (position_size_usd, enable_trading kill switch, redis stream parameters)
- Error handling: Graceful degradation on signal parsing errors (log warning, continue); execution failures acknowledged and logged
- Kill switch: enable_trading flag allows operational pause without code deployment
- Integration: Composed dependencies (BinanceClient, PortfolioManager, RedisClient, ExecutionEngine, RiskManager) injected via constructor

**Data Flow Through Signal Consumer:**
```
Redis Stream (market_data:signals)
  ├─ Signal ID: message ID from strategy
  ├─ Signal payload: {signal, pair, z_score, correlation, confidence, timestamp, metadata}
      │
      ├→ _parse_signal() : Typed parsing with validation
      │
      ├→ RiskManager.validate_signal() : Gating decision
      │   ├─ Approved → Continue
      │   └─ Rejected → Log reason, increment orders_failed, acknowledge
      │
      ├→ _calculate_quantity() : Position sizing
      │
      ├→ ExecutionEngine.place_order() : Order submission
      │   └─ ExecutionResult: {success, order_id, filled_amount, average_price}
      │
      ├→ PortfolioManager.add_trade() : Record trade with signal context
      │
      └→ xack() : Acknowledge message to Redis consumer group

Metrics exported:
  - execution_orders_placed (symbol, order_type)
  - execution_orders_failed (symbol, reason: risk_rejection|order_failed|exception)
  - Counters: signals_processed, orders_executed, orders_failed
  - Success rate: orders_executed / signals_processed
```

**Constraints & Guarantees:**
- At-least-once delivery: Consumer group pattern ensures signals are reprocessed on crashes
- Idempotent operations: ExecutionEngine uses client_order_id for duplicate prevention
- Order of processing: FIFO within consumer group (single instance), may reorder across instances
- Maximum latency: Bounded by xreadgroup block_timeout + processing time (~2 seconds typical)
- Durability: Redis persistence configured, signals durable until acknowledged
- Scalability: Multiple SignalConsumer instances can consume same group with automatic distribution


### 3.3 Testing Strategy

**Unit Tests:**
- Purpose: Test individual functions and classes in isolation
- Scope: Single class or function with mocked dependencies
- Mocking: External APIs, database connections, time-dependent operations
- Coverage target: ≥80% per methodology.md §7
- Run: `pytest tests/unit/ -v --cov=src --cov-report=html`

**Integration Tests:**
- Purpose: Test component interactions and data flow
- Scope: Multiple layers working together (e.g., strategy + risk manager)
- Environment: Test database with sample data, mock Binance API
- When to run: Before every commit, in CI/CD pipeline
- Run: `pytest tests/integration/ -v --tb=short`

**Backtests (System Tests):**
- Purpose: Validate strategies against historical market data
- Scope: Complete trading system with historical data replay
- Environment: Full system stack with historical Binance data
- When to run: Weekly, before strategy deployments
- Run: `python scripts/run_backtest.py --config config/backtest.yaml`

**T-014: Atomic Pairs Trading Test Coverage** (Session 7, 2025-11-09):

Test suite added for pairs trading lifecycle (entry → hold → exit):

- **Time-Based Exit Tests** (`tests/test_pairs_strategy_time_exit.py`, 8 tests):
  - `test_time_based_exit_when_period_exceeded`: Pair held 2h, limit 1h → EXIT signal
  - `test_no_exit_when_within_holding_period`: Pair held 30m, limit 1h → No EXIT
  - `test_time_exit_takes_priority_over_mean_reversion`: Both conditions met → Time-based triggers first
  - `test_exactly_at_threshold`: Exactly at limit boundary → EXIT triggered
  - `test_just_before_threshold`: 1s before limit → No EXIT
  - `test_no_time_exit_without_active_pair`: No open pair → No time-based EXIT
  - `test_time_exit_with_no_entry_time`: entry_time=None → Graceful skip
  - `test_config_with_custom_max_holding_period`: Custom limit respected

- **Integration Tests for Atomic Execution** (`tests/test_pairs_execution_integration.py`, 11 tests):
  - `test_successful_pair_entry`: Both legs execute, recorded to active_pairs
  - `test_successful_pair_exit`: Both legs close, pair marked CLOSED
  - `test_leg2_fails_triggers_reversal`: Leg2 failure → immediate reversal of leg1
  - `test_both_legs_fail_no_reversal`: Leg1 fails → no reversal attempted
  - `test_reversal_failure_critical_alert`: Reversal failure → CRITICAL log alert
  - `test_concurrent_pair_attempts`: Only one pair can be OPEN (UNIQUE constraint)
  - `test_partial_fill_quantity`: Reversal uses actual filled amount (not requested)
  - `test_active_pair_exists_validation`: Entry rejected if pair already open
  - `test_portfolio_manager_records_pair_entry`: PM called with correct metadata
  - `test_portfolio_manager_records_pair_exit`: PM exit recording with P&L calculation
  - `test_portfolio_manager_not_called_on_entry_failure`: PM not called if execution fails

- **Portfolio Manager Tests** (`tests/test_pairs_portfolio.py`, 15 tests):
  - PairPosition dataclass (6 tests):
    - `test_pair_position_creation`: Dataclass initialization
    - `test_unrealized_pnl_profit`: BUY leg1 low, SELL leg2 high → profit
    - `test_unrealized_pnl_loss`: BUY leg1 high, SELL leg2 low → loss
    - `test_unrealized_pnl_mixed`: One leg profit, one loss → net calculation
    - `test_total_exposure`: Combined notional value
    - `test_opposite_sides`: SELL leg1, BUY leg2 configuration
  - PortfolioManager pairs (9 tests):
    - `test_record_pair_entry`: Successful entry recording
    - `test_record_duplicate_pair_entry`: Duplicate pair_id rejected
    - `test_record_pair_exit_profit`: Profitable exit with P&L
    - `test_record_pair_exit_loss`: Losing exit with P&L
    - `test_record_pair_exit_missing_pair`: Missing pair handled gracefully
    - `test_get_pair_unrealized_pnl`: Single pair unrealized P&L
    - `test_get_all_pairs_unrealized_pnl`: Total unrealized P&L
    - `test_get_pair_summary`: Detailed pair information
    - `test_multiple_pairs_lifecycle`: Full lifecycle (2 pairs open → close)

**Test Results (Session 7)**:
- Time-based exit: 8/8 passing ✅
- Integration tests: 11/11 passing ✅
- Portfolio tests: 15/15 passing ✅
- **Total**: 34 tests, 100% pass rate ✅

---

## 4. Security Guidelines

### 4.1 Authentication & Authorization

**Authentication:**
- Mechanism: Binance API keys with signature-based authentication
- Key storage: Environment variables locally, AWS Secrets Manager in production
- Rotation: Monthly API key rotation, automated through deployment pipeline
- Scope: Read market data + trade execution permissions only

**Authorization:**
- Model: API key permissions managed through Binance account settings
- Roles: Trading bot (spot trading only), monitoring (read-only)
- Permission checks: Validate API permissions on startup
- IP restrictions: Whitelist deployment server IPs in Binance settings


**Implementation:** See `src/execution/binance_client.py` for authentication handling.

### 4.2 Input Validation

**Validation library:** Pydantic for data models with type checking

**Where:** API boundary and internal component interfaces

**Validate:**
- ✅ All trading parameters (symbols, quantities, prices)
- ✅ Market data feeds for completeness and format
- ✅ Configuration files on startup
- ✅ User inputs to backtesting and monitoring systems

**Sanitize:**
- Strip whitespace from symbol names
- Normalize decimal precision for prices and quantities
- Validate symbol names against Binance exchange info

**Example:**
```python
from pydantic import BaseModel, validator

class TradeSignal(BaseModel):
    symbol: str
    side: Literal["BUY", "SELL"]
    quantity: Decimal
    price: Optional[Decimal]
    
    @validator('symbol')
    def validate_symbol(cls, v):
        if not re.match(r'^[A-Z]{2,10}USDT?$', v):
            raise ValueError('Invalid symbol format')
        return v
```

### 4.3 Data Protection

**Secrets Management** (T-012 - Production Deployment Pipeline):
- **MVP Strategy**: GitHub Secrets for simple, free, GitHub-native management
- **Migration Path**: AWS Secrets Manager for enterprise, audit trail, automated rotation
- **Storage**: Environment variables for local dev, AWS Secrets Manager for production
- **Access**: Retrieved once at startup, never logged or exposed
- **Rotation**: 
  - Monthly API key rotation with zero-downtime deployment (automated via CI/CD)
  - Quarterly database password rotation (manual approval required)
  - Procedures documented in `docs/DEPLOYMENT.md`
- **Masking**: 
  - GitHub Actions logs automatically mask secrets
  - loguru filters prevent logging sensitive data in production
- Per methodology.md §8: Never commit secrets to repository

**Sensitive data:**
- API keys: Never logged, stored in memory only during execution
- Account balances: Encrypted at rest, hashed in logs for debugging
- Trade history: Anonymized symbols in non-production logs
- Secrets masking: Applied in GitHub Actions, loguru, and all API responses

**Database:**
- Use parameterized queries (SQLAlchemy ORM prevents SQL injection)
- Principle of least privilege (separate read/write database users)
- SSL/TLS connections: Yes, required for all database connections

### 4.4 Security Headers

**Required headers:**
- `X-Content-Type-Options: nosniff`: Prevents MIME type sniffing
- `X-Frame-Options: DENY`: Prevents clickjacking attacks
- `X-XSS-Protection: 1; mode=block`: Enables XSS filtering

**Implementation:**
```python
from fastapi import FastAPI
from fastapi.middleware.trustedhost import TrustedHostMiddleware

app = FastAPI()

@app.middleware("http")
async def add_security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    return response
```

---

## 5. Performance Guidelines

### 5.1 Database Optimization

**Query patterns:**
- ✅ Use time-based indexes on all market data tables
- ✅ Implement proper LIMIT clauses for historical data queries
- ✅ Use prepared statements for repeated queries
- ✅ Batch insert market data in 1000-record chunks
- ❌ Avoid SELECT * queries, specify needed columns only
- ❌ Avoid N+1 queries when loading related trade data

**Connection management:**
- AsyncIO connection pool with max 20 connections
- Connection timeout: 30 seconds
- Query timeout: 10 seconds for strategy calculations

**Example:**
```python
# Good: Efficient time-range query with index
SELECT price, volume FROM market_data 
WHERE symbol = 'BTCUSDT' 
  AND timestamp BETWEEN '2025-11-01' AND '2025-11-02'
ORDER BY timestamp DESC 
LIMIT 1000;

# Bad: Full table scan without time bounds
SELECT * FROM market_data WHERE symbol = 'BTCUSDT';
```

### 5.2 Caching Strategy

**What to cache:**
- ✅ Exchange info (symbol lists, trading rules) - changes infrequently
- ✅ Strategy parameters and configuration - read-heavy, change-light
- ✅ Recent price data for strategy calculations - high-frequency access
- ❌ Real-time order book data - changes too rapidly
- ❌ Account balances - security risk if cached

**Cache layers:**
1. **In-memory (Redis)**: Recent price data, strategy states (TTL: 60 seconds)
2. **Application cache**: Exchange info, trading rules (TTL: 1 hour)
3. **Database query cache**: Historical analysis results (TTL: 24 hours)

**TTL strategy:**
- Market data: 60 seconds (balance freshness vs. performance)
- Exchange info: 1 hour (updated infrequently by Binance)
- Strategy calculations: 5 minutes (recalculated regularly)

**Invalidation:**
- Time-based expiration for most cached data
- Event-based invalidation for configuration changes

### 5.3 Rate Limiting

**Limits:**
- Binance API: 1200 requests per minute for spot trading
- Market data WebSocket: No explicit limit, but connection-based
- Internal APIs: 100 requests per minute per strategy instance

**Algorithm:** Token bucket with Redis-backed counters

**Response when exceeded:**
```http
HTTP/1.1 429 Too Many Requests
Retry-After: 60
X-RateLimit-Limit: 1200
X-RateLimit-Remaining: 0
X-RateLimit-Reset: 1699000800
```

**Implementation:** See `src/execution/binance_client.py` rate limiting middleware

---

## 6. Observability

### 6.1 Monitoring Metrics

**T-010 Metrics Catalog** (40+ Prometheus metrics, Session 7):

**Trading Performance Metrics** (6 metrics):
- `trading_pnl_total`: Gauge - Total cumulative P&L
- `trading_pnl_unrealized`: Gauge - Current unrealized P&L
- `trading_win_rate`: Gauge - Percentage of profitable trades
- `trading_sharpe_ratio`: Gauge - Risk-adjusted return metric
- `trading_max_drawdown`: Gauge - Maximum portfolio decline
- `trading_active_pairs`: Gauge - Number of currently open pair positions

**Pair-Specific Metrics** (2 metrics, T-014):
- `trading_pairs_pnl_unrealized`: Gauge - Total unrealized P&L across all active pairs
- `trading_pairs_realized_pnl`: Counter - Realized P&L from closed pairs

**Execution Metrics** (8 metrics):
- `execution_orders_placed`: Counter - Orders submitted to Binance (labels: symbol, order_type)
- `execution_orders_filled`: Counter - Orders successfully filled (labels: symbol, order_type)
- `execution_orders_failed`: Counter - Orders that failed (labels: symbol, reason)
- `execution_order_latency_seconds`: Histogram - Time from placement to fill (P50, P95, P99)
- `execution_pair_entries_total`: Counter - Successful pair entry executions (labels: symbol1, symbol2)
- `execution_pair_exits_total`: Counter - Successful pair exit executions (labels: symbol1, symbol2, exit_reason)
- `execution_pair_reversals_total`: Counter - Emergency leg reversals (labels: symbol, leg)
- `execution_pair_failures_total`: Counter - Failed pair executions (labels: symbol1, symbol2, reason)

**API Health Metrics** (6 metrics):
- `binance_api_requests_total`: Counter - Total API calls (labels: endpoint, method)
- `binance_api_errors_total`: Counter - API errors (labels: endpoint, error_code)
- `binance_api_latency_seconds`: Histogram - Request latency (labels: endpoint)
- `binance_api_circuit_breaker_state`: Gauge - State: 0=HEALTHY, 1=WARNING, 2=TRIP
- `binance_rate_limit_remaining`: Gauge - Remaining API calls in current window
- `binance_websocket_connections`: Gauge - Active WebSocket connections (labels: symbol)

**Data Quality Metrics** (5 metrics):
- `market_data_ticks_received`: Counter - Incoming ticks (labels: symbol)
- `market_data_ticks_stored`: Counter - Ticks stored to database (labels: symbol)
- `market_data_completeness_percent`: Gauge - Data completeness % (labels: symbol)
- `market_data_anomalies_detected`: Counter - Outliers/gaps detected (labels: symbol, anomaly_type)
- `market_data_websocket_errors`: Counter - WebSocket disconnections (labels: symbol)

**Risk Management Metrics** (5 metrics):
- `risk_portfolio_exposure_percent`: Gauge - Portfolio exposure vs limit
- `risk_position_size_percent`: Gauge - Individual position vs limit
- `risk_var_95_percent`: Gauge - Daily Value at Risk at 95% confidence
- `risk_signals_rejected_total`: Counter - Signals rejected by risk manager (labels: reason)
- `risk_circuit_breaker_trips_total`: Counter - Circuit breaker trip events (labels: trigger_reason)

**Strategy Metrics** (4 metrics):
- `strategy_signals_generated_total`: Counter - Signals generated (labels: strategy, signal_type)
- `strategy_entry_signals_total`: Counter - Entry signals (labels: symbol_pair)
- `strategy_exit_signals_total`: Counter - Exit signals (labels: symbol_pair, exit_type)
- `strategy_correlation_values`: Histogram - Correlation distribution for analysis

**System Metrics** (4 metrics):
- `system_uptime_seconds`: Gauge - System uptime
- `system_memory_usage_bytes`: Gauge - Memory consumption
- `system_database_connection_pool_active`: Gauge - Active DB connections
- `system_redis_connection_status`: Gauge - 1=connected, 0=disconnected

**Decorator-Based Instrumentation** (automatic collection):
- `@track_latency`: Wraps async/sync functions, emits latency histogram
- `@track_counter`: Increments counter on function call, with label extraction
- `@track_gauge_value`: Sets gauge to function return value, with label extraction

**Grafana Dashboard** (T-010, 10 panels):
1. Portfolio Value (Gauge panel showing real-time account balance)
2. Realized P&L (Time-series showing cumulative P&L)
3. Unrealized P&L (Gauge showing current open positions value)
4. Win Rate (Percentage panel showing profitable trade %)
5. Order Execution Rate (Time-series showing orders/minute)
6. Order Latency Percentiles (Multi-series showing P50/P95/P99)
7. API Error Rate (Time-series showing % errors)
8. Data Completeness (Gauge showing % of expected ticks received)
9. Daily Loss % (Gauge with alert threshold at 2%)
10. Signal Rejection Rate (Time-series showing % rejected signals)

**Tools:** Prometheus for metrics collection, Grafana for visualization

**Dashboards:** 
- Trading Performance: Real-time P&L, position tracking, trade history, pair positions (T-014)
- System Health: API latencies, error rates, connection status, WebSocket health
- Risk Management: Portfolio exposure, VaR breaches, limit utilization, circuit breaker state

### 6.2 Alerting

**Alert on:**
- 🚨 Daily loss exceeds 2% of portfolio value
- 🚨 Strategy Sharpe ratio drops below 0.5 over 7 days
- 🚨 Binance API error rate >5% over 5 minutes
- 🚨 WebSocket connection down for >30 seconds
- 🚨 Risk limit breach (position size, exposure)

**Channels:** Slack for operational alerts, email for daily summaries

**Escalation:**
- Step 1: Alert trading operator immediately
- Step 2: Escalate to system administrator after 15 minutes
- Step 3: Initiate emergency trading halt after 30 minutes

**Don't alert on:**
- Single failed API request (handled by retries)
- Minor price data gaps (<5 seconds)
- Planned maintenance notifications

### 6.3 Health Checks

**Liveness probe:**
- Endpoint: `GET /health/live`
- Checks: Process is running, basic memory allocation
- Response: `{"status": "alive", "timestamp": "2025-11-02T10:30:00Z"}`

**Readiness probe:**
- Endpoint: `GET /health/ready`
- Checks: Database connectivity, Binance API reachable, Redis cache available, market data collector running
- Response: `200 OK` if all systems ready, `503 Service Unavailable` if not

**Example response:**
```json
{
  "status": "ready",
  "checks": {
    "database": "healthy",
    "binance_api": "healthy", 
    "redis_cache": "healthy"
  },
  "timestamp": "2025-11-02T10:30:00Z"
}
```

**Used by:** Docker health checks, Kubernetes readiness probes

---

## 7. Deployment & Operations

### 7.1 Environment Strategy

| Environment | Purpose | Deploy Trigger | Data |
|-------------|---------|----------------|------|
| **Local** | Development and unit testing | Manual | Mock data, test symbols |
| **Staging** | Integration testing with paper trading | PR merge to main | Historical data replay |
| **Production** | Live trading with real funds | Manual release after staging validation | Real market data |

**Config differences:**
- Local: SQLite database, mock Binance API, debug logging
- Staging: PostgreSQL database, Binance testnet, info logging  
- Production: TimescaleDB cluster, Binance mainnet, warn logging

### 7.2 Deployment Process

**Pipeline steps (per methodology.md §9):**
1. **Lint**: Black code formatting, flake8 style checks
2. **Unit tests**: Pytest with >80% coverage requirement
3. **Security scan**: Bandit for security issues, safety for dependency vulnerabilities
4. **Build**: Docker image with multi-stage build
5. **Integration tests**: Full system test with paper trading
6. **Deploy to staging**: Kubernetes deployment with health checks
7. **Paper trading validation**: Run strategies for 1 hour minimum
8. **Deploy to production**: Blue-green deployment with gradual traffic shift
9. **Monitor**: 15-minute observation period with automated rollback

**Rollback:** Kubernetes rollout undo, <2 minute RTO target

**Artifacts:** Docker images stored in ECR with semantic versioning

### 7.3 Database Migrations

**Tool:** Alembic (SQLAlchemy migrations)

**Versioning:** Sequential numbering with descriptive names (001_create_market_data_table.py)

**Location:** `migrations/` directory in project root

**Process:**
1. Generate migration file: `alembic revision --autogenerate -m "description"`
2. Review and test migration on local database
3. Apply to staging: `alembic upgrade head`
4. Verify staging data integrity and application functionality
5. Apply to production during maintenance window

**Rollback:** `alembic downgrade -1` for single step, backup restore for major changes

**Rules:**
- ✅ Always create backward-compatible migrations
- ✅ Test migrations on copy of production data
- ❌ Never drop columns directly, deprecate and remove in subsequent release

---

## 8. Decision Log (ADRs)

### 8.1 ADR-001: Choice of Python for Trading System

**Date:** 2025-11-02  
**Status:** Accepted

**Context:**
Need to select primary language for statistical arbitrage trading system. Requirements include quantitative analysis libraries, async I/O for real-time data, and extensive exchange API support.

**Decision:**
Use Python 3.11+ as the primary development language.

**Consequences:**
- ✅ Rich ecosystem for quantitative finance (NumPy, Pandas, SciPy)
- ✅ Excellent async/await support for concurrent operations
- ✅ Mature trading libraries (CCXT, Backtrader) 
- ✅ Strong community and documentation
- ❌ Slower execution than compiled languages (C++, Rust)
- ❌ GIL limitations for CPU-intensive parallel processing

**Alternatives Considered:**
- **C++**: Better performance but longer development time, harder to maintain
- **JavaScript/Node.js**: Good async support but weaker quantitative libraries
- **Go**: Good concurrency but limited quantitative analysis ecosystem

### 8.2 ADR-002: TimescaleDB for Market Data Storage

**Date:** 2025-11-02  
**Status:** Accepted

**Context:**
Need efficient storage for high-frequency market data with time-series queries, fast inserts, and analytical capabilities. Data volume expected to be 100GB+ annually.

**Decision:**
Use TimescaleDB (PostgreSQL extension) for market data storage.

**Consequences:**
- ✅ Optimized for time-series data with automatic partitioning
- ✅ SQL compatibility for complex analytical queries
- ✅ Built-in compression reduces storage costs
- ✅ Excellent Python integration with asyncpg
- ❌ More complex setup than simple PostgreSQL
- ❌ Learning curve for time-series specific features

**Alternatives Considered:**
- **InfluxDB**: Purpose-built for time-series but limited SQL support
- **PostgreSQL**: Familiar but suboptimal for large time-series datasets
- **MongoDB**: Flexible schema but poor performance for analytical queries

### 8.3 ADR-003: Event-Driven Architecture with Redis Streams

**Date:** 2025-11-02  
**Status:** Accepted

**Context:**
System components need to communicate efficiently with low latency. Trading decisions must flow from market data → strategy → risk management → execution with proper decoupling.

**Decision:**
Implement event-driven architecture using Redis Streams for inter-component communication.

**Consequences:**
- ✅ Low-latency message passing suitable for trading
- ✅ Natural decoupling between system components
- ✅ Built-in persistence and replay capabilities
- ✅ Simple pub/sub semantics with consumer groups
- ❌ Additional complexity compared to direct function calls
- ❌ Redis becomes critical system dependency

**Alternatives Considered:**
- **Direct function calls**: Simpler but creates tight coupling
- **RabbitMQ**: More features but higher latency and complexity
- **Apache Kafka**: Excellent for high throughput but overkill for single-node system

### 8.4 ADR-004: Idempotent Order Operations via UUID4 client_order_id (T-007)

**Date:** 2025-11-05  
**Status:** Accepted

**Context:**
Network failures and retries can create duplicate orders without idempotency safeguards. Each retry could place a second order with identical parameters, creating multiple fills and exposing portfolio to unintended risk.

**Decision:**
Generate UUID4 client_order_id on Order creation; use same ID for all retries. Binance API deduplicates server-side based on client_order_id.

**Consequences:**
- ✅ Automatic duplicate prevention without custom deduplication logic
- ✅ Leverages native Binance API idempotency support
- ✅ Simple to implement (one-time UUID generation)
- ✅ Audit trail: each order has unique identifier across retries
- ❌ Relies on Binance API implementation; incompatible with other exchanges
- ❌ No deduplication if Binance API changes behavior

**Alternatives Considered:**
- **Manual deduplication**: Track orders by (symbol, side, quantity); reject duplicates in code
- **Distributed transaction IDs**: Coordinate across multiple services (overengineered)
- **No idempotency**: Accept duplicate risk (unacceptable for trading)

### 8.5 ADR-005: Polling-Based Order Status vs. WebSocket (T-007)

**Date:** 2025-11-05  
**Status:** Accepted

**Context:**
ExecutionEngine needs to track order status until filled/cancelled. Options: WebSocket (event-driven, lower latency) vs. REST polling (simpler, deterministic latency).

**Decision:**
Use polling-based order status with 100ms intervals and 50s timeout, achieving <500ms SLO for typical trades.

**Rationale:**
- Binance API rate limit: 1200 req/min ≈ 20 req/sec, polling at 100ms (10 req/sec) is well within limit
- 100ms poll interval + RPC latency ≈ 200ms typical; 50s timeout covers order lifecycle
- Simpler than maintaining separate WebSocket connection
- Synchronous latency bound: max poll is 100ms vs. unknown latency from WebSocket

**Consequences:**
- ✅ Simpler implementation (REST vs. persistent WebSocket)
- ✅ Predictable latency (bounded by poll interval)
- ✅ No persistent connection management overhead
- ✅ Works with existing RateLimiter
- ❌ Higher latency than real-time WebSocket events (~50-200ms higher)
- ❌ API call overhead on every poll (mitigated by batching for multi-order scenarios)

**Alternatives Considered:**
- **WebSocket subscription**: Real-time fill notifications, but ~200ms higher implementation complexity
- **Webhook callbacks**: Requires inbound connectivity, unsuitable for local dev
- **Binance Account Events Stream**: More complex, overkill for single-order tracking

**Migration path:** Post-MVP, can upgrade to WebSocket if latency target decreases to <100ms

### 8.6 ADR-006: Spot Margin Trading for Short Positions (T-007)

**Date:** 2025-11-05  
**Status:** Accepted

**Context:**
Pairs trading strategy requires short positions on undervalued assets. Options: Futures perpetual contracts (leverage-based) vs. Spot margin (borrow/repay).

**Decision:**
Use spot margin trading with automated borrow/repay operations for short positions.

**Rationale:**
- Simpler operational complexity: borrow asset → sell → repay (vs. perpetual contract management)
- Lower liquidation risk: no margin calls or forced position closure at unfavorable prices
- Natural pairs trading workflow: long one asset via margin, short other asset
- Easier compliance: spot trading regulations simpler than derivatives

**Consequences:**
- ✅ Natural workflow for pairs trading (long/short legs)
- ✅ No liquidation risk or margin calls
- ✅ Simpler accounting and compliance
- ✅ Lower operational complexity
- ❌ Interest costs on borrowed assets (offset by arbitrage profit)
- ❌ Borrow availability varies by asset (Binance controls borrowable amounts)

**Alternatives Considered:**
- **Futures perpetuals**: Higher leverage but liquidation risk and complexity
- **Cross-margin**: Higher borrowing limits but more complex accounting
- **Spot cash only**: No short positions, limited strategy scope

### 8.7 ADR-007: RiskManager as Pre-Order Validation Gate (T-007)

**Date:** 2025-11-05  
**Status:** Accepted

**Context:**
ExecutionEngine must enforce portfolio constraints before placing orders. Options: RiskManager gating (external validation) vs. embedded risk logic in ExecutionEngine.

**Decision:**
RiskManager validation as mandatory pre-order gate: execute_signal() calls risk_manager.validate_signal() before order placement. No order placed without approval.

**Consequences:**
- ✅ Clean separation: Strategy generates signals, Risk validates, Execution places orders
- ✅ Centralized risk logic: all risk rules in one place, easier to audit
- ✅ Fail-safe: if RiskManager unavailable, circuit breaker stops all trading (safe state)
- ✅ Audit trail: all rejections logged with reason
- ❌ Additional latency: validation adds 10-50ms to order placement
- ❌ Tight coupling: ExecutionEngine depends on RiskManager availability

**Alternatives Considered:**
- **Embedded risk logic**: ExecutionEngine validates directly (tightly coupled, harder to maintain)
- **Async risk validation**: Risk check runs in background (dangerous: order placed before validation)
- **No pre-order validation**: Risk checks post-trade only (unacceptable: exposes portfolio during window)


---

## 9. Coding Standards

### 9.1 Language-Specific Conventions

**Naming:**
- Classes: PascalCase (`StrategyEngine`, `RiskManager`)
- Functions/methods: snake_case (`calculate_position_size`, `place_order`)
- Variables: snake_case (`current_price`, `portfolio_balance`)
- Constants: UPPER_SNAKE_CASE (`MAX_POSITION_SIZE`, `API_TIMEOUT`)
- Private fields: Leading underscore (`_internal_state`, `_api_client`)

**Language features:**
- ✅ Use: Type hints for all function signatures and class attributes
- ✅ Use: Async/await for all I/O operations
- ✅ Use: Dataclasses or Pydantic models for data structures
- ✅ Use: Context managers for resource management
- ❌ Avoid: `from module import *` (explicit imports only)
- ❌ Avoid: Bare except clauses (`except Exception:` minimum)

**Formatting:**
- Black code formatter with line length 88 characters
- isort for import sorting with black compatibility
- flake8 linting with E203, W503 disabled for black compatibility

### 9.2 Comments & Documentation

**Comment when:**
- ✅ Complex trading algorithms and mathematical formulas
- ✅ Risk management logic and threshold explanations
- ✅ API rate limiting and retry strategies
- ✅ Business logic that isn't obvious from code
- ❌ Self-explanatory variable assignments or simple operations

**Documentation format:**
- Public APIs: Google-style docstrings with type information
- Inline: Brief comments explaining rationale for non-obvious decisions

**Example:**
```python
async def calculate_pairs_signal(
    self, symbol1: str, symbol2: str, lookback_period: int = 20
) -> Optional[TradeSignal]:
    """Calculate pairs trading signal based on price spread deviation.
    
    Args:
        symbol1: Primary symbol in the pair (e.g., 'BTCUSDT')
        symbol2: Secondary symbol for spread calculation (e.g., 'ETHUSDT')
        lookback_period: Number of periods for spread statistics
        
    Returns:
        TradeSignal if spread exceeds threshold, None otherwise
        
    Raises:
        InsufficientDataError: If less than lookback_period data available
    """
```

### 9.3 Git Commit Messages

**Format:** Conventional Commits

```
<type>(<scope>): <subject>

<body>

<footer>
```

**Types:**
- `feat`: New trading features or strategy implementations
- `fix`: Bug fixes in trading logic or system components
- `docs`: Documentation updates
- `refactor`: Code improvements without functionality changes
- `test`: Adding or updating tests
- `perf`: Performance optimizations

**Examples:**
```
feat(strategy): implement mean reversion strategy for crypto pairs

Add statistical arbitrage strategy based on Bollinger Bands and z-score
analysis. Includes position sizing and stop-loss mechanisms.

Closes #123

fix(risk): prevent position size exceeding portfolio limit

Risk manager now validates total exposure before approving new trades.
Previously could exceed limits during rapid signal generation.

Fixes #456
```

---

## 10. Extensibility & Future Work

### 10.1 Extension Points

**Designed for extension:**
- **Strategy plugins**: Abstract base class allows new strategies without core changes
- **Risk rules**: Configurable risk validators can be added via plugin system  
- **Data sources**: Support multiple exchanges through standardized collector interface
- **Notification channels**: Alert system supports pluggable notification providers

**How to extend:**
- Inherit from `BaseStrategy` class and implement required methods
- Add new risk validators by implementing `RiskRule` interface
- Create exchange-specific collectors implementing `DataCollector` protocol

**Planned extensions:**
- Multi-exchange arbitrage strategies
- Machine learning-based signal generation
- Options strategies for advanced hedging
- Real-time portfolio optimization

### 10.2 Tech Debt Tracking

**Document debt:**
- In code: `# TODO(T-XXX): Description of technical debt`
- In tracker.md: Tasks with type "tech-debt" and priority assignment
- In handoff.md: If debt blocks future development (per methodology.md §4)

**Review cadence:** Weekly tech debt review during team planning

**Priority criteria:**
- High: Blocks new feature development or creates security risk
- Medium: Impacts performance or maintainability
- Low: Code quality improvements, documentation gaps

---

## 11. Changelog

| Date | Version | Changes | Author |
|------|---------|---------|--------|
| 2025-11-09 | 1.3 | **CRITICAL SYNC**: Added T-014 (Atomic Pairs Trading) complete implementation details including: beta integration & reuse, time-based exit strategy, PortfolioManager pair tracking layer, 34-test suite (8 time-exit + 11 integration + 15 portfolio). Updated §1.2 architecture diagram for pair lifecycle. Enhanced §3.2 Strategy/Execution/Portfolio layers with complete implementations. Added T-014 test coverage to §3.3. Updated §4.3 with T-012 secrets management. Expanded §6.1 with T-010 40+ metrics catalog and dashboard details. | Ivan Hahanov |
| 2025-11-05 | 1.1 | Synced T-005 (Pairs Trading Strategy), T-006 (Risk Management), T-007 (Order Execution) implementations; expanded layer responsibilities; added signal flow diagram; added ADRs 004-007 | Ivan Hahanov |
| 2025-11-02 | 1.0 | Initial design document | Ivan Hahanov |

---

## Appendix A: Useful References

**Official Documentation:**
- Binance API: https://binance-docs.github.io/apidocs/spot/en/
- TimescaleDB: https://docs.timescale.com/
- FastAPI: https://fastapi.tiangolo.com/
- Redis Streams: https://redis.io/docs/data-types/streams/

**Security:**
- OWASP API Security Top 10: https://owasp.org/www-project-api-security/
- Cryptocurrency Security Best Practices: https://blog.trailofbits.com/

**Trading and Finance:**
- Quantitative Trading Strategies: Ernest Chan
- Algorithmic Trading: Jeffrey Bacidore
- Statistical Arbitrage: Andrew Pole

**Internal:**
- Project scope: docs/scope.md
- Methodology: methodology_prompt.md