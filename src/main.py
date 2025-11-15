"""FastAPI application entry point with health check endpoint."""

import os
from datetime import datetime
from typing import List, Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, generate_latest

from src.execution import ExecutionEngine
from src.infra.db import get_db_pool, init_db
from src.infra.exchange import BinanceClient, BinanceWebSocketClient
from src.infra.redis_client import init_redis
from src.market_collector import MarketDataCollector
from src.monitoring import metrics
from src.position_manager import PositionManager
from src.strategies import get_strategy_class
from src.strategies.base_strategy import BaseStrategy
from src.streams.consumer import RedisStreamConsumer
from src.streams.publisher import RedisPublisher
from src.utils.config import Settings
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


class Runner:

    async def __init__(self, config: Settings):
        self.config = config

        self.db = await init_db(config.database)
        self.redis = await init_redis(config.redis)
        self.exchange_client = BinanceClient(config.binance_rest)
        self.exchange_ws_client = BinanceWebSocketClient(config.binance)
        self.position_manager = PositionManager(self.db)
        self.market_collector = MarketDataCollector(
            config.market_collector, self.exchange_ws_client, RedisPublisher(self.redis)
        )
        self.strategies: List[BaseStrategy] = [
            get_strategy_class(strategy_name)(
                config=strategy_config,
                consumer=RedisStreamConsumer(self.redis),
                publisher=RedisPublisher(self.redis),
                position_manager=self.position_manager,
            )
            for strategy_name, strategy_config in config.strategies.items()
        ]
        self.engine = ExecutionEngine(
            client=self.exchange_client,
            config=config.execution,
            position_manager=self.position_manager,
            consumer=RedisStreamConsumer(self.redis),
            publisher=RedisPublisher(self.redis),
        )

    def start(self):
        self.market_collector.start()
        for strategy in self.strategies:
            strategy.start_listening()
        self.engine.start_listening()

    def stop(self):
        self.market_collector.stop()
        for strategy in self.strategies:
            strategy.stop_listening()
        self.engine.stop_listening()
        self.db.close()
        self.exchange_ws_client.close()
        self.redis.disconnect()


_runner: Optional[Runner] = None


def get_runner() -> Optional[Runner]:
    return _runner


def set_runner(r: Runner) -> None:
    global _runner
    _runner = r


@app.on_event("startup")
async def startup_event():
    """Initialize database pool and portfolio manager on startup."""
    try:
        runner = Runner(Settings())
        set_runner(runner)
        runner.start()

    except Exception as e:
        logger.error(f"Failed to initialize market data collector: {e}")
        # Don't fail startup, collector is optional but critical for trading


@app.on_event("shutdown")
async def shutdown_event():
    """Close database pool, Redis, collector, and signal consumer on shutdown."""
    runner = get_runner()
    runner.stop()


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
