"""FastAPI application entry point with health check endpoint."""

import asyncio
import os
from datetime import datetime
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, generate_latest

from src.collectors import MarketDataCollector
from src.data.db import close_db, get_db_pool, init_db
from src.data.redis_client import close_redis, get_redis_client, init_redis
from src.execution.binance_future_client import BinanceFuturesClient
from src.monitoring import metrics
from src.portfolio.portfolio_manager import PortfolioManager
from src.trading.signal_consumer import SignalConsumer
from src.utils.config import DatabaseConfig
from src.utils.logging import configure_logging, logger

__all__ = ["metrics"]

configure_logging(
    verbosity=os.getenv("LOG_LEVEL", "INFO"),
    debug=os.getenv("DEBUG", "false").lower() == "true",
    log_dir="./logs/",
)

# Initialize FastAPI app
app = FastAPI(
    title="Statistical Arbitrage Trading System",
    description="Automated trading system for Binance statistical arbitrage",
    version="0.1.0",
)

# Global instances
_collector: Optional[MarketDataCollector] = None
_portfolio_manager: Optional[PortfolioManager] = None
_signal_consumer: Optional[SignalConsumer] = None
_strategy: Optional[object] = None  # Trading strategy instance


def get_collector() -> Optional[MarketDataCollector]:
    """Get the global market data collector instance."""
    return _collector


def set_collector(collector: MarketDataCollector) -> None:
    """Set the global market data collector instance."""
    global _collector
    _collector = collector


def get_portfolio_manager() -> Optional[PortfolioManager]:
    """Get the global portfolio manager instance."""
    return _portfolio_manager


def set_portfolio_manager(pm: PortfolioManager) -> None:
    """Set the global portfolio manager instance."""
    global _portfolio_manager
    _portfolio_manager = pm


def get_strategy() -> Optional[object]:
    """Get the global trading strategy instance."""
    return _strategy


def set_strategy(strategy: object) -> None:
    """Set the global trading strategy instance."""
    global _strategy
    _strategy = strategy


def get_signal_consumer() -> Optional[SignalConsumer]:
    """Get the global signal consumer instance."""
    return _signal_consumer


def set_signal_consumer(consumer: SignalConsumer) -> None:
    """Set the global signal consumer instance."""
    global _signal_consumer
    _signal_consumer = consumer


async def _init_db_with_retry(
    config: DatabaseConfig, max_retries: int = 30, delay: int = 1
):
    """Initialize database with exponential backoff retry logic.

    Args:
        config: Database configuration
        max_retries: Maximum number of retry attempts
        delay: Initial delay in seconds
    """
    for attempt in range(max_retries):
        try:
            logger.info(f"Database initialization attempt {attempt + 1}/{max_retries}")
            await init_db(config)
            logger.info("Database initialized successfully")
            return
        except Exception as e:
            if attempt < max_retries - 1:
                wait_time = delay * (2 ** min(attempt, 5))
                logger.warning(
                    f"Database connection failed (attempt {attempt + 1}): {e}. "
                    f"Retrying in {wait_time}s..."
                )
                await asyncio.sleep(wait_time)
            else:
                logger.error(
                    f"Failed to initialize database after {max_retries} attempts: {e}"
                )
                raise


async def _init_redis_with_retry(max_retries: int = 10, delay: int = 1):
    """Initialize Redis with retry logic.

    Args:
        max_retries: Maximum number of retry attempts
        delay: Initial delay in seconds
    """
    redis_host = os.getenv("REDIS_HOST", "localhost")
    redis_port = int(os.getenv("REDIS_PORT", "6379"))
    redis_db = int(os.getenv("REDIS_DB", "0"))
    redis_password = os.getenv("REDIS_PASSWORD")

    for attempt in range(max_retries):
        try:
            logger.info(f"Redis initialization attempt {attempt + 1}/{max_retries}")
            success = await init_redis(
                host=redis_host,
                port=redis_port,
                db=redis_db,
                password=redis_password if redis_password else None,
            )
            if success:
                logger.info("Redis initialized successfully")
                return
            else:
                raise Exception("Redis connection failed")
        except Exception as e:
            if attempt < max_retries - 1:
                wait_time = delay * (2 ** min(attempt, 4))
                logger.warning(
                    f"Redis connection failed (attempt {attempt + 1}): {e}. "
                    f"Retrying in {wait_time}s..."
                )
                await asyncio.sleep(wait_time)
            else:
                logger.warning(
                    f"Failed to initialize Redis after {max_retries} attempts: {e}"
                )
                logger.warning("Redis optional; collector will work without it")


