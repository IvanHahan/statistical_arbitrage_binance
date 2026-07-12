"""FastAPI application entry point with health check endpoint."""

import os
from datetime import datetime

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from src.runner import get_runner, init_runner
from src.services.postgres_service import PostgresService
from src.services.event_bus import RedisEventBusService
from src.services.redis_service import RedisService
from src.services.market_collector_controller_service import (
    MarketCollectorControllerService,
)
from src.services.market_collector_service import MarketCollectorService
from src.services.registry import ServiceRegistry
from src.services.scheduler_service import SchedulerService
from src.services.telegram_bot_service import TelegramBotService
from src.services.telegram_notifier_service import TelegramNotifierService
from src.utils.config import Settings, TelegramConfig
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
service_registry = ServiceRegistry()

redis_service = RedisService(runner.redis)
postgres_service = PostgresService(runner.db)
event_bus_service = RedisEventBusService(redis_service)
telegram_bot_service = TelegramBotService(TelegramConfig())
market_collector_service = MarketCollectorService(
    settings.market_collector,
    event_bus_service=event_bus_service,
    exchange_ws_client=runner.exchange_ws_client,
    exchange_client=runner.exchange_client,
)
market_collector_controller = MarketCollectorControllerService(
    settings.market_collector,
    market_collector_service=market_collector_service,
    postgres_service=postgres_service,
)
runner.market_collector_service = market_collector_service
runner.market_collector_controller = market_collector_controller
runner.event_bus_service = event_bus_service
runner.service_registry = service_registry
service_registry.register(postgres_service)
service_registry.register(redis_service)
service_registry.register(event_bus_service)
service_registry.register(runner.scheduler_service)
service_registry.register(telegram_bot_service)
service_registry.register(
    TelegramNotifierService(telegram_bot_service, event_bus_service)
)
service_registry.register(market_collector_controller)


@app.on_event("startup")
async def startup_event():
    """Initialize database pool and portfolio manager on startup."""
    try:
        await service_registry.start_all()
        await runner.start()

    except Exception as e:
        logger.error(f"Failed to initialize runner: {e}")
        # Don't fail startup, collector is optional but critical for trading


@app.on_event("shutdown")
async def shutdown_event():
    """Close database pool, Redis, collector, and signal consumer on shutdown."""
    await service_registry.stop_all()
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
