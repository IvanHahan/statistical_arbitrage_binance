"""FastAPI application entry point with health check endpoint."""

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from src.data.db import close_db, get_db_pool, init_db
from src.utils.config import DatabaseConfig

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


# Optional: Add more endpoints later
# @app.post("/trades")
# async def create_trade():
#     ...
#
# @app.get("/market-data/{symbol}")
# async def get_market_data(symbol: str):
#     ...
