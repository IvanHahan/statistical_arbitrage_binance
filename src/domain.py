import uuid
from typing import Literal, Optional

from pydantic import BaseModel, Field


class Order(BaseModel):
    """Represents a trading order."""

    symbol: str
    side: Literal["BUY", "SELL"]
    qty: Optional[float] = None  # Quantity to trade
    quote_qty: Optional[float] = None  # Quote amount for the trade
    order_type: Literal["limit", "market"]  # 'limit' or 'market'
    price: Optional[float] = None  # Required for limit orders
    client_order_id: str = Field(
        default_factory=lambda: str(uuid.uuid4()),
        json_schema_extra={"description": "GUID for idempotency"},
    )
    status: Literal["NEW", "FILLED", "PARTIAL", "CANCELED", "REJECTED"] = "NEW"
    order_id: Optional[str] = None  # Exchange-assigned order ID
    filled_qty: float = 0.0
    avg_price: float = 0.0
    commission: float = 0.0
    latency_ms: int = 0
    market: Literal["spot", "futures"] = "futures"  # Market type
