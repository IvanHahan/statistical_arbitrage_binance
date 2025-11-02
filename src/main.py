"""FastAPI application entry point with health check endpoint."""

from typing import Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from src.collectors import MarketDataCollector
from src.data.db import close_db, get_db_pool, init_db
from src.utils.config import DatabaseConfig

# Initialize FastAPI app
app = FastAPI(
    title="Statistical Arbitrage Trading System",
    description="Automated trading system for Binance statistical arbitrage",
    version="0.1.0",
)

# Global collector instance
_collector: Optional[MarketDataCollector] = None


def get_collector() -> Optional[MarketDataCollector]:
    """Get the global market data collector instance."""
    return _collector


def set_collector(collector: MarketDataCollector) -> None:
    """Set the global market data collector instance."""
    global _collector
    _collector = collector


# Initialize FastAPI app
app = FastAPI(
    title="Statistical Arbitrage Trading System",
    description="Automated trading system for Binance statistical arbitrage",
    version="0.1.0",
)


@app.on_event("startup")
async def startup_event():
    """Initialize database pool on startup."""
    config = DatabaseConfig()
    try:
        await init_db(config)
    except Exception as e:
        print(f"Failed to initialize database: {e}")
        raise


@app.on_event("shutdown")
async def shutdown_event():
    """Close database pool on shutdown."""
    await close_db()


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


# Optional: Add more endpoints later
# @app.post("/trades")
# async def create_trade():
#     ...
#
# @app.get("/market-data/{symbol}")
# async def get_market_data(symbol: str):
#     ...