@app.on_event("startup")
async def startup_event():
    """Initialize database pool and portfolio manager on startup."""
    config = DatabaseConfig()
    try:
        await _init_db_with_retry(config)
    except Exception as e:
        print(f"Failed to initialize database: {e}")
        raise

    # Initialize Redis (optional)
    await _init_redis_with_retry()

    # Initialize portfolio manager with $100,000 starting capital
    # In production, this would come from account balance or config
    try:
        db_pool = await get_db_pool()
        redis_client = await get_redis_client()
        pm = PortfolioManager(
            initial_balance=100000.0,
            redis_client=redis_client,
            db_pool=db_pool,
        )
        set_portfolio_manager(pm)
        logger.info("Portfolio manager initialized with $100,000 starting capital")
    except Exception as e:
        logger.error(f"Failed to initialize portfolio manager: {e}")
        # Don't fail startup, portfolio manager is optional

    # Initialize market data collector
    try:
        from src.execution.binance_future_client import (
            CircuitBreakerConfig,
            RateLimitConfig,
            RetryConfig,
        )
        from src.utils.config import BinanceConfig, TradingConfig, get_config

        # Load full system config (includes YAML settings)
        system_config = get_config()
        trading_config = system_config.trading
        binance_config = BinanceConfig()
        symbols = trading_config.symbols

        # Create BinanceClient with proper configuration
        binance_client = BinanceFuturesClient(
            api_key=binance_config.api_key,
            secret_key=binance_config.secret_key,
            testnet=binance_config.testnet,
            rate_limit_config=RateLimitConfig(**binance_config.rate_limiting),
            retry_config=RetryConfig(**binance_config.retry),
            circuit_breaker_config=CircuitBreakerConfig(
                **binance_config.circuit_breaker
            ),
        )

        # Initialize trading strategy
        strategy = None
        try:
            from src.strategies.pairs_trading import PairsStrategy

            # Get strategy config from system config (loaded from YAML)
            strategies_config = system_config.strategies or {}
            strategy_config = strategies_config.get("pairs_trading", {})
            if strategy_config.get("enabled", False):
                strategy = PairsStrategy(config=strategy_config)
                set_strategy(strategy)
                logger.info("Pairs trading strategy initialized")
            else:
                logger.info("Pairs trading strategy disabled in config")
        except Exception as e:
            logger.warning(f"Failed to initialize trading strategy: {e}")
            # Don't fail startup; strategy is optional

        collector = MarketDataCollector(
            symbols=symbols,
            binance_client=binance_client,
            redis_client=redis_client,
            strategy=strategy,
            # validator will be created with defaults by MarketDataCollector
        )
        set_collector(collector)

        # Start collector task
        asyncio.create_task(collector.start())
        logger.info(f"Market data collector initialized for symbols: {symbols}")

        # Initialize signal consumer for automated trading
        try:
            from src.execution.pair_trading_engine import (
                ExecutionConfig,
                FuturesExecutionEngine,
            )
            from src.risk.base_risk_manager import RiskConfig
            from src.risk.pair_trading_risk_manager import PairTradingRiskManager
            from src.trading.signal_consumer import SignalConsumer, SignalConsumerConfig

            # Check if trading is enabled
            trading_enabled = os.getenv("TRADING_ENABLED", "false").lower() == "true"
            if not trading_enabled:
                logger.warning(
                    "Trading is DISABLED (TRADING_ENABLED env var not set to true)"
                )

            risk_manager = PairTradingRiskManager(
                config=RiskConfig(
                    max_position_size=0.1,  # 10% of portfolio per position
                    min_signal_confidence=0.5,
                ),
                portfolio_manager=pm,  # Pass PortfolioManager instance
            )
            execution_engine = FuturesExecutionEngine(
                binance_client=binance_client,
                risk_manager=risk_manager,
                config=ExecutionConfig(
                    order_timeout_seconds=50,
                    margin_enabled=True,
                    auto_borrow=True,
                    position_size_usd=100.0,
                ),
                portfolio_manager=pm,
            )
            signal_consumer = SignalConsumer(
                redis_client=redis_client,
                execution_engine=execution_engine,
                consumer_config=SignalConsumerConfig(
                    enable_trading=trading_enabled,
                ),
            )

            set_signal_consumer(signal_consumer)

            # Start signal consumer task
            asyncio.create_task(signal_consumer.start())
            logger.info("Signal consumer initialized and started")
        except Exception as e:
            logger.error(f"Failed to initialize signal consumer: {e}")
            # Don't fail startup; signal consumer can be started manually

    except Exception as e:
        logger.error(f"Failed to initialize market data collector: {e}")
        # Don't fail startup, collector is optional but critical for trading


