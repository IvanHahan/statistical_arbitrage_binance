"""FastAPI application entry point with health check endpoint."""

import asyncio
import os
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from src.collectors import MarketDataCollector
from src.data.db import close_db, get_db_pool, init_db
from src.data.redis_client import close_redis, init_redis
from src.utils.config import DatabaseConfig
from src.utils.logging import logger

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
    """Initialize database pool on startup."""
    config = DatabaseConfig()
    try:
        await _init_db_with_retry(config)
    except Exception as e:
        print(f"Failed to initialize database: {e}")
        raise

    # Initialize Redis (optional)
    await _init_redis_with_retry()


@app.on_event("shutdown")
async def shutdown_event():
    """Close database pool on shutdown."""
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


# Optional: Add more endpoints later
# @app.post("/trades")
# async def create_trade():
#     ...
#
# @app.get("/market-data/{symbol}")
# async def get_market_data(symbol: str):
#     ...
