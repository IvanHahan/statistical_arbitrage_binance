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

```python
# collectors/market_data.py
class MarketDataCollector:
    def __init__(self, client: BinanceClient, publisher: StreamPublisher, symbols: List[str]):
        self.client = client
        self.publisher = publisher
        self.symbols = symbols
    
    async def on_ticker(self, raw_ticker: dict):
        # Normalize exchange-specific format
        market_data = MarketData(
            symbol=raw_ticker['symbol'],
            bid=float(raw_ticker['bid']),
            ask=float(raw_ticker['ask']),
            last=float(raw_ticker['last']),
            volume=float(raw_ticker['volume']),
            timestamp=int(raw_ticker['timestamp']),
            source=self.client.source_name
        )
        # Publish to Redis Stream
        await self.publisher.publish('market:futures:tickers', market_data)
```

### Strategy Layer (Stateless)

**PairArbitrageStrategy:**
- Spread = price_A - hedge_ratio × price_B
- Z-score = (spread - mean) / std
- Entry: |z| > threshold, Exit: |z| < threshold
- Output: `Signal(OPEN/CLOSE)` with multi-leg support → `signals:pair_arbitrage`

```python
# strategies/pairs_trading.py
class PairArbitrageStrategy:
    def __init__(self, config: dict, publisher: StreamPublisher):
        self.pair_a = config['pair_a']
        self.pair_b = config['pair_b']
        self.entry_z = config['entry_z_score']
        self.exit_z = config['exit_z_score']
        self.publisher = publisher
        self.prices = {}  # In-memory price cache
    
    async def on_market_data(self, data: MarketData) -> Optional[Signal]:
        self.prices[data.symbol] = data.last
        
        if self.pair_a not in self.prices or self.pair_b not in self.prices:
            return None
        
        # Calculate spread & z-score
        spread = self.prices[self.pair_a] - self.hedge_ratio * self.prices[self.pair_b]
        z_score = (spread - self.mean) / self.std
        
        # Generate signal
        if abs(z_score) > self.entry_z and not self.in_position:
            signal = Signal(
                signal_id=uuid4(),
                strategy=StrategyMetadata(strategy_id='pair_btc_eth', strategy_type='pair_arbitrage'),
                signal_type='OPEN',
                legs=[
                    TradeLeg(symbol=self.pair_a, side='BUY' if z_score > 0 else 'SELL', target_size_usd=10000),
                    TradeLeg(symbol=self.pair_b, side='SELL' if z_score > 0 else 'BUY', target_size_usd=10000)
                ],
                confidence=min(abs(z_score) / self.entry_z, 1.0),
                metadata={'z_score': z_score}
            )
            await self.publisher.publish('signals:pair_arbitrage', signal)
            return signal
        
        return None
```

### Signal Validator (Stateful)
Pre-execution validation: max pairs, capital limits, cooldowns, correlation.
- Queries Position Manager for state
- Output: `VALIDATED_SIGNAL` or `REJECTION`

```python
# validators/signal_validator.py
class SignalValidator:
    def __init__(self, config: dict, position_manager: IPositionManager, publisher: StreamPublisher):
        self.max_pairs = config['max_pairs']
        self.max_capital = config['max_capital_usd']
        self.cooldown_seconds = config['cooldown_seconds']
        self.position_manager = position_manager
        self.publisher = publisher
        self.last_signal_time = {}  # strategy_id -> timestamp
    
    async def validate(self, signal: Signal) -> bool:
        # Check active position count
        active_positions = await self.position_manager.get_active_positions(signal.strategy.strategy_id)
        if len(active_positions) >= self.max_pairs:
            logger.warning(f"Max pairs limit reached: {len(active_positions)}/{self.max_pairs}")
            return False
        
        # Check capital limits
        total_exposure = sum(leg.target_size_usd for leg in signal.legs)
        if total_exposure > self.max_capital:
            logger.warning(f"Capital limit exceeded: {total_exposure}/{self.max_capital}")
            return False
        
        # Check cooldown
        last_time = self.last_signal_time.get(signal.strategy.strategy_id, 0)
        if (signal.timestamp - last_time) < self.cooldown_seconds * 1000:
            logger.warning(f"Cooldown active for {signal.strategy.strategy_id}")
            return False
        
        # All checks passed
        self.last_signal_time[signal.strategy.strategy_id] = signal.timestamp
        await self.publisher.publish('signals:validated', signal)
        return True
```