@app.on_event("shutdown")
async def shutdown_event():
    """Close database pool, Redis, collector, and signal consumer on shutdown."""
    signal_consumer = get_signal_consumer()
    if signal_consumer:
        try:
            await signal_consumer.stop()
            logger.info("Signal consumer stopped")
        except Exception as e:
            logger.error(f"Error stopping signal consumer: {e}")

    collector = get_collector()
    if collector:
        try:
            await collector.stop()
            logger.info("Market data collector stopped")
        except Exception as e:
            logger.error(f"Error stopping collector: {e}")

    await close_db()
    await close_redis()


@app.get("/health")
async def health_check():
    """Basic health check endpoint."""
    return {"status": "ok", "service": "trading-system"}


@app.get("/health/db")
async def health_check_db():
    """Database health check endpoint.

    Returns:
        {
            "status": "ok" | "error",
            "database": {
                "status": "ok" | "error",
                "latency_ms": float,
                "version": string
            }
        }
    """
    try:
        pool = await get_db_pool()
        db_health = await pool.health_check()

        return JSONResponse(
            {
                "status": "ok",
                "database": db_health,
            }
        )
    except Exception as e:
        return JSONResponse(
            {
                "status": "error",
                "database": {
                    "status": "error",
                    "message": str(e),
                },
            },
            status_code=503,
        )


@app.get("/health/collector")
async def health_check_collector():
    """Market data collector health check endpoint.

    Returns:
        {
            "status": "ok" | "error",
            "collector": {
                "running": bool,
                "symbols": List[str],
                "total_ticks_received": int,
                "total_ticks_stored": int,
                "total_anomalies_detected": int,
                "data_completeness_percent": float,
                "connection_state": str,
                "uptime_seconds": float,
                "last_update_ms": int
            }
        }
    """
    try:
        collector = get_collector()

        if not collector:
            return JSONResponse(
                {
                    "status": "error",
                    "collector": {
                        "status": "not_initialized",
                        "message": "Market data collector not initialized",
                    },
                },
                status_code=503,
            )

        metrics = collector.get_metrics()

        return JSONResponse(
            {
                "status": "ok",
                "collector": metrics,
            }
        )
    except Exception as e:
        return JSONResponse(
            {
                "status": "error",
                "collector": {
                    "status": "error",
                    "message": str(e),
                },
            },
            status_code=503,
        )


@app.get("/health/live")
async def health_live():
    """Kubernetes liveness probe.

    Indicates whether the process is running.
    Always returns 200 if the endpoint is reachable.

    Returns:
        {
            "status": "alive",
            "timestamp": ISO8601 string,
            "version": string
        }
    """
    return JSONResponse(
        {
            "status": "alive",
            "timestamp": datetime.utcnow().isoformat(),
            "version": "0.1.0",
        }
    )


