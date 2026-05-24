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
from typing import Any, Dict, Optional, Tuple

from binance_common.configuration import ConfigurationRestAPI
from binance_sdk_derivatives_trading_usds_futures.derivatives_trading_usds_futures import (
    DerivativesTradingUsdsFutures,
)
from binance_sdk_spot.spot import Spot
from pydantic_settings import BaseSettings

from src.domain import (
    AccountInfo,
    Candlestick,
    LotSizeFilter,
    Order,
    PositionInfo,
    PriceFilter,
    SymbolInfo,
)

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


class BinanceClientConfig(BaseSettings):
    """Configuration settings for BinanceClient.

    Environment variables:
        BINANCE_TESTNET_API_KEY: API key for testnet
        BINANCE_TESTNET_API_SECRET: API secret for testnet
        BINANCE_LIVE_API_KEY: API key for live/mainnet
        BINANCE_LIVE_API_SECRET: API secret for live/mainnet
        BINANCE_TESTNET: Set to "true" to use testnet credentials and endpoints
        BINANCE_SDK: "futures" or "spot" (default: "futures")
    """

    testnet_api_key: str = ""
    testnet_api_secret: str = ""
    live_api_key: str = ""
    live_api_secret: str = ""
    testnet: bool = True
    sdk: str = "futures"  # 'futures' or 'spot'

    class Config:
        env_prefix = "binance_"

    @property
    def api_key(self) -> str:
        """Return the active API key based on testnet mode."""
        return self.testnet_api_key if self.testnet else self.live_api_key

    @property
    def api_secret(self) -> str:
        """Return the active API secret based on testnet mode."""
        return self.testnet_api_secret if self.testnet else self.live_api_secret


class BinanceRestClientConfig(BinanceClientConfig):
    rate_limit_config: RateLimitConfig = RateLimitConfig()
    retry_config: RetryConfig = RetryConfig()
    circuit_breaker_config: CircuitBreakerConfig = CircuitBreakerConfig()


