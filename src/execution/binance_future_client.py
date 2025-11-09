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

Note: Each API method specifies its weight in the _make_request_with_retry call.
      Weights are placeholder values and should be verified against Binance docs.
"""

import asyncio
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from binance_common.configuration import ConfigurationRestAPI
from binance_sdk_derivatives_trading_usds_futures.derivatives_trading_usds_futures import (
    DerivativesTradingUsdsFutures,
)
from pydantic import BaseModel, Field

# Import metrics
from src.monitoring.metrics import (
    binance_api_errors_total,
    binance_api_request_latency_seconds,
    binance_api_requests_total,
    binance_circuit_breaker_state,
)
from src.utils.logging import logger


class RateLimitConfig(BaseModel):
    """Configuration for rate limiting."""

    limit_per_minute: int = Field(
        default=2400,
        description="API weight limit per minute (Binance Futures default)",
    )
    window_size_seconds: int = Field(
        default=60, description="Time window for rate limiting"
    )
    retry_after_ms: int = Field(
        default=100, description="Milliseconds to wait before retry when rate limited"
    )


class RetryConfig(BaseModel):
    """Configuration for retry logic."""

    max_retries: int = Field(default=3, description="Maximum number of retries")
    base_backoff_ms: int = Field(
        default=100, description="Base backoff in milliseconds for exponential backoff"
    )
    max_backoff_ms: int = Field(
        default=5000, description="Maximum backoff in milliseconds"
    )

    def get_backoff_ms(self, attempt: int) -> int:
        """Calculate backoff time for exponential backoff with jitter."""
        backoff = self.base_backoff_ms * (2**attempt)
        # Cap at max_backoff and add jitter (±10%)
        backoff = min(backoff, self.max_backoff_ms)
        import random

        jitter = backoff * random.uniform(-0.1, 0.1)
        return int(backoff + jitter)


class CircuitBreakerConfig(BaseModel):
    """Configuration for circuit breaker pattern."""

    failure_threshold: int = Field(
        default=5, description="Number of failures before circuit opens"
    )
    recovery_timeout_seconds: int = Field(
        default=60, description="Seconds before attempting to close circuit"
    )
    success_threshold: int = Field(
        default=3, description="Successes needed to close circuit after half-open"
    )


class APIRequest(BaseModel):
    """Metadata for an API request."""

    method: str
    params: Dict[str, Any]
    timestamp: datetime = Field(default_factory=datetime.utcnow)


class APIResponse(BaseModel):
    """Standardized API response format."""

    success: bool
    data: Optional[Any] = None  # Can be dict, list, or other types
    error: Optional[Dict[str, Any]] = None
    latency_ms: float
    timestamp: datetime = Field(default_factory=datetime.utcnow)


class RateLimiter:
    """Token bucket rate limiter with async support."""

    def __init__(self, config: RateLimitConfig):
        """Initialize rate limiter.

        Args:
            config: RateLimitConfig with rate limit settings
        """
        self.config = config
        self.tokens = float(config.limit_per_minute)
        self.max_tokens = float(config.limit_per_minute)
        self.last_refill = time.time()
        self._lock = asyncio.Lock()

    def _refill_tokens(self) -> None:
        """Refill tokens based on time passed (not async)."""
        now = time.time()
        time_passed = now - self.last_refill

        # Refill tokens based on time passed
        refill_rate = self.max_tokens / self.config.window_size_seconds
        tokens_to_add = time_passed * refill_rate
        self.tokens = min(self.max_tokens, self.tokens + tokens_to_add)
        self.last_refill = now

    def try_acquire(self, tokens: int = 1) -> bool:
        """Try to acquire tokens from the bucket (synchronous check).

        Args:
            tokens: Number of tokens to acquire (default 1)

        Returns:
            True if tokens acquired, False if rate limited
        """
        self._refill_tokens()

        if self.tokens >= tokens:
            self.tokens -= tokens
            return True
        return False

    async def acquire(self, tokens: int = 1) -> float:
        """Wait until tokens are available (async).

        Args:
            tokens: Number of tokens to acquire (default 1)

        Returns:
            Time waited in milliseconds
        """
        async with self._lock:
            start = time.time()
            while not self.try_acquire(tokens):
                wait_time = self.config.retry_after_ms / 1000.0
                await asyncio.sleep(wait_time)
            return (time.time() - start) * 1000

    def get_current_rate(self) -> float:
        """Get current rate percentage (0-100).

        Returns:
            Current token count as percentage of max
        """
        self._refill_tokens()
        return (self.tokens / self.max_tokens) * 100


class CircuitBreaker:
    """Circuit breaker for handling repeated failures."""

    def __init__(self, config: CircuitBreakerConfig):
        """Initialize circuit breaker.

        Args:
            config: CircuitBreakerConfig with circuit breaker settings
        """
        self.config = config
        self.failure_count = 0
        self.success_count = 0
        self.state = "closed"  # closed, open, half-open
        self.last_failure_time = None

    def record_success(self) -> None:
        """Record a successful operation."""
        self.failure_count = 0

        if self.state == "half-open":
            self.success_count += 1
            if self.success_count >= self.config.success_threshold:
                self.state = "closed"
                logger.info("Circuit breaker closed after successful recovery")
                # Emit metric: 0 = CLOSED
                try:
                    binance_circuit_breaker_state.set(0)
                except Exception as e:
                    logger.warning(f"Failed to update circuit breaker metric: {e}")

    def record_failure(self) -> None:
        """Record a failed operation."""
        self.failure_count += 1
        self.last_failure_time = time.time()

        if self.failure_count >= self.config.failure_threshold:
            self.state = "open"
            logger.warning(
                f"Circuit breaker opened after {self.failure_count} failures"
            )
            # Emit metric: 1 = OPEN
            try:
                binance_circuit_breaker_state.set(1)
            except Exception as e:
                logger.warning(f"Failed to update circuit breaker metric: {e}")

    def allow_request(self) -> bool:
        """Check if request should be allowed.

        Returns:
            True if request allowed, False if circuit is open
        """
        if self.state == "closed":
            return True

        if self.state == "open":
            now = time.time()
            if now - self.last_failure_time >= self.config.recovery_timeout_seconds:
                self.state = "half-open"
                self.success_count = 0
                logger.info("Circuit breaker half-open, attempting recovery")
                # Emit metric: 2 = HALF_OPEN
                try:
                    binance_circuit_breaker_state.set(2)
                except Exception as e:
                    logger.warning(f"Failed to update circuit breaker metric: {e}")
                return True
            return False

        if self.state == "half-open":
            return True

        return False


class BinanceFuturesClient:
    """Async Binance Futures API client with rate limiting and error handling.

    Features:
    - Binance Perpetual Futures (USDS-M) integration
    - Weight-based token bucket rate limiting (2400 weight/min for Futures)
      * Each endpoint consumes weight based on its API cost
      * Prevents hitting Binance rate limits by tracking total weight consumed
    - Circuit breaker pattern for resilience
    - Exponential backoff with jitter for retries
    - Comprehensive error handling and logging
    - WebSocket support for real-time price feeds
    - Leverage configuration and position management
    """

    def __init__(
        self,
        api_key: str,
        secret_key: str,
        testnet: bool = False,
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
        base_url = (
            "https://testnet.binancefuture.com"
            if testnet
            else "https://fapi.binance.com"
        )
        binance_config = ConfigurationRestAPI(
            api_key=api_key,
            api_secret=secret_key,
            base_path=base_url,
        )
        self.client = DerivativesTradingUsdsFutures(
            config_rest_api=binance_config,
        )

        # WebSocket state
        self._ws_active = False
        self._event_loop: Optional[asyncio.AbstractEventLoop] = None
        self._ws_connections: Dict[str, Any] = {}  # Track open connections by symbol
        self._ws_lock = asyncio.Lock()

        logger.info(f"BinanceFuturesClient initialized (testnet={testnet})")

    async def _apply_rate_limit(self, weight: int = 1) -> None:
        """Apply rate limiting before making API calls.

        Args:
            weight: API request weight (different endpoints have different weights).
                   Consumes 'weight' tokens from the rate limiter bucket.
        """
        await self.rate_limiter.acquire(tokens=weight)

    async def _make_request_with_retry(
        self, method: str, params: Dict[str, Any], weight: int = 1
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
                futures_method = getattr(self.client.rest_api, method)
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

    async def create_order(
        self,
        symbol: str,
        order_type: str,
        side: str,
        amount: Optional[float] = None,
        quote_amount: Optional[float] = None,
        price: Optional[float] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> APIResponse:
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

        # Futures API uses 'new_order' and expects uppercase for type/side
        request_params = {
            "symbol": symbol,
            "side": side.upper(),
            "type": order_type.upper(),
        }

        if amount is not None:
            request_params["quantity"] = str(
                amount
            )  # Convert to string for binance API

        if quote_amount is not None:
            request_params["quoteOrderQty"] = str(quote_amount)

        if price is not None:
            request_params["price"] = str(price)  # Convert to string for binance API

        # For LIMIT orders, timeInForce is mandatory
        if order_type.upper() == "LIMIT":
            request_params["time_in_force"] = "GTC"  # Good Till Cancel (default)

        if params:
            request_params.update(params)

        # Weight: 1 for order placement (TODO: verify actual weight)
        success, data, error = await self._make_request_with_retry(
            "new_order", request_params, weight=1
        )

        latency_ms = (time.time() - start_time) * 1000

        logger.info(
            f"Futures order created: {symbol} {side} {amount} {order_type} "
            f"(success={success}, latency={latency_ms:.2f}ms)"
        )

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "ORDER_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def cancel_order(self, symbol: str, order_id: str) -> APIResponse:
        """Cancel an existing futures order.

        Args:
            symbol: Futures pair symbol
            order_id: Order ID to cancel

        Returns:
            APIResponse with cancellation result or error details
        """
        start_time = time.time()

        # Weight: 1 for order cancellation (TODO: verify actual weight)
        success, data, error = await self._make_request_with_retry(
            "cancel_order", {"symbol": symbol, "order_id": int(order_id)}, weight=1
        )

        latency_ms = (time.time() - start_time) * 1000

        logger.info(f"Futures order cancelled: {symbol} {order_id} (success={success})")

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "CANCEL_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def fetch_order(self, symbol: str, order_id: str) -> APIResponse:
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

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "FETCH_ORDER_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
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

    async def get_exchange_info(self, symbol: Optional[str] = None) -> APIResponse:
        """Fetch futures exchange trading rules and symbol information.

        Args:
            symbol: Optional symbol to get info for (e.g., 'BTCUSDT').
                   If None, returns info for all symbols.

        Returns:
            APIResponse with exchange info including:
                - symbols: List of symbol info with filters (LOT_SIZE, PRICE_FILTER, etc.)
                - For each symbol:
                  - filters: Trading rules (stepSize for quantity precision)
                  - quantityPrecision: Precision for quantity
                  - pricePrecision: Precision for price
        """
        start_time = time.time()

        params = {}
        # Weight: 1 for single symbol, 40 for all symbols (TODO: verify actual weight)
        weight = 1 if symbol else 40
        success, data, error = await self._make_request_with_retry(
            "exchange_information", params, weight=weight
        )

        data = (
            next((s for s in data["symbols"] if s["symbol"] == symbol), data)
            if symbol and success
            else data
        )

        latency_ms = (time.time() - start_time) * 1000

        logger.debug(
            f"Fetched futures exchange info for {symbol or 'all symbols'} (success={success})"
        )

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "EXCHANGE_INFO_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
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
        self, symbol: str, callback: Optional[Callable] = None
    ) -> None:
        """Watch ticker updates for a futures symbol via native WebSocket.

        Uses the futures WebSocket API with proper connection lifecycle.
        Tracks the connection in _ws_connections for cleanup.

        Args:
            symbol: Futures pair symbol (e.g., 'BTCUSDT')
            callback: Optional async callback function to receive ticker updates
                     Signature: async def callback(symbol: str, ticker: Dict)
        """
        # Store event loop for callback scheduling
        self._event_loop = asyncio.get_event_loop()

        # Create a fresh WebSocket connection for this symbol
        connection = None
        try:
            # Create a new connection
            connection = await self.client.websocket_streams.create_connection()
            logger.debug(f"Created WebSocket connection for {symbol}")

            # Track the connection
            async with self._ws_lock:
                self._ws_connections[symbol] = connection

            # Get the ticker stream for this symbol
            stream = await connection.individual_symbol_book_ticker_streams(
                symbol=symbol.lower()
            )
            logger.debug(f"Created ticker stream for {symbol}")

            # Define message handler
            def message_handler(data):
                """Handle incoming ticker message.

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

                        # Extract symbol from data
                        msg_symbol = data_dict.get("s", symbol).upper()
                        logger.debug(f"Received ticker message for {msg_symbol}")
                        asyncio.run_coroutine_threadsafe(
                            callback(msg_symbol, data_dict), self._event_loop
                        )
                except Exception as e:
                    logger.error(
                        f"Error in WebSocket handler for {symbol}: {e}", exc_info=True
                    )

            # Register message handler
            if callback:
                stream.on("message", message_handler)
                logger.info(f"Registered message handler for {symbol}")

            logger.info(f"Subscribed to WebSocket ticker for {symbol}")

            # Keep connection alive while watching
            try:
                while True:
                    await asyncio.sleep(1)
            except asyncio.CancelledError:
                logger.debug(f"WebSocket watch_ticker cancelled for {symbol}")
                raise

        except Exception as e:
            logger.error(f"Error in watch_ticker for {symbol}: {e}", exc_info=True)
            raise
        finally:
            # Clean up connection
            if connection:
                try:
                    await connection.close_connection(close_session=True)
                    logger.debug(f"Closed WebSocket connection for {symbol}")
                except Exception as e:
                    logger.warning(f"Error closing WebSocket for {symbol}: {e}")

            # Remove from tracking
            async with self._ws_lock:
                self._ws_connections.pop(symbol, None)

    async def subscribe_ticker_updates(
        self, symbols: List[str], callback: Optional[Callable] = None
    ) -> None:
        """Subscribe to ticker updates for multiple futures symbols via native WebSocket.

        Creates a single WebSocket connection for all symbols.
        Tracks the connection for cleanup.

        Args:
            symbols: List of symbols to subscribe to
            callback: Optional async callback function to receive ticker updates
        """
        self._ws_active = True
        self._event_loop = asyncio.get_event_loop()
        connection = None
        connection_id = "_multi_symbol_" + "_".join(sorted(symbols))

        try:
            # Create a new WebSocket connection
            connection = await self.client.websocket_streams.create_connection()
            logger.debug("Created WebSocket connection for multi-symbol subscription")

            # Track the connection
            async with self._ws_lock:
                self._ws_connections[connection_id] = connection

            # Subscribe to ticker streams for all symbols
            streams = []
            for symbol in symbols:
                stream = await connection.individual_symbol_book_ticker_streams(
                    symbol=symbol.lower()
                )
                streams.append(stream)
                logger.debug(f"Created ticker stream for {symbol}")

            # Define message handler
            def message_handler(data):
                """Handle incoming ticker message.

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
                            asyncio.run_coroutine_threadsafe(
                                callback(msg_symbol, data_dict), self._event_loop
                            )
                except Exception as e:
                    logger.error(f"Error in WebSocket handler: {e}", exc_info=True)

            # Register message handler on all streams
            if callback:
                for stream in streams:
                    stream.on("message", message_handler)
                logger.info(f"Registered handlers for {len(symbols)} symbols")

            logger.info(f"Subscribed to WebSocket tickers for symbols: {symbols}")

            # Keep connection alive while active
            while self._ws_active:
                await asyncio.sleep(1)

        except asyncio.CancelledError:
            logger.debug("WebSocket subscription cancelled")
            raise
        except Exception as e:
            logger.error(f"Error in subscribe_ticker_updates: {str(e)}", exc_info=True)
            raise
        finally:
            self._ws_active = False
            if connection:
                try:
                    await connection.close_connection(close_session=True)
                    logger.debug("Closed WebSocket connection")
                except Exception as e:
                    logger.warning(f"Error closing WebSocket: {e}")

            # Remove from tracking
            async with self._ws_lock:
                self._ws_connections.pop(connection_id, None)

            logger.info("Unsubscribed from ticker updates")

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