@app.get("/health/ready")
async def health_ready():
    """Kubernetes readiness probe.

    Indicates whether all dependencies are available:
    - Database connectivity
    - Redis connectivity
    - Binance API reachability

    Returns 200 if ready, 503 if not ready.

    Returns:
        {
            "status": "ready" | "not_ready",
            "checks": {
                "database": "healthy" | "unhealthy: <error>",
                "redis": "healthy" | "unhealthy: <error>",
                "binance_api": "healthy" | "unhealthy: <error>"
            },
            "timestamp": ISO8601 string
        }
    """
    checks = {
        "database": "unknown",
        "redis": "unknown",
        "binance_api": "unknown",
    }

    # Check database connectivity
    try:
        db_pool = await get_db_pool()
        async with db_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        checks["database"] = "healthy"
    except Exception as e:
        checks["database"] = f"unhealthy: {type(e).__name__}"
        logger.warning(f"Database readiness check failed: {e}")

    # Check Redis connectivity
    try:
        redis_client = get_redis_client()
        if redis_client:
            await redis_client.ping()
            checks["redis"] = "healthy"
        else:
            checks["redis"] = "healthy"  # Redis is optional
    except Exception as e:
        checks["redis"] = f"unhealthy: {type(e).__name__}"
        logger.warning(f"Redis readiness check failed: {e}")

    # Check Binance API connectivity (quick endpoint)
    try:
        from src.execution.binance_spot_client import BinanceClient

        binance_client = BinanceClient()
        status = await binance_client.get_status()
        if status["status"] == "operational":
            checks["binance_api"] = "healthy"
        else:
            checks["binance_api"] = f"unhealthy: {status['status']}"
    except Exception as e:
        checks["binance_api"] = f"unhealthy: {type(e).__name__}"
        logger.warning(f"Binance API readiness check failed: {e}")
    finally:
        try:
            await binance_client.close()
        except Exception:
            pass

    # Determine overall readiness
    all_healthy = all(v == "healthy" for v in checks.values())
    status_code = 200 if all_healthy else 503

    return JSONResponse(
        {
            "status": "ready" if all_healthy else "not_ready",
            "checks": checks,
            "timestamp": datetime.utcnow().isoformat(),
        },
        status_code=status_code,
    )


@app.get("/metrics")
async def metrics_endpoint():
    """Export Prometheus metrics in OpenMetrics text format.

    This endpoint is scraped by Prometheus server every 5 seconds
    (configurable in config/prometheus.yml).

    Returns:
        Prometheus text format metrics
    """
    try:
        metrics_output = generate_latest(REGISTRY)
        return Response(metrics_output, media_type=CONTENT_TYPE_LATEST)
    except Exception as e:
        logger.error(f"Failed to generate metrics: {e}")
        return Response("# Error generating metrics\n", status_code=500)


async def get_portfolio_metrics():
    """Get current portfolio metrics (balance, P&L, positions, returns).

    Returns:
        {
            "status": "ok" | "error",
            "portfolio": {
                "total_balance": float,
                "cash_balance": float,
                "equity_value": float,
                "total_exposure": float,
                "unrealized_pnl": float,
                "realized_pnl": float,
                "total_pnl": float,
                "num_open_positions": int,
                "num_closed_trades": int,
                "portfolio_return": float,
                "daily_loss": float
            }
        }
    """
    try:
        pm = get_portfolio_manager()
        if not pm:
            return JSONResponse(
                {
                    "status": "error",
                    "message": "Portfolio manager not initialized",
                },
                status_code=503,
            )

        metrics = pm.get_portfolio_metrics()
        return JSONResponse(
            {
                "status": "ok",
                "portfolio": {
                    "total_balance": metrics.total_balance,
                    "cash_balance": metrics.cash_balance,
                    "equity_value": metrics.equity_value,
                    "total_exposure": metrics.total_exposure,
                    "unrealized_pnl": metrics.unrealized_pnl,
                    "realized_pnl": metrics.realized_pnl,
                    "total_pnl": metrics.total_pnl,
                    "num_open_positions": metrics.num_open_positions,
                    "num_closed_trades": metrics.num_closed_trades,
                    "portfolio_return": metrics.portfolio_return,
                    "daily_loss": metrics.daily_loss,
                },
            }
        )
    except Exception as e:
        return JSONResponse(
            {
                "status": "error",
                "message": str(e),
            },
            status_code=500,
        )


