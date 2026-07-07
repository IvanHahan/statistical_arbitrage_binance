"""FastAPI application entry point with health check endpoint."""

import os
from datetime import datetime
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from src.runner import Runner, get_runner, init_runner
from src.telegram_bot.bot import trading_bot
from src.utils.config import Settings
from src.utils.logging import configure_logging, logger

settings = Settings.from_yaml(os.getenv("CONFIG_PATH", "config/simulation.yaml"))
configure_logging(**settings.logging.model_dump())

# Initialize FastAPI app
app = FastAPI(
    title="Statistical Arbitrage Trading System",
    description="Automated trading system for Binance statistical arbitrage",
    version="0.1.0",
)
init_runner(settings)
runner = get_runner()


def get_runner() -> Optional[Runner]:
    return _runner


def set_runner(r: Runner) -> None:
    global _runner
    _runner = r


@app.on_event("startup")
async def startup_event():
    """Initialize database pool and portfolio manager on startup."""
    try:
        await runner.start()
        await trading_bot.startup()
        # await runner.start()

    except Exception as e:
        logger.error(f"Failed to initialize runner: {e}")
        # Don't fail startup, collector is optional but critical for trading


@app.on_event("shutdown")
async def shutdown_event():
    """Close database pool, Redis, collector, and signal consumer on shutdown."""
    await trading_bot.stop()
    await runner.stop()


@app.get("/health")
async def health_check():
    """Basic health check endpoint."""
    return {"status": "ok", "service": "trading-system"}


@app.get("/health/live")
async def health_live():
    """Kubernetes liveness probe.

    Indicates whether the process is running.
    Always returns 200 if the endpoint is reachable.

    Returns:
        {
            "status": "alive",
            "timestamp": datetime.utcnow().isoformat(),
            "version": "0.1.0",
        }
    """
    return JSONResponse(
        {
            "status": "alive",
            "timestamp": datetime.utcnow().isoformat(),
            "version": "0.1.0",
        }
    )