class BinanceClient:

    def __init__(
        self,
        config: BinanceRestClientConfig,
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
        self.config = config
        if not config.api_key or not config.api_secret:
            raise ValueError("API key and secret key are required")
        self.rate_limiter = RateLimiter(self.config.rate_limit_config)
        self.circuit_breaker = CircuitBreaker(self.config.circuit_breaker_config)
        # Initialize Binance Futures client for REST API
        # Configure base URL for testnet or mainnet
        if self.config.sdk == "futures":
            self._setup_futures()
        else:
            self._setup_spot()

        logger.info(f"BinanceFuturesClient initialized (testnet={self.config.testnet})")

    def _setup_futures(self) -> None:
        base_url = (
            "https://testnet.binancefuture.com"
            if self.config.testnet
            else "https://fapi.binance.com"
        )
        binance_config = ConfigurationRestAPI(
            api_key=self.config.api_key,
            api_secret=self.config.api_secret,
            base_path=base_url,
        )
        self._client = DerivativesTradingUsdsFutures(
            config_rest_api=binance_config,
        )

    def _setup_spot(self) -> None:
        base_url = (
            "https://testnet.binance.vision"
            if self.config.testnet
            else "https://api.binance.com"
        )
        binance_config = ConfigurationRestAPI(
            api_key=self.config.api_key,
            api_secret=self.config.api_secret,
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

        for attempt in range(self.config.retry_config.max_retries):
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
                    wait_time = self.config.rate_limit_config.retry_after_ms / 1000.0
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

                if attempt < self.config.retry_config.max_retries - 1:
                    backoff_ms = self.config.retry_config.get_backoff_ms(attempt)
                    wait_time = backoff_ms / 1000.0
                    logger.warning(
                        f"{method} failed (attempt {attempt + 1}): {str(e)}, "
                        f"retrying in {wait_time:.2f}s"
                    )
                    await asyncio.sleep(wait_time)
                else:
                    error_msg = f"{method} failed after {self.config.retry_config.max_retries} attempts: {str(e)}"
                    logger.error(error_msg)
                    return False, {}, error_msg

        return (
            False,
            {},
            f"{method} failed after {self.config.retry_config.max_retries} attempts",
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

    async def account_balance(self) -> APIResponse:
        """Fetch futures account balance.

        Returns:
            APIResponse with futures account balance or error details
        """
        start_time = time.time()

        # Futures API uses 'account_information_v3' to get balance info
        # Weight: 5 for account information (TODO: verify actual weight)
        success, data, error = await self._make_request_with_retry(
            "futures_account_balance_v3", {}, weight=5
        )

        latency_ms = (time.time() - start_time) * 1000

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "BALANCE_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def account_info(self) -> AccountInfo:
        """Fetch futures account information.

        Returns:
            APIResponse with futures account information or error details
        """
        start_time = time.time()

        # Futures API uses 'account_information_v3' to get account info
        # Weight: 5 for account information (TODO: verify actual weight)
        success, data, error = await self._make_request_with_retry(
            "account_information_v3", {}, weight=5
        )

        latency_ms = (time.time() - start_time) * 1000

        if success and data:
            account_info = AccountInfo(**data)
            return account_info

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "ACCOUNT_INFO_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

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
        self,
        symbol: str,
        timeframe: str = "1m",
        start_time: int = None,
        end_time: int = None,
        limit: int = 100,
        timeout: float = 5,
        max_retries: int = 5,
    ) -> list[Candlestick]:
        """Fetch OHLCV (candlestick) data for a futures symbol with timeout and retry.

        Args:
            symbol: Futures pair symbol (e.g., 'BTCUSDT')
            timeframe: Timeframe (default '1m')
            limit: Number of candles to return (default 100)
            timeout: Timeout in seconds for each request (default 10.0)
            max_retries: Number of retries on failure (default 3)

        Returns:
            List of Candlestick objects with OHLCV data

        Raises:
            BinanceClientError: If API call fails after retries
        """
        weight = max(1, limit // 100)
        last_error = None
        for attempt in range(1, max_retries + 1):
            try:
                # Use asyncio.wait_for to enforce timeout
                coro = self._make_request_with_retry(
                    "kline_candlestick_data",
                    {
                        "symbol": symbol,
                        "interval": timeframe,
                        "limit": limit,
                        "start_time": start_time,
                        "end_time": end_time,
                    },
                    weight=weight,
                )
                success, data, error = await asyncio.wait_for(coro, timeout=timeout)
                if not success:
                    last_error = error
                    logger.warning(f"fetch_ohlcv attempt {attempt} failed: {error}")
                    await asyncio.sleep(1.5 * attempt)
                    continue
                if not data:
                    return []
                # Parse raw data into Candlestick objects
                candlesticks = []
                for row in data:
                    try:
                        candlestick = Candlestick(
                            open_time=float(row[0]),
                            open=float(row[1]),
                            high=float(row[2]),
                            low=float(row[3]),
                            close=float(row[4]),
                            volume=float(row[5]),
                            close_time=float(row[6]),
                            slow_ema=0.0,
                            fast_ema=0.0,
                        )
                        candlesticks.append(candlestick)
                    except (ValueError, IndexError, TypeError) as e:
                        logger.warning(
                            f"Failed to parse candlestick data: {e}, row: {row}"
                        )
                        continue
                logger.debug(f"Fetched {len(candlesticks)} candlesticks for {symbol}")
                return candlesticks
            except asyncio.TimeoutError:
                last_error = f"Timeout after {timeout}s"
                logger.warning(
                    f"fetch_ohlcv attempt {attempt} timed out after {timeout}s"
                )
                await asyncio.sleep(1.5 * attempt)
            except Exception as e:
                last_error = str(e)
                logger.warning(f"fetch_ohlcv attempt {attempt} exception: {e}")
                await asyncio.sleep(1.5 * attempt)
        raise BinanceClientError(
            f"Failed to fetch OHLCV data after {max_retries} attempts: {last_error}"
        )

    async def fetch_pos_info(self, symbol: str) -> APIResponse:
        start_time = time.time()
        success, data, error = await self._make_request_with_retry(
            "position_information_v2",
            {"symbol": symbol},
            weight=5,
        )
        latency_ms = (time.time() - start_time) * 1000
        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "API_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def place_order(self, order: Order) -> Order:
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
                client_order_id=data["client_order_id"],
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

    async def get_symbol_info(self, symbol: str) -> SymbolInfo:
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

        price_filter = next(
            (f for f in filters if f["filter_type"] == "PRICE_FILTER"),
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
            price_filter=PriceFilter(
                min_price=price_filter["min_price"],
                max_price=price_filter["max_price"],
                tick_size=price_filter["tick_size"],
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

    async def set_margin_type(self, symbol: str, margin_type: str) -> APIResponse:
        """Set margin type (ISOLATED or CROSSED) for a futures symbol.

        Args:
            symbol: Futures pair symbol (e.g., 'BTCUSDT')
            margin_type: Margin type - either 'ISOLATED' or 'CROSSED'

        Returns:
            APIResponse with margin type configuration result

        Note:
            - No action is taken if the symbol is already set to the specified margin type
            - This endpoint returns error code -4046 if margin type is already set
        """
        if margin_type not in ["ISOLATED", "CROSSED"]:
            return APIResponse(
                success=False,
                data=None,
                error={
                    "code": "INVALID_MARGIN_TYPE",
                    "message": f"Invalid margin type: {margin_type}. Must be 'ISOLATED' or 'CROSSED'",
                },
                latency_ms=0,
            )

        start_time = time.time()

        # Weight: 1 for margin type change (TODO: verify actual weight)
        success, data, error = await self._make_request_with_retry(
            "change_margin_type",
            {"symbol": symbol, "margin_type": margin_type},
            weight=1,
        )

        latency_ms = (time.time() - start_time) * 1000

        logger.info(
            f"Set margin type for {symbol} to {margin_type} (success={success})"
        )

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "MARGIN_TYPE_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def get_position_info(self, symbol: Optional[str] = None) -> PositionInfo:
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
            "position_information_v2", params, weight=5
        )

        latency_ms = (time.time() - start_time) * 1000

        if success and data:
            data = data[0]
            positionInfo = PositionInfo(
                symbol=data.symbol,
                break_even_price=float(data.break_even_price),
                entry_price=float(data.entry_price),
                is_auto_add_margin=bool(data.is_auto_add_margin),
                isolated_margin=float(data.isolated_margin),
                isolated_wallet=float(data.isolated_wallet),
                leverage=int(data.leverage),
                liquidation_price=float(data.liquidation_price),
                margin_type=data.margin_type.upper(),
                mark_price=float(data.mark_price),
                position_amt=float(data.position_amt),
                position_side=data.position_side,
                un_realized_profit=float(data.un_realized_profit),
                update_time=int(data.update_time),
            )
            return positionInfo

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

    async def get_exchange_info(self) -> Dict[str, Any]:
        """Fetch exchange information including all trading symbols.

        Returns:
            Dictionary with exchange info and list of all trading symbols

        Raises:
            BinanceClientError: If API call fails
        """
        start_time = time.time()
        success, data, error = await self._make_request_with_retry(
            "exchange_information", {}, weight=10
        )

        if not success:
            raise BinanceClientError(f"Failed to get exchange info: {error}")

        latency_ms = (time.time() - start_time) * 1000
        logger.debug(f"Fetched exchange info (latency={latency_ms:.2f}ms)")

        return data

    async def get_ticker_24h(self, symbol: str) -> Dict[str, Any]:
        """Fetch 24-hour ticker data for a symbol.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')

        Returns:
            Dictionary with 24h ticker data including volume

        Raises:
            BinanceClientError: If API call fails
        """
        start_time = time.time()
        success, data, error = await self._make_request_with_retry(
            "ticker24hr_price_change_statistics",
            {"symbol": symbol},
            weight=1,
        )

        if not success:
            raise BinanceClientError(f"Failed to get ticker for {symbol}: {error}")

        latency_ms = (time.time() - start_time) * 1000
        logger.debug(f"Fetched ticker for {symbol} (latency={latency_ms:.2f}ms)")

        return data

    def get_status(self) -> Dict[str, Any]:
        """Get client status information.

        Returns:
            Dictionary with status information
        """
        return {
            "testnet": self.config.testnet,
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
