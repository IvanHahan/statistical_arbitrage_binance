"""Market Data Collector for real-time WebSocket price feed ingestion.

Handles:
- Real-time WebSocket connections for crypto pairs
- Data validation and anomaly detection
- Time-series database storage (TimescaleDB)
- Event publishing via Redis Streams
- Graceful reconnection and error recovery
"""

import asyncio
import json
from abc import abstractmethod
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

from src.data.db import get_db_pool
from src.data.redis_client import RedisClient
from src.monitoring.metrics import (
    market_data_anomalies_detected,
    market_data_ticks_received,
    market_data_ticks_stored,
)
from src.utils.logging import logger


@dataclass
class TickData:
    """Represents a single tick of market data."""

    symbol: str
    timestamp: datetime
    price: float
    volume: float
    bid: float
    ask: float
    bid_volume: float
    ask_volume: float


@dataclass
class ValidationResult:
    """Result of data validation."""

    is_valid: bool
    anomalies: List[str]
    quality_flags: Dict[str, bool]


@dataclass
class CollectorMetrics:
    """Metrics for collector health and performance."""

    total_ticks_received: int = 0
    total_ticks_stored: int = 0
    total_anomalies_detected: int = 0
    last_update_timestamp: Optional[datetime] = None
    last_update_ms: int = 0  # Milliseconds since last update
    connection_state: str = "disconnected"  # disconnected, connecting, connected, error
    uptime_seconds: float = 0.0
    data_completeness_percent: float = 0.0


class DataValidator:
    """Validates incoming market data and detects anomalies."""

    def __init__(
        self,
        z_score_threshold: float = 3.0,
        volume_spike_threshold: float = 3.0,
        max_price_jump_percent: float = 10.0,
        max_timestamp_gap_seconds: float = 5.0,
    ):
        """Initialize data validator.

        Args:
            z_score_threshold: Z-score threshold for outlier detection
            volume_spike_threshold: Volume spike multiplier threshold
            max_price_jump_percent: Maximum allowed price jump percentage
            max_timestamp_gap_seconds: Maximum allowed gap between updates
        """
        self.z_score_threshold = z_score_threshold
        self.volume_spike_threshold = volume_spike_threshold
        self.max_price_jump_percent = max_price_jump_percent
        self.max_timestamp_gap_seconds = max_timestamp_gap_seconds

        # Keep rolling windows for statistical calculations
        self.price_window: Dict[str, deque] = {}
        self.volume_window: Dict[str, deque] = {}
        self.timestamp_window: Dict[str, deque] = {}
        self.window_size = 20

    def validate(self, tick: TickData) -> ValidationResult:
        """Validate a tick and detect anomalies.

        Args:
            tick: The tick data to validate

        Returns:
            ValidationResult with is_valid flag and list of anomalies
        """
        anomalies = []
        quality_flags = {
            "price_valid": True,
            "volume_valid": True,
            "bid_ask_valid": True,
            "timestamp_valid": True,
        }

        # Initialize windows if needed
        if tick.symbol not in self.price_window:
            self.price_window[tick.symbol] = deque(maxlen=self.window_size)
            self.volume_window[tick.symbol] = deque(maxlen=self.window_size)
            self.timestamp_window[tick.symbol] = deque(maxlen=self.window_size)

        # Validate price
        if tick.price <= 0:
            anomalies.append("negative_or_zero_price")
            quality_flags["price_valid"] = False
        else:
            price_anomaly = self._check_price_anomaly(tick)
            if price_anomaly:
                anomalies.append(price_anomaly)
                quality_flags["price_valid"] = False

        # Validate volume
        if tick.volume < 0:
            anomalies.append("negative_volume")
            quality_flags["volume_valid"] = False
        else:
            volume_anomaly = self._check_volume_anomaly(tick)
            if volume_anomaly:
                anomalies.append(volume_anomaly)
                quality_flags["volume_valid"] = False

        # Validate bid/ask spread
        if tick.ask <= 0 or tick.bid <= 0 or tick.bid > tick.ask:
            anomalies.append("invalid_bid_ask_spread")
            quality_flags["bid_ask_valid"] = False

        # Validate timestamp
        timestamp_anomaly = self._check_timestamp_anomaly(tick)
        if timestamp_anomaly:
            anomalies.append(timestamp_anomaly)
            quality_flags["timestamp_valid"] = False

        # Update windows
        self.price_window[tick.symbol].append(tick.price)
        self.volume_window[tick.symbol].append(tick.volume)
        self.timestamp_window[tick.symbol].append(tick.timestamp)

        return ValidationResult(
            is_valid=len(anomalies) == 0,
            anomalies=anomalies,
            quality_flags=quality_flags,
        )

    def _check_price_anomaly(self, tick: TickData) -> Optional[str]:
        """Check for price anomalies using z-score."""
        prices = list(self.price_window[tick.symbol])

        if len(prices) < 3:
            return None

        # Calculate z-score
        mean_price = sum(prices) / len(prices)
        variance = sum((p - mean_price) ** 2 for p in prices) / len(prices)
        std_dev = variance**0.5

        if std_dev == 0:
            return None

        z_score = abs(tick.price - mean_price) / std_dev

        if z_score > self.z_score_threshold:
            return f"price_outlier_zscore_{z_score:.2f}"

        # Check for excessive price jump
        if prices:
            last_price = prices[-1]
            price_change_percent = abs(tick.price - last_price) / last_price * 100
            if price_change_percent > self.max_price_jump_percent:
                return f"excessive_price_jump_{price_change_percent:.2f}%"

        return None

    def _check_volume_anomaly(self, tick: TickData) -> Optional[str]:
        """Check for volume anomalies."""
        volumes = list(self.volume_window[tick.symbol])

        if len(volumes) < 3:
            return None

        mean_volume = sum(volumes) / len(volumes)

        if mean_volume == 0:
            return None

        spike_ratio = tick.volume / mean_volume

        if spike_ratio > self.volume_spike_threshold:
            return f"volume_spike_{spike_ratio:.2f}x"

        return None

    def _check_timestamp_anomaly(self, tick: TickData) -> Optional[str]:
        """Check for timestamp anomalies."""
        timestamps = list(self.timestamp_window[tick.symbol])

        if not timestamps:
            return None

        # Check for timestamp gap
        last_timestamp = timestamps[-1]
        gap_seconds = (tick.timestamp - last_timestamp).total_seconds()

        if gap_seconds > self.max_timestamp_gap_seconds:
            return f"timestamp_gap_{gap_seconds:.1f}s"

        # Check for backwards timestamp
        if gap_seconds < 0:
            return "backwards_timestamp"

        return None


