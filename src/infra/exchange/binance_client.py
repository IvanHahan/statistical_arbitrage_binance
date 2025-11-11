"""Binance Futures API client with async support, rate limiting, and error handling.

Provides a wrapper around binance-sdk-derivatives-trading-usds-futures for futures interactions:
- REST API calls for perpetual futures market data and order management
- Native WebSocket connections for real-time price feeds
- Weight-based rate limiting (2400 weight/min per Binance Futures limits)
  * Different endpoints have different weights (1-50)
  * Rate limiter tracks total weight consumed, not just request count
  * See: https://binance-docs.github.io/apidocs/futures/en/#limits
- Circuit breaker pattern for API resilience
- Error handling and retry logic with exponential backoff
- Prometheus metrics for monitoring API health and performance
- Leverage configuration and position management for futures trading

Implements IExchangeClient protocol to provide a uniform interface for order execution,
cancellation, and symbol metadata retrieval.

Note: Each API method specifies its weight in the _make_request_with_retry call.
      Weights are placeholder values and should be verified against Binance docs.
"""

import asyncio
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from binance_common.configuration import ConfigurationRestAPI
from binance_sdk_derivatives_trading_usds_futures.derivatives_trading_usds_futures import (
    DerivativesTradingUsdsFutures,
)
from binance_sdk_spot.spot import Spot

from src.domain import LotSizeFilter, Order, SymbolInfo

# Import metrics
from src.monitoring.metrics import (
    binance_api_errors_total,
    binance_api_request_latency_seconds,
    binance_api_requests_total,
)
from src.utils.logging import logger

from .data_model import APIRequest, APIResponse
from .utils import (
    APIResponse,
    CircuitBreaker,
    CircuitBreakerConfig,
    RateLimitConfig,
    RateLimiter,
    RetryConfig,
)


class BinanceClientError(Exception):
    """Base exception for Binance API errors."""

    pass


