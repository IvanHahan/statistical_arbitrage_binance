"""FastAPI application entry point with health check endpoint."""

from datetime import datetime

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from src.services.application_builder import build_service_registry
from src.services.registry import (
    init_service_registry,
    reset_service_registry,
)
from src.strategies.registry import reset_strategy_registry
from src.utils.config import load_settings
from src.utils.logging import configure_logging, logger

settings = load_settings()
configure_logging(**settings.logging.model_dump())

app = FastAPI(
    title="Statistical Arbitrage Trading System",
    description="Automated trading system for Binance statistical arbitrage",
    version="1.9.0",
)

registry = build_service_registry(settings)
init_service_registry(registry)


@app.on_event("startup")
async def startup_event():
    """Start all non-manual registry services (strategies stay idle)."""
    try:
        await registry.start_all()
    except Exception as e:
        logger.error(f"Failed to start services: {e}")


@app.on_event("shutdown")
async def shutdown_event():
    """Stop registry services (scheduler shuts down the process pool)."""
    await registry.stop_all()
    reset_service_registry()
    reset_strategy_registry()


@app.get("/health")
async def health_check():
    """Basic health check endpoint."""
    return {"status": "ok", "service": "trading-system"}


@app.get("/health/live")
async def health_live():
    """Kubernetes liveness probe."""
    return JSONResponse(
        {
            "status": "alive",
            "timestamp": datetime.utcnow().isoformat(),
            "version": "1.9.0",
        }
    )