### Execution Engine (Stateless)
Single unified engine configurable by client type (Futures/Spot).
- Client-agnostic abstraction over BinanceFuturesClient or BinanceSpotClient
- Atomic multi-leg execution, rollback on partial fills
- Order lifecycle: retries, timeouts, partial fill handling
- Configuration determines futures-specific params (leverage, margin mode) or spot behavior

```python
# execution/engine.py
class ExecutionEngine:
    def __init__(self, client: BinanceClient, config: ExecutionConfig, publisher: StreamPublisher):
        """
        Args:
            client: BinanceFuturesClient or BinanceSpotClient
            config: Execution configuration (contains client_type, leverage_ratio, etc.)
            publisher: Redis stream publisher
        """
        self.client = client
        self.config = config
        self.publisher = publisher
        self._validate_config()
    
    def _validate_config(self):
        """Validate config matches client type"""
        if self.config.client_type == "futures":
            assert self.config.leverage_ratio is not None, "Futures requires leverage_ratio"
            assert self.config.margin_mode in ["ISOLATED", "CROSSED"], "Invalid margin mode"
        elif self.config.client_type == "spot":
            assert self.config.leverage_ratio is None, "Spot does not support leverage"
    
    async def execute(self, signal: Signal) -> ExecutionResult:
        execution_id = str(uuid4())
        filled_orders = []
        
        try:
            # Execute all legs atomically
            for idx, leg in enumerate(signal.legs):
                order = await self._execute_leg(leg, idx)
                filled_orders.append(order)
            
            # All legs successful
            result = ExecutionResult(
                execution_id=execution_id,
                signal_id=signal.signal_id,
                success=True,
                orders=filled_orders,
                total_latency_ms=sum(o.latency_ms for o in filled_orders)
            )
        except Exception as e:
            # Rollback all filled orders
            logger.error(f"Execution failed, rolling back {len(filled_orders)} orders")
            await self._rollback(filled_orders)
            
            result = ExecutionResult(
                execution_id=execution_id,
                signal_id=signal.signal_id,
                success=False,
                orders=filled_orders,
                error=str(e),
                total_latency_ms=0
            )
        
        await self.publisher.publish('execution:results', result)
        return result
    
    async def _execute_leg(self, leg: TradeLeg, idx: int) -> OrderInfo:
        # Build order params based on client type
        order_params = {
            'symbol': leg.symbol,
            'side': leg.side,
            'quantity': leg.target_size_usd / leg.expected_price,
        }
        
        # Add futures-specific params
        if self.config.client_type == "futures":
            order_params['leverage'] = self.config.leverage_ratio
            order_params['margin_mode'] = self.config.margin_mode
        
        # Place market order with retries
        order = await self.client.place_order(**order_params)
        return OrderInfo(leg_index=idx, symbol=leg.symbol, ...)
    
    async def _rollback(self, filled_orders: List[OrderInfo]):
        """Reverse all filled orders"""
        for order in filled_orders:
            await self.client.place_order(
                symbol=order.symbol,
                side='SELL' if order.side == 'BUY' else 'BUY',
                quantity=order.filled_qty
            )
```

**Config:**
```python
# Futures configuration
ExecutionConfig(
    client_type="futures",
    order_timeout_seconds=30,
    max_retries=3,
    leverage_ratio=3.0,
    margin_mode="ISOLATED"
)

# Spot configuration
ExecutionConfig(
    client_type="spot",
    order_timeout_seconds=30,
    max_retries=3,
    leverage_ratio=None,
    margin_mode=None
)
```

