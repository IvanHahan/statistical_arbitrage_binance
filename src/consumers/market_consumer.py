import json
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional

from src.data.redis_client import RedisClient
from src.utils.logging import logger

from .stream_consumer import RedisStreamConsumer


@dataclass
class StreamTickData:
    """Tick data consumed from Redis Stream."""

    symbol: str
    timestamp: datetime
    price: float
    volume: float
    bid: float
    ask: float
    bid_volume: float
    ask_volume: float
    is_valid: bool
    anomalies: List[str]
    quality_flags: Dict[str, bool]
    stream_id: str  # Redis stream entry ID


def parse_market_data_tick(entry_id: str, data: Dict[str, str]) -> StreamTickData:
    """Parse market data stream entry into StreamTickData.

    Args:
        entry_id: Redis stream entry ID
        data: Dictionary of field:value pairs from stream

    Returns:
        StreamTickData instance
    """
    return StreamTickData(
        symbol=data["symbol"],
        timestamp=datetime.fromisoformat(data["timestamp"]),
        price=float(data["price"]),
        volume=float(data["volume"]),
        bid=float(data["bid"]),
        ask=float(data["ask"]),
        bid_volume=float(data["bid_volume"]),
        ask_volume=float(data["ask_volume"]),
        is_valid=data["is_valid"].lower() == "true",
        anomalies=json.loads(data["anomalies"]),
        quality_flags=json.loads(data["quality_flags"]),
        stream_id=entry_id,
    )


class MarketDataStreamConsumer(RedisStreamConsumer[StreamTickData]):
    """Specialized consumer for market data streams."""

    def __init__(
        self,
        redis_client: RedisClient,
        symbols: List[str],
        stream_prefix: str = "market_data",
        consumer_group: Optional[str] = None,
        consumer_name: Optional[str] = None,
    ):
        """Initialize market data stream consumer.

        Args:
            redis_client: RedisClient instance
            symbols: List of symbols to consume (e.g., ['BTCUSDT', 'ETHUSDT'])
            stream_prefix: Prefix for Redis stream keys (must match collector)
            consumer_group: Optional consumer group name for load balancing
            consumer_name: Optional consumer name within group
        """
        # Build stream keys
        stream_keys = {f"{stream_prefix}:{symbol}": "0" for symbol in symbols}

        # Initialize base class with market data parser
        super().__init__(
            redis_client=redis_client,
            stream_keys=stream_keys,
            parser=parse_market_data_tick,
            consumer_group=consumer_group,
            consumer_name=consumer_name,
        )

        self.symbols = symbols
        self.stream_prefix = stream_prefix

        logger.info(f"MarketDataStreamConsumer initialized for symbols: {symbols}")

    async def get_latest_ticks(
        self, symbol: str, count: int = 10
    ) -> List[StreamTickData]:
        """Get latest ticks from stream for a symbol.

        Args:
            symbol: Symbol to get ticks for
            count: Number of ticks to retrieve

        Returns:
            List of StreamTickData
        """
        stream_key = f"{self.stream_prefix}:{symbol}"
        return await self.get_latest(stream_key, count)
