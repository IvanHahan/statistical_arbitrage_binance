"""Market Data Collector for real-time WebSocket price feed ingestion.

Handles:
- Real-time WebSocket connections for crypto pairs
- Data validation and anomaly detection
- Time-series database storage (TimescaleDB)
- Event publishing via Redis Streams
- Graceful reconnection and error recovery
"""

import asyncio
from datetime import datetime
from typing import Awaitable, Callable, Dict, List, Optional

from pydantic import BaseModel

from src.domain import TickData
from src.infra.exchange import BinanceWebSocketClientOff
from src.monitoring.metrics import market_data_ticks_received
from src.streams.publisher import BasePublisher
from src.utils.logging import logger

from .data_model import CollectorMetrics


class MarketCollectorConfig(BaseModel):

    symbols: List[str] = [
        "XRPUSDT",
        "DOTUSDT",
        "SOLUSDT",
        "BTCUSDT",
        "BNBUSDT",
        "DOGEUSDT",
        "ETHUSDT",
        "ADAUSDT",
    ]
    stream_prefix: str = "market_data"

    def with_symbols(self, symbols: List[str]) -> "MarketCollectorConfig":
        new_config = self.model_copy()
        new_config.symbols = symbols
        return new_config


class MarketDataCollector:
    """Collects real-time market data from exchange WebSocket and publishes to Redis Streams."""

    def __init__(
        self,
        config: MarketCollectorConfig,
        exchange_client: BinanceWebSocketClientOff,
        publisher: Optional[BasePublisher] = None,
    ):
        """Initialize market data collector.

        Args:
            symbols: List of symbols to collect (e.g., ['BTCUSDT', 'ETHUSDT'])
            exchange_client: WebsocketExchangeClient instance for WebSocket connections
            validator: DataValidator instance (created if not provided)
            redis_client: RedisClient instance for publishing to streams
            stream_prefix: Prefix for Redis stream keys (default: "market_data")
        """
        self.exchange_client = exchange_client
        self.publisher = publisher
        self._on_data_callbacks: List[Callable[[TickData], None]] = []
        self.config = config

        # State management
        self.is_running = False
        self.metrics = CollectorMetrics()
        self._ws_task: asyncio.Task | None = None

        # Per-symbol last tick tracking
        self._last_tick_per_symbol: Dict[str, datetime] = {}

        logger.info(f"MarketDataCollector initialized for symbols: {config.symbols}")

    def register_callback(self, callback: Callable[[TickData], Awaitable[None]]) -> None:
        """Register a callback to be invoked on each tick.

        Args:
            callback: Async callback function accepting TickData
        """
        self._on_data_callbacks.append(callback)
        logger.debug(f"Registered callback: {callback.__name__}")

    async def start(self) -> None:
        """Start collecting market data from WebSocket."""
        if self.is_running:
            logger.warning("Collector already running")
            return

        self.is_running = True
        self.metrics.connection_state = "connecting"

        logger.info(f"Starting data collection for {len(self.config.symbols)} symbols")

        self._ws_task = asyncio.create_task(
            self.exchange_client.watch_ticker(
                self.config.symbols, callback=self._on_ticker_update
            )
        )

    async def stop(self) -> None:
        """Stop collecting market data."""
        logger.info("Stopping data collector")
        self.is_running = False
        self.metrics.connection_state = "disconnected"

        await self.exchange_client.close()

        if self._ws_task:
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
            self._ws_task = None

    async def update_symbols(self, symbols: list[str]) -> None:
        """Update the symbol list and restart the WebSocket connection.

        Stops the current connection gracefully, updates the config with the
        new symbol list, then restarts collection.

        Args:
            symbols: New list of symbols to collect.
        """
        if self.is_running:
            await self.stop()
            await asyncio.sleep(0.5)

        self.config = self.config.with_symbols(symbols)
        logger.info(f"Updated symbols to: {symbols}")
        await self.start()

    def add_symbols(self, symbols: list[str]) -> None:
        """Add symbols to the current subscription list.

        Deduplicates against existing symbols and restarts the connection.

        Args:
            symbols: Symbols to add.
        """
        new_symbols = list(set(self.config.symbols + symbols))
        asyncio.create_task(self.update_symbols(new_symbols))

    def remove_symbols(self, symbols: list[str]) -> None:
        """Remove symbols from the current subscription list.

        Filters out the given symbols and restarts the connection.

        Args:
            symbols: Symbols to remove.
        """
        remaining = [s for s in self.config.symbols if s not in symbols]
        asyncio.create_task(self.update_symbols(remaining))

    async def _on_ticker_update(self, symbol: str, ticker: Dict) -> None:
        try:
            # Convert ticker to TickData
            tick = self._parse_ticker(symbol, ticker)
            self.metrics.total_ticks_received += 1
            now = datetime.utcnow()
            self.metrics.last_update_timestamp = now
            self._last_tick_per_symbol[symbol] = now
            if self.is_running:
                self.metrics.connection_state = "connected"

            # Emit Prometheus metric for tick received
            try:
                market_data_ticks_received.labels(symbol=symbol).inc()
            except Exception as e:
                logger.warning(f"Failed to record tick received metric: {e}")

            if self.publisher:
                await self.publisher.publish(
                    f"{self.config.stream_prefix}:{tick.symbol}", {"data": tick.model_dump_json()}
                )

            for callback in self._on_data_callbacks:
                try:
                    await callback(tick)
                except Exception as e:
                    logger.error(f"Error in data callback: {str(e)}", exc_info=True)

        except Exception as e:
            logger.error(f"Error processing ticker update: {str(e)}", exc_info=True)

    def _parse_ticker(self, symbol: str, ticker: Dict) -> TickData:

        tick = TickData(
            symbol=ticker["s"],
            best_bid=float(ticker["b"]),
            best_ask=float(ticker["a"]),
            timestamp=int(ticker["E"] or datetime.now().timestamp()),
            bid_volume=float(ticker["B"]),
            ask_volume=float(ticker["A"]),
            price=(float(ticker["b"]) + float(ticker["a"])) / 2,
            volume=float(ticker["B"]) + float(ticker["A"]),
            bid=float(ticker["b"]),
            ask=float(ticker["a"]),
        )

        return tick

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

        # Per-symbol last tick times (ISO format, or None if no tick yet)
        last_tick_per_symbol = {
            sym: self._last_tick_per_symbol[sym].isoformat()
            if sym in self._last_tick_per_symbol
            else None
            for sym in self.config.symbols
        }

        return {
            "running": self.is_running,
            "symbols": self.config.symbols,
            "total_ticks_received": self.metrics.total_ticks_received,
            "total_ticks_stored": self.metrics.total_ticks_stored,
            "total_anomalies_detected": self.metrics.total_anomalies_detected,
            "data_completeness_percent": self.metrics.data_completeness_percent,
            "connection_state": self.metrics.connection_state,
            "uptime_seconds": self.metrics.uptime_seconds,
            "last_update_ms": self.metrics.last_update_ms,
            "last_tick_per_symbol": last_tick_per_symbol,
        }