### Position Manager (Stateful)
Single source of truth for positions.
- **Storage:** PostgreSQL (ACID), Redis cache (fast lookups)
- **Operations:** Create on execution success, close on exit, track P&L
- **Interface:** Query for active positions (Signal Validator, Risk Manager)

```python
# managers/position.py
class PositionManager:
    def __init__(self, db: Database, cache: RedisClient):
        self.db = db
        self.cache = cache
    
    async def create_position(self, execution_result: ExecutionResult) -> Position:
        position = Position(
            position_id=str(uuid4()),
            strategy=execution_result.strategy,
            legs=[PositionLeg(
                symbol=order.symbol,
                side='LONG' if order.side == 'BUY' else 'SHORT',
                entry_price=order.avg_price,
                quantity=order.filled_qty
            ) for order in execution_result.orders],
            entry_time=datetime.now(),
            status='OPEN'
        )
        
        # Write to DB (source of truth)
        await self.db.insert_position(position)
        
        # Cache for fast lookups
        await self.cache.set(f"position:{position.position_id}", position, ttl=3600)
        
        return position
    
    async def get_active_positions(self, strategy_id: str) -> List[Position]:
        # Try cache first
        cached = await self.cache.get(f"positions:active:{strategy_id}")
        if cached:
            return cached
        
        # Fallback to DB
        positions = await self.db.query_positions(strategy_id=strategy_id, status='OPEN')
        await self.cache.set(f"positions:active:{strategy_id}", positions, ttl=60)
        return positions
    
    async def close_position(self, position_id: str, execution_result: ExecutionResult):
        # Update DB
        await self.db.update_position(position_id, status='CLOSED', close_time=datetime.now())
        
        # Invalidate cache
        await self.cache.delete(f"position:{position_id}")
```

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

```python
# managers/risk.py
class RiskManager:
    def __init__(self, config: dict, position_manager: IPositionManager, publisher: StreamPublisher):
        self.stop_loss_pct = config['stop_loss_pct']
        self.max_drawdown_usd = config['max_drawdown_usd']
        self.position_manager = position_manager
        self.publisher = publisher
        self.current_prices = {}  # symbol -> price
    
    async def on_market_data(self, data: MarketData):
        self.current_prices[data.symbol] = data.last
        
        # Get all active positions
        positions = await self.position_manager.get_active_positions(strategy_id=None)
        
        for position in positions:
            # Calculate unrealized P&L
            unrealized_pnl = self._calculate_pnl(position)
            
            # Check stop loss
            entry_value = sum(leg.entry_price * leg.quantity for leg in position.legs)
            if unrealized_pnl < -entry_value * self.stop_loss_pct:
                await self._emit_force_close(
                    position.position_id,
                    reason='stop_loss_breach',
                    metadata={'unrealized_pnl': unrealized_pnl, 'threshold': -entry_value * self.stop_loss_pct}
                )
            
            # Check drawdown
            if abs(unrealized_pnl) > self.max_drawdown_usd:
                await self._emit_force_close(
                    position.position_id,
                    reason='max_drawdown_breach',
                    metadata={'unrealized_pnl': unrealized_pnl, 'threshold': self.max_drawdown_usd}
                )
    
    def _calculate_pnl(self, position: Position) -> float:
        pnl = 0.0
        for leg in position.legs:
            current_price = self.current_prices.get(leg.symbol)
            if not current_price:
                continue
            
            if leg.side == 'LONG':
                pnl += (current_price - leg.entry_price) * leg.quantity
            else:  # SHORT
                pnl += (leg.entry_price - current_price) * leg.quantity
        
        return pnl
    
    async def _emit_force_close(self, position_id: str, reason: str, metadata: dict):
        signal = RiskSignal(
            signal_id=str(uuid4()),
            signal_type='FORCE_CLOSE',
            position_id=position_id,
            reason=reason,
            metadata=metadata,
            priority='HIGH'
        )
        await self.publisher.publish('signals:risk_manager', signal)
```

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

