from typing import Literal

from pydantic import BaseModel


class OrderInfo(BaseModel):
    """Information about a filled order returned by exchange clients.

    This is the return value from IExchangeClient.place_order() and represents
    the actual execution details from the exchange.

    Attributes:
        order_id: Unique order identifier from the exchange
        symbol: Trading pair symbol (e.g., 'BTCUSDT')
        side: Order side ('BUY' or 'SELL')
        avg_price: Average fill price for the order
        filled_qty: Quantity that was filled
        commission: Trading fee paid for this order
        latency_ms: Time taken from order submission to fill confirmation (milliseconds)
    """

    order_id: str
    symbol: str
    side: Literal["BUY", "SELL"]
    avg_price: float
    filled_qty: float
    commission: float
    latency_ms: int
