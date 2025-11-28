"""FastAPI application entry point with health check endpoint."""

from datetime import datetime
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, generate_latest

from src.monitoring import metrics
from src.runner import Runner, get_runner, init_runner
from src.telegram_bot import bot, startup
from src.utils.config import Settings
from src.utils.logging import configure_logging, logger

__all__ = ["metrics"]

settings = Settings.from_yaml("config/simulation_trend.yaml")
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
        await runner.start_services()
        if not bot.is_connected:
            await bot.start()
        await startup()
        # await runner.start()

    except Exception as e:
        logger.error(f"Failed to initialize runner: {e}")
        # Don't fail startup, collector is optional but critical for trading


@app.on_event("shutdown")
async def shutdown_event():
    """Close database pool, Redis, collector, and signal consumer on shutdown."""
    bot.stop()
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