### Domain Models

Core data models defined in `src/domain.py` using Pydantic for validation and serialization:

```python
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

class Order(BaseModel):
    """Represents a trading order with execution details."""
    symbol: str
    side: Literal["BUY", "SELL"]
    qty: Optional[float] = None  # Quantity to trade
    quote_qty: Optional[float] = None  # Quote amount for the trade
    order_type: Literal["limit", "market"]
    price: Optional[float] = None  # Required for limit orders
    client_order_id: str  # GUID for idempotency (auto-generated)
    status: Literal["NEW", "FILLED", "PARTIAL", "CANCELED", "REJECTED"] = "NEW"
    order_id: Optional[str] = None  # Exchange-assigned order ID
    filled_qty: float = 0.0
    avg_price: float = 0.0
    commission: float = 0.0
    latency_ms: int = 0
    market: Literal["spot", "futures"] = "futures"

class TradeLeg(BaseModel):
    """Represents a single leg of a multi-leg trade signal."""
    symbol: str
    side: Literal["BUY", "SELL"]
    target_size_usd: float  # Target position size in USD
    expected_price: float = 1.0  # Used to calculate quantity from USD amount

class StrategyMetadata(BaseModel):
    """Metadata about the strategy that generated a signal."""
    strategy_id: str
    strategy_type: str  # e.g., 'pair_arbitrage'

class Signal(BaseModel):
    """Trading signal with multi-leg support.
    
    Represents a complete trade opportunity that may require multiple legs
    (e.g., buy one symbol, sell another for pair arbitrage).
    """
    signal_id: str
    strategy: StrategyMetadata
    signal_type: Literal["OPEN", "CLOSE", "FORCE_CLOSE", "REBALANCE"]
    legs: List[TradeLeg]  # Atomic multi-leg execution
    confidence: float = Field(ge=0.0, le=1.0)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    timestamp: int  # Milliseconds since epoch (auto-generated)

class ExecutionResult(BaseModel):
    """Result of executing a signal across all legs.
    
    Tracks success/failure and all filled orders for audit and position tracking.
    """
    execution_id: str
    signal_id: str
    success: bool
    orders: List[Order]  # List of filled OrderInfo for each leg
    total_latency_ms: int
    error: Optional[str] = None
    timestamp: int  # Milliseconds since epoch (auto-generated)

class SymbolInfo(BaseModel):
    """Information about a trading symbol."""
    symbol: str
    base_asset_precision: int
    quantity_precision: int
    quote_precision: int
    price_precision: int
    lot_size_filter: "LotSizeFilter"

class LotSizeFilter(BaseModel):
    """Lot size filter for a trading symbol."""
    min_qty: float
    max_qty: float
    step_size: float
```

**Key Design Decisions:**
- **Pydantic Models:** All domain models use Pydantic for automatic validation, serialization, and JSON schema generation.
- **Timestamps in Milliseconds:** All timestamp fields are in milliseconds since epoch for consistency with Binance API.
- **Multi-leg Signals:** `Signal.legs` enables atomic execution of complex strategies (pair arbitrage, triangular arbitrage, etc.).
- **Order and ExecutionResult:** Separate concerns—`Order` represents individual orders, `ExecutionResult` tracks the outcome of atomic multi-leg execution.
- **Confidence Scoring:** All signals include a 0.0-1.0 confidence score for risk management and strategy backtesting.