@app.get("/portfolio/positions")
async def get_portfolio_positions():
    """Get all open positions.

    Returns:
        {
            "status": "ok" | "error",
            "positions": {
                "SYMBOL": {
                    "symbol": str,
                    "side": str,
                    "quantity": float,
                    "entry_price": float,
                    "entry_time": str,
                    "days_open": int
                },
                ...
            },
            "count": int
        }
    """
    try:
        pm = get_portfolio_manager()
        if not pm:
            return JSONResponse(
                {
                    "status": "error",
                    "message": "Portfolio manager not initialized",
                },
                status_code=503,
            )

        positions = pm.get_position_summary()
        return JSONResponse(
            {
                "status": "ok",
                "positions": positions,
                "count": len(positions),
            }
        )
    except Exception as e:
        return JSONResponse(
            {
                "status": "error",
                "message": str(e),
            },
            status_code=500,
        )


@app.get("/portfolio/performance")
async def get_portfolio_performance(period_days: int = 1):
    """Get performance metrics for a period.

    Args:
        period_days: Number of days to calculate (default: 1 = today)

    Returns:
        {
            "status": "ok" | "error",
            "performance": {
                "total_trades": int,
                "winning_trades": int,
                "losing_trades": int,
                "win_rate": float,
                "sharpe_ratio": float,
                "max_drawdown": float,
                "profit_factor": float,
                "realized_pnl": float,
                "avg_win": float,
                "avg_loss": float
            },
            "period_days": int
        }
    """
    try:
        pm = get_portfolio_manager()
        if not pm:
            return JSONResponse(
                {
                    "status": "error",
                    "message": "Portfolio manager not initialized",
                },
                status_code=503,
            )

        perf = pm.get_performance_metrics(period_days=period_days)
        return JSONResponse(
            {
                "status": "ok",
                "performance": {
                    "total_trades": perf.total_trades,
                    "winning_trades": perf.winning_trades,
                    "losing_trades": perf.losing_trades,
                    "win_rate": perf.win_rate,
                    "sharpe_ratio": perf.sharpe_ratio,
                    "max_drawdown": perf.max_drawdown,
                    "profit_factor": perf.profit_factor,
                    "realized_pnl": perf.realized_pnl,
                    "avg_win": perf.avg_win,
                    "avg_loss": perf.avg_loss,
                },
                "period_days": period_days,
            }
        )
    except Exception as e:
        return JSONResponse(
            {
                "status": "error",
                "message": str(e),
            },
            status_code=500,
        )


@app.get("/portfolio/trades")
async def get_portfolio_trades(limit: int = 50, symbol: Optional[str] = None):
    """Get closed trade history.

    Args:
        limit: Maximum number of trades to return (default: 50)
        symbol: Optional symbol to filter trades

    Returns:
        {
            "status": "ok" | "error",
            "trades": [
                {
                    "symbol": str,
                    "side": str,
                    "entry_price": float,
                    "exit_price": float,
                    "quantity": float,
                    "realized_pnl": float,
                    "entry_time": str,
                    "exit_time": str,
                    "commission": float
                },
                ...
            ],
            "count": int
        }
    """
    try:
        pm = get_portfolio_manager()
        if not pm:
            return JSONResponse(
                {
                    "status": "error",
                    "message": "Portfolio manager not initialized",
                },
                status_code=503,
            )

        trades = pm.get_trade_history(limit=limit, symbol=symbol)
        return JSONResponse(
            {
                "status": "ok",
                "trades": trades,
                "count": len(trades),
            }
        )
    except Exception as e:
        return JSONResponse(
            {
                "status": "error",
                "message": str(e),
            },
            status_code=500,
        )


# ============================================================================
# Trading Control Endpoints
# ============================================================================


