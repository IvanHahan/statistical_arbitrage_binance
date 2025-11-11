"""Exchange client protocol and interfaces.

This module defines the protocol that all exchange clients must implement
to work with the ExecutionEngine and other trading system components.
"""

from typing import TYPE_CHECKING, Any, Dict, Literal, Protocol

if TYPE_CHECKING:
    from src.execution.models import OrderInfo


class IExchangeClient(Protocol):
    """Protocol defining the contract for all exchange client implementations.

    All exchange clients (BinanceFuturesClient, BinanceSpotClient, etc.) must
    implement this protocol to work with the ExecutionEngine.

    The protocol ensures client-agnostic execution by providing a uniform interface
    for order placement, cancellation, and symbol metadata retrieval.

    All methods are async to support non-blocking I/O operations.
    """

    async def place_order(
        self, symbol: str, side: Literal["BUY", "SELL"], quantity: float, **kwargs: Any
    ) -> "OrderInfo":
        """Place a market order and return filled order details.

        This method handles the complete order lifecycle:
        1. Submit order to the exchange
        2. Wait for order fill confirmation
        3. Return execution details

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')
            side: Order side ('BUY' or 'SELL')
            quantity: Amount to buy/sell (in base currency units)
            **kwargs: Client-specific parameters (e.g., leverage, margin_mode for futures)

        Returns:
            OrderInfo with filled order details including:
            - order_id: Exchange order identifier
            - avg_price: Actual execution price
            - filled_qty: Amount filled (may differ from requested quantity)
            - commission: Trading fees
            - latency_ms: Execution time

        Raises:
            Exception: On order failure, timeout, or insufficient balance

        Note:
            - This method should handle retries internally for transient failures
            - For futures clients, leverage and margin_mode may be in kwargs
            - For spot clients, no leverage-related kwargs should be used
        """
        ...

    async def cancel_order(self, symbol: str, order_id: str) -> bool:
        """Cancel an existing order.

        Attempts to cancel an order that is still open on the exchange.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')
            order_id: Order identifier returned from place_order()

        Returns:
            True if cancellation succeeded, False otherwise

        Raises:
            Exception: On API errors or if order not found

        Note:
            - Returns False if order already filled or cancelled
            - May raise exception if order_id is invalid
        """
        ...

    async def get_symbol_info(self, symbol: str) -> Dict[str, Any]:
        """Get trading rules and metadata for a symbol.

        Retrieves exchange-specific information about a trading pair, including:
        - Minimum notional value
        - Lot size (step size for quantities)
        - Price tick size
        - Trading status (active/inactive)

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')

        Returns:
            Dictionary containing symbol metadata. Structure varies by exchange
            but typically includes:
            - 'symbol': Trading pair name
            - 'status': Trading status ('TRADING', 'HALTED', etc.)
            - 'baseAsset': Base currency (e.g., 'BTC')
            - 'quoteAsset': Quote currency (e.g., 'USDT')
            - 'filters': Trading rules (min/max quantities, prices, etc.)

        Raises:
            Exception: If symbol not found or API error

        Note:
            - Return structure is intentionally dict to accommodate different exchanges
            - Callers should handle exchange-specific field names
            - Consider caching results as symbol info rarely changes
        """
        ...