class BinanceClient:

    def __init__(
        self,
        api_key: str,
        secret_key: str,
        testnet: bool = False,
        sdk: str = "futures",
        rate_limit_config: Optional[RateLimitConfig] = None,
        retry_config: Optional[RetryConfig] = None,
        circuit_breaker_config: Optional[CircuitBreakerConfig] = None,
    ):
        """Initialize Binance Futures client.

        Args:
            api_key: Binance API key
            secret_key: Binance secret key
            testnet: Whether to use testnet (default False for mainnet)
            rate_limit_config: Rate limiting configuration
            retry_config: Retry configuration
            circuit_breaker_config: Circuit breaker configuration

        Raises:
            ValueError: If API credentials are invalid
        """
        if not api_key or not secret_key:
            raise ValueError("API key and secret key are required")

        self.api_key = api_key
        self.secret_key = secret_key
        self.testnet = testnet

        # Initialize configurations
        self.rate_limit_config = rate_limit_config or RateLimitConfig()
        self.retry_config = retry_config or RetryConfig()
        self.circuit_breaker_config = circuit_breaker_config or CircuitBreakerConfig()

        # Initialize components
        self.rate_limiter = RateLimiter(self.rate_limit_config)
        self.circuit_breaker = CircuitBreaker(self.circuit_breaker_config)

        # Initialize Binance Futures client for REST API
        # Configure base URL for testnet or mainnet
        self.sdk = sdk
        if sdk == "futures":
            self._setup_futures()
        else:
            self._setup_spot()

        # WebSocket state
        self._ws_active = False
        self._event_loop: Optional[asyncio.AbstractEventLoop] = None
        self._ws_connections: Dict[str, Any] = {}  # Track open connections by symbol
        self._ws_lock = asyncio.Lock()

        logger.info(f"BinanceFuturesClient initialized (testnet={testnet})")

    def _setup_futures(self) -> None:
        base_url = (
            "https://testnet.binancefuture.com"
            if self.testnet
            else "https://fapi.binance.com"
        )
        binance_config = ConfigurationRestAPI(
            api_key=self.api_key,
            api_secret=self.secret_key,
            base_path=base_url,
        )
        self._client = DerivativesTradingUsdsFutures(
            config_rest_api=binance_config,
        )

    def _setup_spot(self) -> None:
        base_url = (
            "https://testnet.binance.vision"
            if self.testnet
            else "https://api.binance.com"
        )
        binance_config = ConfigurationRestAPI(
            api_key=self.api_key,
            api_secret=self.secret_key,
            base_path=base_url,
        )
        self._client = Spot(
            config_rest_api=binance_config,
        )

    async def _apply_rate_limit(self, weight: int = 1) -> None:
        """Apply rate limiting before making API calls.

        Args:
            weight: API request weight (different endpoints have different weights).
                   Consumes 'weight' tokens from the rate limiter bucket.
        """
        await self.rate_limiter.acquire(tokens=weight)

    async def _make_request_with_retry(
        self,
        method: str,
        params: Dict[str, Any],
        weight: int = 1,
        market: str = "futures",
    ) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """Make API request with retry logic.

        Args:
            method: Futures client method name (e.g., 'ticker24hr', 'new_order')
            params: Method parameters
            weight: API request weight for rate limiting (default 1)

        Returns:
            Tuple of (success, data, error_message)
        """
        if not self.circuit_breaker.allow_request():
            error_msg = "Circuit breaker is open, rejecting request"
            logger.error(error_msg)
            return False, {}, error_msg

        for attempt in range(self.retry_config.max_retries):
            try:
                await self._apply_rate_limit(weight=weight)

                start_time = time.time()
                # Get the method from client.rest_api and execute in thread pool
                futures_method = getattr(self._client.rest_api, method)
                # Run synchronous binance-connector method in thread pool
                api_response = await asyncio.to_thread(futures_method, **params)
                latency_ms = (time.time() - start_time) * 1000

                # Extract data from ApiResponse object
                result = (
                    api_response.data()
                    if hasattr(api_response, "data") and callable(api_response.data)
                    else api_response
                )

                # Convert Pydantic models to dict for consistency
                if hasattr(result, "model_dump"):
                    result = result.model_dump()
                elif hasattr(result, "dict"):
                    result = result.dict()

                # binance SDK uses oneOf schema which wraps data in 'actual_instance'
                if isinstance(result, dict) and "actual_instance" in result:
                    result = result["actual_instance"]

                self.circuit_breaker.record_success()

                # Emit metrics
                try:
                    binance_api_requests_total.labels(
                        endpoint=method, method="GET"
                    ).inc()
                    binance_api_request_latency_seconds.labels(endpoint=method).observe(
                        latency_ms / 1000.0
                    )
                except Exception as e:
                    logger.warning(f"Failed to record API metrics: {e}")

                logger.debug(
                    f"{method} succeeded (latency: {latency_ms:.2f}ms, attempt {attempt + 1})"
                )

                return True, result, None

            except Exception as e:
                # Check if it's a rate limit error
                error_str = str(e).lower()
                if "rate" in error_str and "limit" in error_str:
                    wait_time = self.rate_limit_config.retry_after_ms / 1000.0
                    logger.warning(f"Rate limited, waiting {wait_time}s before retry")
                    try:
                        from src.monitoring.metrics import binance_api_rate_limit_hits

                        binance_api_rate_limit_hits.inc()
                    except Exception:
                        pass
                    await asyncio.sleep(wait_time)
                    continue

                # Record failure
                self.circuit_breaker.record_failure()

                # Emit error metric
                try:
                    error_code = "unknown"
                    # Try to extract error code from response
                    if hasattr(e, "status_code"):
                        error_code = str(e.status_code)
                    binance_api_errors_total.labels(
                        endpoint=method, error_code=error_code
                    ).inc()
                except Exception:
                    pass

                if attempt < self.retry_config.max_retries - 1:
                    backoff_ms = self.retry_config.get_backoff_ms(attempt)
                    wait_time = backoff_ms / 1000.0
                    logger.warning(
                        f"{method} failed (attempt {attempt + 1}): {str(e)}, "
                        f"retrying in {wait_time:.2f}s"
                    )
                    await asyncio.sleep(wait_time)
                else:
                    error_msg = f"{method} failed after {self.retry_config.max_retries} attempts: {str(e)}"
                    logger.error(error_msg)
                    return False, {}, error_msg

        return (
            False,
            {},
            f"{method} failed after {self.retry_config.max_retries} attempts",
        )

    async def test_connection(self) -> bool:
        """Test connection to Binance Futures API.

        This is useful for verifying that API credentials are valid and the
        connection to Binance Futures is working correctly.

        Returns:
            bool: True if connection is successful, False otherwise
        """
        try:
            response = await self.fetch_balance()
            if response.success:
                logger.info("Successfully connected to Binance Futures API")
                return True
            else:
                logger.error(f"Connection test failed: {response.error}")
                return False
        except Exception as e:
            logger.error(f"Connection test error: {e}")
            return False

    def get_rate_limit_status(self) -> Dict[str, Any]:
        """Get current rate limiter status.

        Returns:
            dict: Rate limit information including:
                - current_tokens: Current available weight tokens
                - max_tokens: Maximum weight capacity (2400 for Futures)
                - usage_percentage: Percentage of capacity used (0-100)
                - remaining_percentage: Percentage of capacity remaining (0-100)
        """
        current_rate = self.rate_limiter.get_current_rate()
        tokens = self.rate_limiter.tokens
        max_tokens = self.rate_limiter.max_tokens

        return {
            "current_tokens": tokens,
            "max_tokens": max_tokens,
            "usage_percentage": 100 - current_rate,
            "remaining_percentage": current_rate,
        }

    async def fetch_ticker(self, symbol: str) -> APIResponse:
        """Fetch ticker information for a perpetual futures symbol.

        Args:
            symbol: Futures pair symbol (e.g., 'BTCUSDT')

        Returns:
            APIResponse with ticker data or error information
        """
        start_time = time.time()

        # Futures API uses 'ticker24hr_price_change_statistics' for 24hr ticker price
        # Weight: 1 for single symbol (TODO: verify actual weight from Binance docs)
        success, data, error = await self._make_request_with_retry(
            "ticker24hr_price_change_statistics", {"symbol": symbol}, weight=1
        )

        latency_ms = (time.time() - start_time) * 1000

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "API_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def fetch_order_book(self, symbol: str, limit: int = 20) -> APIResponse:
        """Fetch order book for a futures symbol.

        Args:
            symbol: Futures pair symbol (e.g., 'BTCUSDT')
            limit: Number of orders to return (default 20)

        Returns:
            APIResponse with order book data or error information
        """
        start_time = time.time()

        # Futures API uses 'order_book' for order book
        # Weight: varies by limit (TODO: verify - typically 1-5 for small limits, 10-50 for large)
        weight = 5 if limit <= 100 else 10
        success, data, error = await self._make_request_with_retry(
            "order_book", {"symbol": symbol, "limit": limit}, weight=weight
        )

        latency_ms = (time.time() - start_time) * 1000

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "API_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def fetch_ohlcv(
        self, symbol: str, timeframe: str = "1m", limit: int = 100
    ) -> APIResponse:
        """Fetch OHLCV (candlestick) data for a futures symbol.

        Args:
            symbol: Futures pair symbol (e.g., 'BTCUSDT')
            timeframe: Timeframe (default '1m')
            limit: Number of candles to return (default 100)

        Returns:
            APIResponse with OHLCV data or error information
        """
        start_time = time.time()

        # Futures API uses 'kline_candlestick_data' for OHLCV data
        # Weight: 1 per 100 candles (TODO: verify actual weight calculation)
        weight = max(1, limit // 100)
        success, data, error = await self._make_request_with_retry(
            "kline_candlestick_data",
            {"symbol": symbol, "interval": timeframe, "limit": limit},
            weight=weight,
        )

        latency_ms = (time.time() - start_time) * 1000

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "API_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def place_order(self, order: Order) -> Order:
        """Create a new futures order.

        Args:
            symbol: Futures pair symbol (e.g., 'BTCUSDT')
            order_type: Order type ('LIMIT', 'MARKET', etc.) - uppercase for binance
            side: Order side ('BUY' or 'SELL') - uppercase for binance
            amount: Order amount (quantity)
            quote_amount: Quote order quantity (for MARKET orders)
            price: Order price (required for limit orders)
            params: Additional parameters (e.g., leverage, positionSide)

        Returns:
            APIResponse with order information or error details
        """
        start_time = time.time()

        request_params: Dict[str, Any] = {
            "symbol": order.symbol,
            "side": order.side.upper(),
            "type": order.order_type.upper(),
            "quantity": order.qty,
            "new_client_order_id": order.client_order_id,
            "price": order.price,
        }
        if order.order_type == "limit":
            request_params["time_in_force"] = "GTC"  # Good Till Cancel by default
        # Weight: 1 for order placement
        success, data, error = await self._make_request_with_retry(
            "new_order", request_params, weight=1
        )

        latency_ms = (time.time() - start_time) * 1000

        if not success:
            raise BinanceClientError(
                f"Failed to place order: {error}",
            )

        # Parse Binance response into OrderInfo using snake_case
        order.order_id = str(data["order_id"])
        order.filled_qty = float(data["executed_qty"])
        order.avg_price = float(data["avg_price"])
        order.latency_ms = int(latency_ms)
        order.status = data["status"]

        logger.info(
            f"Futures order placed: {order.symbol} {order.side} {order.qty} "
            f"(avg_price={order.avg_price}, filled={order.filled_qty})"
        )

        return order

    async def cancel_order(self, symbol: str, order_id: str) -> bool:
        """Cancel an existing futures order (implements IExchangeClient).

        Args:
            symbol: Futures pair symbol (e.g., 'BTCUSDT')
            order_id: Order ID to cancel

        Returns:
            True if cancellation succeeded, False otherwise

        Raises:
            Exception: On API errors or if order not found
        """
        start_time = time.time()

        # Weight: 1 for order cancellation
        success, data, error = await self._make_request_with_retry(
            "cancel_order", {"symbol": symbol, "order_id": int(order_id)}, weight=1
        )

        latency_ms = (time.time() - start_time) * 1000

        logger.info(
            f"Futures order cancelled: {symbol} {order_id} (success={success}, latency={latency_ms:.2f}ms)"
        )

        return success

    async def fetch_order(self, symbol: str, order_id: str) -> Order:
        """Fetch futures order status and details.

        Args:
            symbol: Futures pair symbol
            order_id: Order ID to fetch

        Returns:
            APIResponse with order details including:
                - orderId: Order ID
                - status: Order status (NEW, PARTIALLY_FILLED, FILLED, CANCELED, REJECTED, EXPIRED)
                - executedQty: Filled quantity
                - cumQuote: Total quote amount filled
        """
        start_time = time.time()

        # Weight: 1 for order query (TODO: verify actual weight)
        success, data, error = await self._make_request_with_retry(
            "query_order", {"symbol": symbol, "order_id": int(order_id)}, weight=1
        )

        latency_ms = (time.time() - start_time) * 1000

        logger.debug(
            f"Fetched futures order status: {symbol} {order_id} (success={success})"
        )

        if success:
            return Order(
                symbol=symbol,
                order_id=str(data["order_id"]),
                status=data["status"],
                filled_qty=float(data["executed_qty"]),
                avg_price=float(data["avg_price"]),
                side=data["side"],
                order_type=data["type"].lower(),
                latency_ms=int(latency_ms),
            )
        else:
            raise BinanceClientError(
                f"Failed to fetch order: {error}",
            )

    async def fetch_balance(self) -> APIResponse:
        """Fetch futures account balance.

        Returns:
            APIResponse with futures account balance or error details
        """
        start_time = time.time()

        # Futures API uses 'account_information_v3' to get balance info
        # Weight: 5 for account information (TODO: verify actual weight)
        success, data, error = await self._make_request_with_retry(
            "account_information_v3", {}, weight=5
        )

        latency_ms = (time.time() - start_time) * 1000

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "BALANCE_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def get_symbol_info(self, symbol: str) -> Dict[str, Any]:
        """Get trading rules and metadata for a symbol (implements IExchangeClient).

        Retrieves exchange-specific information about a trading pair, including:
        - Minimum notional value
        - Lot size (step size for quantities)
        - Price tick size
        - Trading status (active/inactive)

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')

        Returns:
            Dictionary containing symbol metadata including:
            - symbol: Trading pair name
            - status: Trading status ('TRADING', 'HALTED', etc.)
            - baseAsset: Base currency (e.g., 'BTC')
            - quoteAsset: Quote currency (e.g., 'USDT')
            - filters: Trading rules (min/max quantities, prices, etc.)
            - quantityPrecision: Precision for quantity
            - pricePrecision: Precision for price

        Raises:
            Exception: If symbol not found or API error
        """
        start_time = time.time()

        # Weight: 1 for single symbol query
        success, data, error = await self._make_request_with_retry(
            "exchange_information", {}, weight=1
        )

        if not success:
            raise BinanceClientError(f"Failed to get symbol info: {error}")

        # Extract info for the specific symbol
        if "symbols" not in data:
            raise BinanceClientError(f"Unexpected response format: {data}")

        symbol_info = next((s for s in data["symbols"] if s["symbol"] == symbol), None)

        if not symbol_info:
            raise BinanceClientError(f"Symbol {symbol} not found")

        latency_ms = (time.time() - start_time) * 1000

        filters = symbol_info.get("filters", [])
        lot_size_filter = next(
            (f for f in filters if f["filter_type"] == "LOT_SIZE"),
            None,
        )

        logger.debug(
            f"Fetched futures symbol info for {symbol} (latency={latency_ms:.2f}ms)"
        )

        return SymbolInfo(
            symbol=symbol_info["symbol"],
            base_asset_precision=symbol_info["base_asset_precision"],
            quantity_precision=symbol_info["quantity_precision"],
            quote_precision=symbol_info["quote_precision"],
            price_precision=symbol_info["price_precision"],
            lot_size_filter=LotSizeFilter(
                min_qty=lot_size_filter["min_qty"],
                max_qty=lot_size_filter["max_qty"],
                step_size=lot_size_filter["step_size"],
            ),
        )

    async def set_leverage(self, symbol: str, leverage: int) -> APIResponse:
        """Set leverage for a futures symbol.

        Args:
            symbol: Futures pair symbol (e.g., 'BTCUSDT')
            leverage: Leverage multiplier (1-125, typically 2-5 for pairs trading)

        Returns:
            APIResponse with leverage configuration result
        """
        start_time = time.time()

        # Weight: 1 for leverage change (TODO: verify actual weight)
        success, data, error = await self._make_request_with_retry(
            "change_initial_leverage",
            {"symbol": symbol, "leverage": leverage},
            weight=1,
        )

        latency_ms = (time.time() - start_time) * 1000

        logger.info(f"Set leverage for {symbol} to {leverage}x (success={success})")

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "LEVERAGE_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def get_position_info(self, symbol: Optional[str] = None) -> APIResponse:
        """Get current futures position information.

        Args:
            symbol: Optional symbol to get position for. If None, returns all positions.

        Returns:
            APIResponse with position information including:
                - positionAmt: Current position amount
                - entryPrice: Average entry price
                - unrealizedProfit: Unrealized P&L
                - leverage: Current leverage
                - liquidationPrice: Liquidation price
        """
        start_time = time.time()

        params = {"symbol": symbol} if symbol else {}
        # Weight: 5 for position info (TODO: verify actual weight)
        success, data, error = await self._make_request_with_retry(
            "position_information_v3", params, weight=5
        )

        latency_ms = (time.time() - start_time) * 1000

        logger.debug(
            f"Fetched position info for {symbol or 'all symbols'} (success={success})"
        )

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "POSITION_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def get_funding_rate(self, symbol: str, limit: int = 1) -> APIResponse:
        """Get funding rate history for a futures symbol.

        Args:
            symbol: Futures pair symbol (e.g., 'BTCUSDT')
            limit: Number of records to return (default 1 for latest)

        Returns:
            APIResponse with funding rate data including:
                - fundingRate: Current funding rate
                - fundingTime: Next funding time
        """
        start_time = time.time()

        # Weight: 1 for funding rate (TODO: verify actual weight)
        success, data, error = await self._make_request_with_retry(
            "get_funding_rate_history", {"symbol": symbol, "limit": limit}, weight=1
        )

        latency_ms = (time.time() - start_time) * 1000

        logger.debug(f"Fetched funding rate for {symbol} (success={success})")

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "FUNDING_RATE_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def close(self) -> None:
        """Close the futures client connection and all WebSocket connections."""
        self._ws_active = False

        # Close all tracked WebSocket connections
        async with self._ws_lock:
            connections_to_close = list(self._ws_connections.values())
            self._ws_connections.clear()

        for connection in connections_to_close:
            try:
                await connection.close_connection(close_session=True)
                logger.debug("Closed WebSocket connection during cleanup")
            except Exception as e:
                logger.warning(f"Error closing WebSocket connection: {e}")

        logger.info("BinanceFuturesClient closed")

    async def watch_ticker(
        self,
        symbols: Union[str, List[str]],
        callback: Optional[Callable] = None,
    ) -> None:
        """Watch real-time book ticker updates (best bid/ask) for one or more symbols.

        Creates a WebSocket connection and streams best bid/ask price updates.
        This method runs indefinitely until cancelled.

        Args:
            symbols: Single symbol string (e.g., 'BTCUSDT') or list of symbols
            callback: Optional async callback function to receive ticker updates.
                     Signature: async def callback(symbol: str, ticker: Dict)
                     where ticker contains: {'s': symbol, 'b': best_bid, 'a': best_ask, ...}

        Example:
            # Watch single symbol
            async def on_ticker(symbol, data):
                print(f"{symbol}: bid={data['b']}, ask={data['a']}")

            task = asyncio.create_task(client.watch_ticker('BTCUSDT', on_ticker))
            await asyncio.sleep(10)
            task.cancel()

            # Watch multiple symbols
            await client.watch_ticker(['BTCUSDT', 'ETHUSDT'], on_ticker)
        """
        # Normalize input to list
        symbol_list = [symbols] if isinstance(symbols, str) else symbols

        if not symbol_list:
            raise ValueError("At least one symbol must be provided")

        # Store event loop for callback scheduling
        self._event_loop = asyncio.get_event_loop()

        # Create connection ID for tracking
        connection_id = (
            symbol_list[0]
            if len(symbol_list) == 1
            else "_multi_" + "_".join(sorted(symbol_list))
        )

        connection = None
        try:
            # Create a new WebSocket connection
            connection = await self._client.websocket_streams.create_connection()
            logger.debug(
                f"Created WebSocket connection for {len(symbol_list)} symbol(s)"
            )

            # Track the connection
            async with self._ws_lock:
                self._ws_connections[connection_id] = connection

            # Subscribe to ticker streams for all symbols
            streams = []
            for symbol in symbol_list:
                if self.sdk == "futures":
                    stream = await connection.individual_symbol_book_ticker_streams(
                        symbol=symbol.lower()
                    )
                else:
                    stream = await connection.ticker(  # type: ignore
                        symbol=symbol.upper()
                    )
                streams.append(stream)
                logger.debug(f"Created book ticker stream for {symbol}")

            # Define message handler
            def message_handler(data):
                """Handle incoming book ticker message.

                The data parameter is a Pydantic model from the futures SDK.
                We convert it to a dict for consistency with the callback interface.
                """
                try:
                    if callback and self._event_loop:
                        # Convert Pydantic model to dict
                        if hasattr(data, "model_dump"):
                            data_dict = data.model_dump()
                        elif hasattr(data, "dict"):
                            data_dict = data.dict()
                        else:
                            data_dict = dict(data) if isinstance(data, dict) else {}

                        # Extract symbol from message
                        msg_symbol = data_dict.get("s", "").upper()
                        if msg_symbol:
                            logger.debug(f"Received book ticker for {msg_symbol}")
                            # Schedule callback in the event loop
                            asyncio.run_coroutine_threadsafe(
                                callback(msg_symbol, data_dict), self._event_loop
                            )
                except Exception as e:
                    logger.error(f"Error in WebSocket handler: {e}", exc_info=True)

            # Register message handler on all streams
            if callback:
                for stream in streams:
                    stream.on("message", message_handler)
                logger.info(f"Registered handlers for {len(symbol_list)} symbol(s)")

            logger.info(f"Watching book ticker for: {symbol_list}")

            # Keep connection alive while watching
            try:
                while True:
                    await asyncio.sleep(1)
            except asyncio.CancelledError:
                logger.debug(f"WebSocket watch_ticker cancelled for {connection_id}")
                raise

        except Exception as e:
            logger.error(f"Error in watch_ticker: {e}", exc_info=True)
            raise
        finally:
            # Clean up connection
            if connection:
                try:
                    await connection.close_connection(close_session=True)
                    logger.debug("Closed WebSocket connection")
                except Exception as e:
                    logger.warning(f"Error closing WebSocket: {e}")

            # Remove from tracking
            async with self._ws_lock:
                self._ws_connections.pop(connection_id, None)

    def get_status(self) -> Dict[str, Any]:
        """Get client status information.

        Returns:
            Dictionary with status information
        """
        return {
            "testnet": self.testnet,
            "ws_active": self._ws_active,
            "circuit_breaker_state": self.circuit_breaker.state,
            "rate_limit_usage": self.rate_limiter.get_current_rate(),
        }

    async def __aenter__(self):
        """Async context manager entry."""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        await self.close()


__all__ = [
    "BinanceFuturesClient",
    "RateLimitConfig",
    "RetryConfig",
    "CircuitBreakerConfig",
    "APIRequest",
    "APIResponse",
    "RateLimiter",
    "CircuitBreaker",
]