class WebsocketExchangeClient:

    @abstractmethod
    async def watch_ticker(
        self, symbols: List[str], callback: Callable[[str, Dict], None]
    ) -> None:
        """Watch ticker updates for given symbols.

        Args:
            symbols: List of trading pair symbols
            callback: Async callback function to handle ticker updates
        """
        raise NotImplementedError("This method should be overridden by subclasses.")

    @abstractmethod
    async def close(self) -> None:
        """Close all WebSocket connections."""
        raise NotImplementedError("This method should be overridden by subclasses.")


class MarketDataCollector:
    """Collects real-time market data from exchange WebSocket and publishes to Redis Streams."""

    def __init__(
        self,
        symbols: List[str],
        exchange_client: WebsocketExchangeClient,
        validator: Optional[DataValidator] = None,
        redis_client: Optional[RedisClient] = None,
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
        self.validator = validator or DataValidator()
        self.redis_client = redis_client
        self.stream_prefix = stream_prefix

        # State management
        self.is_running = False
        self.metrics = CollectorMetrics()
        self._start_time: Optional[datetime] = None
        self._connection_tasks: Dict[str, asyncio.Task] = {}
        self._last_tick_time: Dict[str, datetime] = {}

        # Callbacks
        self._on_data_callbacks: List[Callable[[TickData], None]] = []

        logger.info(f"MarketDataCollector initialized for symbols: {symbols}")
        if self.redis_client:
            logger.info(f"Redis Streams enabled with prefix: {stream_prefix}")
        else:
            logger.warning("Redis client not provided - stream publishing disabled")

    async def start(self) -> None:
        """Start collecting market data from WebSocket."""
        if self.is_running:
            logger.warning("Collector already running")
            return

        self.is_running = True
        self._start_time = datetime.now(timezone.utc).replace(tzinfo=None)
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
        """Handle incoming ticker update from WebSocket.

        Args:
            symbol: Trading pair symbol
            ticker: CCXT ticker dict with price and volume info
        """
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

            # Validate data
            validation_result = self.validator.validate(tick)

            if not validation_result.is_valid:
                self.metrics.total_anomalies_detected += 1
                logger.warning(
                    f"Data anomaly detected for {symbol}: {validation_result.anomalies}"
                )
                # Emit anomaly metric for each detected anomaly
                try:
                    for anomaly in validation_result.anomalies:
                        market_data_anomalies_detected.labels(
                            symbol=symbol, anomaly_type=anomaly
                        ).inc()
                except Exception as e:
                    logger.warning(f"Failed to record anomaly metric: {e}")

            # Store in database (regardless of anomalies)
            await self._store_tick(tick, validation_result)

            # Publish to Redis Stream (if Redis client is available)
            if self.redis_client:
                await self._publish_to_stream(tick, validation_result)

            # Invoke callbacks
            for callback in self._on_data_callbacks:
                try:
                    await callback(tick)
                except Exception as e:
                    logger.error(f"Error in data callback: {str(e)}", exc_info=True)

        except Exception as e:
            logger.error(f"Error processing ticker update: {str(e)}", exc_info=True)

    def _parse_ticker(self, symbol: str, ticker: Dict) -> TickData:

        timestamp = datetime.fromtimestamp(
            ticker.get("timestamp", 0) / 1000, tz=timezone.utc
        ).replace(tzinfo=None)
        if not timestamp or timestamp.year < 2020:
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

    async def _store_tick(
        self, tick: TickData, validation_result: ValidationResult
    ) -> None:
        """Store tick data in TimescaleDB.

        Args:
            tick: Tick data to store
            validation_result: Validation result with quality flags
        """
        try:
            pool = await get_db_pool()
            query = """
                INSERT INTO trading.market_data (
                    timestamp, symbol, open, high, low, close, volume
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7)
            """

            await pool.execute(
                query,
                tick.timestamp,
                tick.symbol,
                tick.price,
                tick.price,  # Using price as OHLC for tick data
                tick.price,
                tick.price,
                tick.volume,
            )

            self.metrics.total_ticks_stored += 1
            # Emit Prometheus metric for tick stored
            try:
                market_data_ticks_stored.labels(symbol=tick.symbol).inc()
            except Exception as e:
                logger.warning(f"Failed to record tick stored metric: {e}")

        except Exception as e:
            logger.error(f"Error storing tick data for {tick.symbol}: {str(e)}")

    async def _publish_to_stream(
        self, tick: TickData, validation_result: ValidationResult
    ) -> None:
        """Publish tick data to Redis Stream.

        Args:
            tick: Tick data to publish
            validation_result: Validation result with quality flags
        """
        try:
            stream_key = f"{self.stream_prefix}:{tick.symbol}"

            # Prepare data for Redis Stream
            stream_data = {
                "timestamp": tick.timestamp.isoformat(),
                "symbol": tick.symbol,
                "price": str(tick.price),
                "volume": str(tick.volume),
                "bid": str(tick.bid),
                "ask": str(tick.ask),
                "bid_volume": str(tick.bid_volume),
                "ask_volume": str(tick.ask_volume),
                "is_valid": str(validation_result.is_valid),
                "anomalies": json.dumps(validation_result.anomalies),
                "quality_flags": json.dumps(validation_result.quality_flags),
            }

            # Publish to stream with max length of 10000 entries per symbol
            entry_id = await self.redis_client.xadd(
                stream_key, stream_data, max_len=10000
            )

            if entry_id:
                logger.debug(
                    f"Published tick to stream {stream_key} with ID {entry_id}"
                )
            else:
                logger.warning(f"Failed to publish tick to stream {stream_key}")

        except Exception as e:
            logger.error(
                f"Error publishing to Redis stream for {tick.symbol}: {str(e)}"
            )

    def register_callback(self, callback: Callable[[TickData], None]) -> None:
        """Register a callback to be invoked on each tick.

        Args:
            callback: Async callback function accepting TickData
        """
        self._on_data_callbacks.append(callback)
        logger.debug(f"Registered callback: {callback.__name__}")

    def get_metrics(self) -> Dict:
        """Get collector metrics and health status.

        Returns:
            Dictionary with collector metrics
        """
        # Calculate uptime
        if self._start_time:
            uptime = datetime.utcnow() - self._start_time
            self.metrics.uptime_seconds = uptime.total_seconds()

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
