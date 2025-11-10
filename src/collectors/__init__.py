"""Market data collection modules.

Handles real-time data ingestion from Binance WebSocket feeds,
data validation, persistence to TimescaleDB, and stream-based consumption.
"""

from src.collectors.market_data_collector import (
    CollectorMetrics,
    DataValidator,
    MarketDataCollector,
    TickData,
    ValidationResult,
)
from src.consumers.stream_consumer import (
    MarketDataStreamConsumer,
    RedisStreamConsumer,
    StreamTickData,
    parse_market_data_tick,
)

__all__ = [
    "DataValidator",
    "MarketDataCollector",
    "TickData",
    "ValidationResult",
    "CollectorMetrics",
    "RedisStreamConsumer",
    "MarketDataStreamConsumer",
    "StreamTickData",
    "parse_market_data_tick",
]
