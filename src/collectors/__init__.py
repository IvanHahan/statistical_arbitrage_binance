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
from src.consumers.stream_consumer import RedisStreamConsumer

__all__ = [
    "DataValidator",
    "MarketDataCollector",
    "TickData",
    "ValidationResult",
    "CollectorMetrics",
    "RedisStreamConsumer",
]
