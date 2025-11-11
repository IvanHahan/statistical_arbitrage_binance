# Project Scope

**Project:** Statistical Arbitrage Trading Bot (Binance)  
**Version:** 1.0  
**Last Updated:** 2025-11-11

---

## 1. Project Vision

Build a production-ready statistical arbitrage trading system for Binance (Futures and Spot markets) with event-driven architecture, robust risk management, and comprehensive observability.

---

## 2. Goals

### Goal 1: Client-Agnostic Execution Engine ✅ ACTIVE

**Objective:** Create a unified, extensible execution engine that can work with any exchange client (Futures, Spot, or future exchanges) through a well-defined abstraction layer.

**Why This Matters:**
- **Flexibility:** Support both Binance Futures and Spot markets with a single engine
- **Extensibility:** Easy to add new exchanges (Bybit, OKX, etc.) without rewriting core logic
- **Testability:** Mock clients for comprehensive testing without real API calls
- **Maintainability:** Single source of truth for execution logic reduces bugs

**Success Criteria:**
1. **Abstract Client Interface** (`IExchangeClient` protocol) defined with:
   - `place_order()` - Market/limit order placement
   - `cancel_order()` - Order cancellation
   - `get_order()` - Order status retrieval
   - `get_account_info()` - Account balance and positions
   - `get_symbol_info()` - Trading pair metadata (min notional, lot size, etc.)

2. **ExecutionEngine** class that:
   - Accepts any client implementing `IExchangeClient`
   - Validates configuration matches client type (e.g., futures needs leverage)
   - Executes multi-leg signals atomically
   - Rolls back partial fills automatically
   - Tracks execution metrics (latency, success rate)
   - Handles retries with exponential backoff

3. **Client Implementations:**
   - `BinanceFuturesClient` implements `IExchangeClient`
   - `BinanceSpotClient` implements `IExchangeClient`
   - Both use normalized data models from `src/infra/binance_clients/data_model.py`

4. **Configuration System:**
   - `ExecutionConfig` dataclass with:
     - `client_type: Literal["futures", "spot"]`
     - `order_timeout_seconds: int`
     - `max_retries: int`
     - `leverage_ratio: Optional[float]` (futures only)
     - `margin_mode: Optional[Literal["ISOLATED", "CROSSED"]]` (futures only)
   - Runtime validation that config matches client capabilities

5. **Testing:**
   - Unit tests with mock `IExchangeClient`
   - Integration tests with Binance Testnet (futures + spot)
   - Tests cover:
     - Single-leg execution
     - Multi-leg atomic execution
     - Partial fill rollback
     - Retry logic
     - Config validation errors

**Acceptance Criteria:**
- [ ] `IExchangeClient` protocol defined in `src/domain.py`
- [ ] `ExecutionEngine` in `src/execution/engine.py` works with any `IExchangeClient`
- [ ] `BinanceFuturesClient` refactored to implement `IExchangeClient`
- [ ] `BinanceSpotClient` refactored to implement `IExchangeClient`
- [ ] `ExecutionConfig` validates client-specific constraints
- [ ] Unit tests achieve >90% coverage for `ExecutionEngine`
- [ ] Integration tests pass on Binance Testnet (both futures and spot)
- [ ] Documentation updated with example usage for both client types

**Non-Goals (Out of Scope):**
- Advanced order types (stop-loss, take-profit, trailing stops) - future iteration
- Multi-exchange routing - future iteration
- Order book depth analysis - future iteration

**Dependencies:**
- Existing `BinanceFuturesClient` and `BinanceSpotClient` in `src/infra/binance_clients/`
- Data models in `src/infra/binance_clients/data_model.py`
- Redis Streams for publishing execution results

**Estimated Effort:** 2-3 sessions

---

## 3. Future Goals (Backlog)

### Goal 2: Market Data Collection Layer
- Configurable collectors for futures/spot markets
- Ticker normalization and publishing to Redis Streams

### Goal 3: Strategy Framework
- Base strategy protocol
- Pairs trading strategy implementation
- Signal generation and validation

### Goal 4: Position & Risk Management
- Position Manager (stateful, DB-backed)
- Risk Manager (market-driven monitoring)
- P&L tracking and reporting

### Goal 5: Observability & Operations
- Prometheus metrics integration
- Grafana dashboards
- Alerting and monitoring

---

## 4. Out of Scope

- Machine learning models (planned for future)
- Options trading (planned for future)
- Multi-exchange aggregation (planned for future)
- Web UI dashboard (planned for future)
- Mobile app (not planned)

---

## 5. Constraints

**Technical:**
- Python 3.11+
- PostgreSQL for state persistence
- Redis for caching and streams
- Docker for deployment

**Business:**
- Binance API rate limits (1200 req/min, 300 orders/10sec)
- Minimum order notional requirements
- Commission structure (0.02% maker, 0.04% taker)

**Operational:**
- Target latency: <1s end-to-end
- Maximum position count: 10 concurrent pairs
- Maximum capital per position: configurable
- Stop loss: 5% per position

---

## 6. Success Metrics

**Goal 1 Metrics:**
- Execution success rate: >99%
- Rollback success rate: 100%
- Average execution latency: <500ms (p99)
- Test coverage: >90%
- Zero production incidents from execution engine

**Project-Level Metrics (Future):**
- Sharpe ratio: >1.5
- Maximum drawdown: <10%
- Win rate: >55%
- System uptime: >99.5%