**Usage Example:**
```python
# Creating a pair arbitrage signal
signal = Signal(
    signal_id=str(uuid.uuid4()),
    strategy=StrategyMetadata(strategy_id="pair_btc_eth", strategy_type="pair_arbitrage"),
    signal_type="OPEN",
    legs=[
        TradeLeg(symbol="BTCUSDT", side="BUY", target_size_usd=10000, expected_price=43250.0),
        TradeLeg(symbol="ETHUSDT", side="SELL", target_size_usd=10000, expected_price=2845.0),
    ],
    confidence=0.85,
    metadata={"z_score": 2.7, "spread": 125.3}
)

# After execution
result = ExecutionResult(
    execution_id=str(uuid.uuid4()),
    signal_id=signal.signal_id,
    success=True,
    orders=[
        Order(symbol="BTCUSDT", side="BUY", qty=0.231, order_type="market", 
              filled_qty=0.231, avg_price=43251.0, commission=0.00023, latency_ms=450, market="futures"),
        Order(symbol="ETHUSDT", side="SELL", qty=3.51, order_type="market",
              filled_qty=3.51, avg_price=2845.5, commission=0.0035, latency_ms=480, market="futures"),
    ],
    total_latency_ms=480
)
```

---

## 7. Position & Risk Management

**Position State Models** (tracked in Position Manager):
- **Position:** Aggregates multiple legs from an execution, tracks entry/exit, P&L
- **PositionLeg:** Individual leg state (symbol, side, entry_price, quantity, P&L)
- **RiskSignal:** Emitted by Risk Manager for stop loss, drawdown, or circuit breaker breaches

---

## 8. Error Handling

| Error | Mitigation |
|-------|-----------|
| WebSocket disconnect | Exponential backoff, circuit breaker (3 failures/5min), REST fallback |
| Partial fills | Rollback filled leg, emit failure, alert on rollback failure |
| DB unavailable | Stop trading if >30s down, reconcile cache from DB on recovery |
| Redis lag | Monitor XPENDING, alert if >10s, scale consumers |
| Invalid signals | Schema validation (Pydantic), reject malformed, dry-run mode |

---

## 9. Security

- **API Keys:** AWS Secrets Manager (prod), .env (dev), 90-day rotation, IP whitelist
- **Validation:** Max order size, min notional, symbol validation
- **Logging:** Never log keys, append-only audit, 7-year retention

---

## 10. Performance

**Latency Targets (p99):**
- Market ingestion: <50ms | Signal gen: <100ms | Validation: <50ms | Execution: <500ms
- End-to-end: <1000ms

**Throughput:** 100 updates/sec (market), 1-10 signals/min, 1 order/sec

**Scaling:**
- Horizontal: Collectors, strategies (stateless)
- Vertical: Position Manager, PostgreSQL (read replicas)

---

## 11. Project Structure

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
│   │   └── engine.py           # Single configurable engine (futures/spot)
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

## 12. Module Responsibilities

| Module | Responsibility | Stateful? |
|--------|---------------|-----------|
| `domain.py` | Core domain models & protocols | No |
| `collectors/` | Market data ingestion & normalization | No |
| `strategies/` | Signal generation | No |
| `validators/` | Pre-execution validation (max pairs, capital, cooldowns) | Yes |
| `execution/engine.py` | Single configurable order execution (futures/spot, atomic) | No |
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

## 13. Observability

**Prometheus Metrics:**
- Counters: `signals_generated_total`, `orders_executed_total`, `positions_opened_total`
- Histograms: `execution_latency_seconds`, `strategy_calculation_duration`
- Gauges: `active_positions`, `unrealized_pnl_usd`

**Grafana Dashboards:**
- Trading Overview (positions, P&L, win rate)
- System Performance (latency, throughput, errors)

---

## 14. Risks & Future Work

**Key Risks:**
- Exchange downtime → Multi-exchange support (future)
- Correlation breakdown → Real-time monitoring, auto-pause
- Config errors → Validation, staging tests

**Future Enhancements:**
- Advanced strategies (ML-based signals, options spreads)
- Performance (ClickHouse for analytics, GPU acceleration)
- Risk (VaR calculations, stress testing, dynamic sizing)
- Ops (Web dashboard, Telegram alerts, automated reporting)
