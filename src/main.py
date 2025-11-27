"""FastAPI application entry point with health check endpoint."""

import asyncio
from datetime import datetime
from typing import List, Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, generate_latest

from src.execution import create_execution_engine
from src.infra.db import DatabasePool
from src.infra.exchange import BinanceClient, BinanceWebSocketClientUnoff
from src.infra.redis_client import RedisClient
from src.market_collector import MarketDataCollector
from src.monitoring import metrics
from src.position_manager import create_position_manager
from src.risk_manager import RiskManager
from src.strategies import get_strategy_class
from src.strategies.base_strategy import BaseStrategy
from src.strategies.multivariant_strategy import MultivariantStrategy
from src.streams.consumer import RedisStreamConsumer
from src.streams.publisher import RedisPublisher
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


class Runner:

    def __init__(self, config: Settings):
        self.config = config

        self.db = DatabasePool(config.database)
        self.redis = RedisClient(config.redis)
        self.exchange_client = BinanceClient(config.binance_rest)
        self.exchange_ws_client = BinanceWebSocketClientUnoff(config.binance)
        self.position_manager = create_position_manager(
            config.position_manager, db_pool=self.db
        )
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
        self.engine = create_execution_engine(
            config=config.execution,
            client=self.exchange_client,
            position_manager=self.position_manager,
            consumer=RedisStreamConsumer(self.redis),
            publisher=RedisPublisher(self.redis),
        )
        self.engine.register_strategies(
            [strategy.strategy_name for strategy in self.strategies]
        )

        # Risk Manager: monitors positions and emits FORCE_CLOSE on stop-loss
        self.config.risk_manager.symbols = self.config.market_collector.symbols
        self.risk_manager = RiskManager(
            config=config.risk_manager,
            position_manager=self.position_manager,
            consumer=RedisStreamConsumer(self.redis),
            publisher=RedisPublisher(self.redis),
        )

    async def start(self):

        ticks_histories = dict()
        for symbol in self.config.market_collector.symbols:
            tick_history = await self.exchange_client.fetch_ohlcv(
                symbol, timeframe="1m", limit=100
            )
            ticks_histories[symbol] = tick_history
            await asyncio.sleep(0.1)  # Avoid rate limits

        await self.db.initialize()
        await self.redis.connect()
        self.market_collector.start()
        for strategy in self.strategies:
            strategy.load_historical_data(ticks_histories)
            strategy.start_listening()
            if isinstance(strategy, MultivariantStrategy):
                await strategy.load_pca_statistics()
                logger.info("PCA statistics loaded for multivariate strategy")
        self.engine.start_listening()
        self.risk_manager.start_listening()

    async def stop(self):
        self.risk_manager.stop_listening()
        self.market_collector.stop()
        for strategy in self.strategies:
            strategy.stop_listening()
        self.engine.stop_listening()
        self.db.close()
        await self.redis.disconnect()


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
        runner = Runner(settings)
        set_runner(runner)
        await runner.start()

    except Exception as e:
        logger.error(f"Failed to initialize market data collector: {e}")
        # Don't fail startup, collector is optional but critical for trading


@app.on_event("shutdown")
async def shutdown_event():
    """Close database pool, Redis, collector, and signal consumer on shutdown."""
    runner = get_runner()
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
