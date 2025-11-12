"""Market Data Collector for real-time WebSocket price feed ingestion.

Handles:
- Real-time WebSocket connections for crypto pairs
- Data validation and anomaly detection
- Time-series database storage (TimescaleDB)
- Event publishing via Redis Streams
- Graceful reconnection and error recovery
"""

from datetime import datetime, timezone
from typing import Dict, List, Optional

from src.domain import TickData
from src.infra.exchange import BinanceClient
from src.monitoring.metrics import market_data_ticks_received
from src.streams.publisher import BasePublisher
from src.utils.logging import logger

from .data_model import CollectorMetrics


class MarketDataCollector:
    """Collects real-time market data from exchange WebSocket and publishes to Redis Streams."""

    def __init__(
        self,
        symbols: List[str],
        exchange_client: BinanceClient,
        publisher: Optional[BasePublisher] = None,
        stream_prefix: str = "market_data",
    ):
        """Initialize market data collector.

        Args:
            symbols: List of symbols to collect (e.g., ['BTCUSDT', 'ETHUSDT'])
            exchange_client: WebsocketExchangeClient instance for WebSocket connections
            validator: DataValidator instance (created if not provided)
            redis_client: RedisClient instance for publishing to streams
            stream_prefix: Prefix for Redis stream keys (default: "market_data")
        """
        self.symbols = symbols
        self.exchange_client = exchange_client
        self.publisher = publisher
        self.stream_prefix = stream_prefix

        # State management
        self.is_running = False
        self.metrics = CollectorMetrics()

        logger.info(f"MarketDataCollector initialized for symbols: {symbols}")

    async def start(self) -> None:
        """Start collecting market data from WebSocket."""
        if self.is_running:
            logger.warning("Collector already running")
            return

        self.is_running = True
        self.metrics.connection_state = "connecting"

        logger.info(f"Starting data collection for {len(self.symbols)} symbols")

        try:
            await self.exchange_client.watch_ticker(
                self.symbols, callback=self._on_ticker_update
            )
        except Exception as e:
            logger.error(f"Error starting collector: {str(e)}", exc_info=True)
            self.metrics.connection_state = "error"
            raise
        finally:
            self.is_running = False
            self.metrics.connection_state = "disconnected"

    async def stop(self) -> None:
        """Stop collecting market data."""
        logger.info("Stopping data collector")
        self.is_running = False
        self.metrics.connection_state = "disconnected"

        await self.exchange_client.close()

    async def _on_ticker_update(self, symbol: str, ticker: Dict) -> None:
        try:
            # Convert ticker to TickData
            tick = self._parse_ticker(symbol, ticker)

            self.metrics.total_ticks_received += 1
            self.metrics.last_update_timestamp = datetime.utcnow()
            self.metrics.connection_state = "connected"

            # Emit Prometheus metric for tick received
            try:
                market_data_ticks_received.labels(symbol=symbol).inc()
            except Exception as e:
                logger.warning(f"Failed to record tick received metric: {e}")

            if self.publisher:
                await self.publisher.publish(
                    f"{self.stream_prefix}:{tick.symbol}", tick.model_dump()
                )

        except Exception as e:
            logger.error(f"Error processing ticker update: {str(e)}", exc_info=True)

    def _parse_ticker(self, symbol: str, ticker: Dict) -> TickData:

        timestamp = datetime.fromtimestamp(
            ticker.get("timestamp", 0) / 1000, tz=timezone.utc
        ).replace(tzinfo=None)
        if not timestamp or timestamp.year < 2000:
            timestamp = datetime.now(timezone.utc).replace(tzinfo=None)

        price = float(ticker.get("c", 0))  # Last trade price
        volume = float(ticker.get("v", 0))  # Total traded base asset volume
        bid = float(ticker.get("b", price))  # Best bid price
        ask = float(ticker.get("a", price))  # Best ask price
        bid_volume = float(ticker.get("B", 0))  # Best bid quantity
        ask_volume = float(ticker.get("A", 0))  # Best ask quantity

        return TickData(
            symbol=symbol,
            timestamp=timestamp,
            price=price,
            volume=volume,
            bid=bid,
            ask=ask,
            bid_volume=bid_volume,
            ask_volume=ask_volume,
        )

    def get_metrics(self) -> Dict:
        """Get collector metrics and health status.

        Returns:
            Dictionary with collector metrics
        """
        # Calculate data completeness (ticks stored / ticks received)
        if self.metrics.total_ticks_received > 0:
            completeness = (
                self.metrics.total_ticks_stored / self.metrics.total_ticks_received
            )
            self.metrics.data_completeness_percent = completeness * 100

        # Calculate last update latency
        if self.metrics.last_update_timestamp:
            now = datetime.utcnow()
            delta = now - self.metrics.last_update_timestamp
            self.metrics.last_update_ms = int(delta.total_seconds() * 1000)

        return {
            "running": self.is_running,
            "symbols": self.symbols,
            "total_ticks_received": self.metrics.total_ticks_received,
            "total_ticks_stored": self.metrics.total_ticks_stored,
            "total_anomalies_detected": self.metrics.total_anomalies_detected,
            "data_completeness_percent": self.metrics.data_completeness_percent,
            "connection_state": self.metrics.connection_state,
            "uptime_seconds": self.metrics.uptime_seconds,
            "last_update_ms": self.metrics.last_update_ms,
        }