@app.post("/trading/execute_signal")
async def execute_signal(
    signal_type: str,
    symbol: str,
    quantity: float = 0.01,
):
    """Execute a trading signal manually (for testing/debugging).

    Args:
        signal_type: "BUY" or "SELL"
        symbol: Trading symbol (e.g., "BTCUSDT")
        quantity: Order quantity (default: 0.01)

    Returns:
        {
            "status": "ok" | "error",
            "order": {
                "order_id": str,
                "symbol": str,
                "side": str,
                "quantity": float,
                "status": str,
                "fill_price": float
            }
        }
    """
    try:
        from src.strategies.base_strategy import SignalType

        # Validate signal type
        try:
            signal_enum = SignalType[signal_type.upper()]
        except KeyError:
            return JSONResponse(
                {
                    "status": "error",
                    "message": f"Invalid signal_type: {signal_type}. Must be BUY or SELL",
                },
                status_code=400,
            )

        # Get execution engine from signal consumer
        signal_consumer = get_signal_consumer()
        if not signal_consumer:
            return JSONResponse(
                {
                    "status": "error",
                    "message": "Signal consumer not initialized",
                },
                status_code=503,
            )

        # Check if trading is enabled
        if not signal_consumer.consumer_config.enable_trading:
            return JSONResponse(
                {
                    "status": "error",
                    "message": "Trading is disabled (set TRADING_ENABLED=true to enable)",
                },
                status_code=403,
            )

        # Execute order
        side = "BUY" if signal_enum == SignalType.BUY else "SELL"
        order = await signal_consumer.execution_engine.place_order(
            symbol=symbol,
            side=side,
            quantity=quantity,
            order_type="limit",
        )

        if not order:
            return JSONResponse(
                {
                    "status": "error",
                    "message": "Failed to place order",
                },
                status_code=500,
            )

        # Try to record in portfolio
        try:
            pm = get_portfolio_manager()
            if pm:
                await pm.add_trade(
                    symbol=symbol,
                    side=side,
                    quantity=order.quantity,
                    price=order.fill_price or 0.0,
                    order_id=order.order_id,
                    signal_z_score=None,
                    signal_correlation=None,
                )
        except Exception as e:
            logger.warning(f"Failed to record trade in portfolio: {e}")

        return JSONResponse(
            {
                "status": "ok",
                "order": {
                    "order_id": order.order_id,
                    "symbol": symbol,
                    "side": side,
                    "quantity": order.quantity,
                    "status": order.status.value,
                    "fill_price": order.fill_price,
                },
            }
        )

    except Exception as e:
        logger.error(f"Error executing signal: {e}", exc_info=True)
        return JSONResponse(
            {
                "status": "error",
                "message": str(e),
            },
            status_code=500,
        )


@app.get("/trading/consumer/metrics")
async def get_signal_consumer_metrics():
    """Get signal consumer metrics and statistics.

    Returns:
        {
            "status": "ok" | "error",
            "consumer": {
                "running": bool,
                "signals_processed": int,
                "orders_executed": int,
                "orders_failed": int,
                "success_rate": float
            }
        }
    """
    try:
        signal_consumer = get_signal_consumer()
        if not signal_consumer:
            return JSONResponse(
                {
                    "status": "error",
                    "message": "Signal consumer not initialized",
                },
                status_code=503,
            )

        metrics = signal_consumer.get_metrics()
        return JSONResponse(
            {
                "status": "ok",
                "consumer": metrics,
            }
        )
    except Exception as e:
        return JSONResponse(
            {
                "status": "error",
                "message": str(e),
            },
            status_code=500,
        )


@app.post("/trading/toggle")
async def toggle_trading(enabled: bool):
    """Enable or disable automated trading.

    Args:
        enabled: True to enable trading, False to disable

    Returns:
        {
            "status": "ok" | "error",
            "trading_enabled": bool,
            "message": str
        }
    """
    try:
        signal_consumer = get_signal_consumer()
        if not signal_consumer:
            return JSONResponse(
                {
                    "status": "error",
                    "message": "Signal consumer not initialized",
                },
                status_code=503,
            )

        signal_consumer.consumer_config.enable_trading = enabled
        return JSONResponse(
            {
                "status": "ok",
                "trading_enabled": enabled,
                "message": f"Trading {'enabled' if enabled else 'disabled'}",
            }
        )
    except Exception as e:
        return JSONResponse(
            {
                "status": "error",
                "message": str(e),
            },
            status_code=500,
        )
