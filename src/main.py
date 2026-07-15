"""FastAPI application entry point with health check endpoint."""

import os
from datetime import datetime

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from src.services.application_builder import (
    build_service_registry,
    shutdown_shared_resources,
)
from src.services.registry import (
    init_service_registry,
    reset_service_registry,
)
from src.utils.config import Settings
from src.utils.logging import configure_logging, logger

settings = Settings.from_yaml(os.getenv("CONFIG_PATH", "config/simulation.yaml"))
configure_logging(**settings.logging.model_dump())

app = FastAPI(
    title="Statistical Arbitrage Trading System",
    description="Automated trading system for Binance statistical arbitrage",
    version="0.1.0",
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
    """Stop registry services and shared process-pool resources."""
    await registry.stop_all()
    shutdown_shared_resources()
    reset_service_registry()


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
            "version": "0.1.0",
        }
    )
