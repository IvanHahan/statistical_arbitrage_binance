"""Binance API client with async support, rate limiting, and error handling.

Provides a wrapper around binance-connector for Binance interactions including:
- REST API calls for market data and order management
- Native WebSocket connections for real-time price feeds
- Rate limiting (1200 req/min per Binance limits)
- Circuit breaker pattern for API resilience
- Error handling and retry logic with exponential backoff
- Prometheus metrics for monitoring API health and performance
"""

import asyncio
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from binance_common.configuration import (
    ConfigurationRestAPI,
    ConfigurationWebSocketStreams,
)
from binance_sdk_spot.spot import Spot
from binance_sdk_spot.websocket_streams import SpotWebSocketStreams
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
        default=1200, description="API rate limit per minute (Binance default)"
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


class BinanceClient:
    """Async Binance API client with rate limiting and error handling.

    Features:
    - CCXT-based Binance exchange integration
    - Token bucket rate limiting (1200 req/min)
    - Circuit breaker pattern for resilience
    - Exponential backoff with jitter for retries
    - Comprehensive error handling and logging
    - WebSocket support for real-time price feeds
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
        """Initialize Binance client.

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

        # Initialize binance-connector Spot client for REST API
        # Configure base URL for testnet or mainnet
        base_url = (
            "https://testnet.binance.vision" if testnet else "https://api.binance.com"
        )
        binance_config = ConfigurationRestAPI(
            api_key=api_key,
            api_secret=secret_key,
            base_path=base_url,
        )
        self.spot_client = Spot(
            config_rest_api=binance_config,
        )

        # WebSocket state
        self._ws_client: Optional[SpotWebSocketStreams] = None
        self._ws_active = False
        self._reconnect_attempts = 0
        self._ws_callbacks: Dict[str, List[Callable]] = {}  # symbol -> callbacks
        self._ws_lock = threading.Lock()
        self._ws_thread: Optional[threading.Thread] = None
        self._event_loop: Optional[asyncio.AbstractEventLoop] = None

        logger.info(f"BinanceClient initialized (testnet={testnet})")

    async def _apply_rate_limit(self) -> None:
        """Apply rate limiting before making API calls."""
        await self.rate_limiter.acquire(tokens=1)

    async def _make_request_with_retry(
        self, method: str, params: Dict[str, Any]
    ) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """Make API request with retry logic.

        Args:
            method: Spot client method name (e.g., 'ticker', 'new_order')
            params: Method parameters

        Returns:
            Tuple of (success, data, error_message)
        """
        if not self.circuit_breaker.allow_request():
            error_msg = "Circuit breaker is open, rejecting request"
            logger.error(error_msg)
            return False, {}, error_msg

        for attempt in range(self.retry_config.max_retries):
            try:
                await self._apply_rate_limit()

                start_time = time.time()
                # Get the method from spot_client.rest_api and execute in thread pool
                spot_method = getattr(self.spot_client.rest_api, method)
                # Run synchronous binance-connector method in thread pool
                api_response = await asyncio.to_thread(spot_method, **params)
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
        """Test connection to Binance API.

        This is useful for verifying that API credentials are valid and the
        connection to Binance is working correctly.

        Returns:
            bool: True if connection is successful, False otherwise
        """
        try:
            response = await self.fetch_balance()
            if response.success:
                logger.info("Successfully connected to Binance API")
                return True
            else:
                logger.error(f"Connection test failed: {response.error}")
                return False
        except Exception as e:
            logger.error(f"Connection test error: {e}")
            return False

    async def fetch_ticker(self, symbol: str) -> APIResponse:
        """Fetch ticker information for a symbol.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')

        Returns:
            APIResponse with ticker data or error information
        """
        start_time = time.time()

        # binance-connector uses 'ticker24hr' for 24hr ticker price
        success, data, error = await self._make_request_with_retry(
            "ticker24hr", {"symbol": symbol}
        )

        latency_ms = (time.time() - start_time) * 1000

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "API_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def fetch_order_book(self, symbol: str, limit: int = 20) -> APIResponse:
        """Fetch order book for a symbol.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')
            limit: Number of orders to return (default 20)

        Returns:
            APIResponse with order book data or error information
        """
        start_time = time.time()

        # binance-connector uses 'depth' for order book
        success, data, error = await self._make_request_with_retry(
            "depth", {"symbol": symbol, "limit": limit}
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
        """Fetch OHLCV (candlestick) data for a symbol.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')
            timeframe: Timeframe (default '1m')
            limit: Number of candles to return (default 100)

        Returns:
            APIResponse with OHLCV data or error information
        """
        start_time = time.time()

        # binance-connector uses 'klines' for OHLCV data
        success, data, error = await self._make_request_with_retry(
            "klines", {"symbol": symbol, "interval": timeframe, "limit": limit}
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
        amount: float,
        price: Optional[float] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> APIResponse:
        """Create a new order.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')
            order_type: Order type ('LIMIT', 'MARKET', etc.) - uppercase for binance-connector
            side: Order side ('BUY' or 'SELL') - uppercase for binance-connector
            amount: Order amount (quantity)
            price: Order price (required for limit orders)
            params: Additional parameters

        Returns:
            APIResponse with order information or error details
        """
        start_time = time.time()

        # binance-connector uses 'new_order' and expects uppercase for type/side
        request_params = {
            "symbol": symbol,
            "side": side.upper(),
            "type": order_type.upper(),
            "quantity": str(amount),  # Convert to string for binance API
        }
        if price is not None:
            request_params["price"] = str(price)  # Convert to string for binance API
        if params:
            request_params.update(params)

        success, data, error = await self._make_request_with_retry(
            "new_order", request_params
        )

        latency_ms = (time.time() - start_time) * 1000

        logger.info(
            f"Order created: {symbol} {side} {amount} {order_type} "
            f"(success={success}, latency={latency_ms:.2f}ms)"
        )

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "ORDER_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def cancel_order(self, symbol: str, order_id: str) -> APIResponse:
        """Cancel an existing order.

        Args:
            symbol: Trading pair symbol
            order_id: Order ID to cancel

        Returns:
            APIResponse with cancellation result or error details
        """
        start_time = time.time()

        success, data, error = await self._make_request_with_retry(
            "delete_order", {"symbol": symbol, "orderId": order_id}
        )

        latency_ms = (time.time() - start_time) * 1000

        logger.info(f"Order cancelled: {symbol} {order_id} (success={success})")

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "CANCEL_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def fetch_balance(self) -> APIResponse:
        """Fetch account balance.

        Returns:
            APIResponse with account balance or error details
        """
        start_time = time.time()

        # binance-connector uses 'get_account' to get balance info
        success, data, error = await self._make_request_with_retry("get_account", {})

        latency_ms = (time.time() - start_time) * 1000

        return APIResponse(
            success=success,
            data=data if success else None,
            error={"code": "BALANCE_ERROR", "message": error} if error else None,
            latency_ms=latency_ms,
        )

    async def close(self) -> None:
        """Close the exchange connection and WebSocket."""
        self._ws_active = False
        if self._ws_client:
            try:
                await self._ws_client.close_connection()
            except Exception as e:
                logger.warning(f"Error stopping WebSocket client: {e}")
            self._ws_client = None
        logger.info("BinanceClient closed")

    def _create_ws_message_handler(
        self, symbol: str, callback: Optional[Callable]
    ) -> Callable:
        """Create a message handler for WebSocket ticker updates.

        Args:
            symbol: Trading pair symbol
            callback: Async callback to invoke with ticker data

        Returns:
            Synchronous handler function for WebSocket messages
        """

        def handler(message):
            """Handle incoming WebSocket message."""
            try:
                # binance-connector sends dict messages
                if isinstance(message, dict):
                    # Convert binance-connector ticker format to our expected format
                    if callback and self._event_loop:
                        # Schedule the async callback in the event loop
                        asyncio.run_coroutine_threadsafe(
                            callback(symbol, message), self._event_loop
                        )
            except Exception as e:
                logger.error(
                    f"Error in WS message handler for {symbol}: {e}", exc_info=True
                )

        return handler

    async def watch_ticker(
        self, symbol: str, callback: Optional[Callable] = None
    ) -> None:
        """Watch ticker updates for a symbol via native WebSocket.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')
            callback: Optional async callback function to receive ticker updates
                     Signature: async def callback(symbol: str, ticker: Dict)
        """
        # Store event loop for callback scheduling
        self._event_loop = asyncio.get_event_loop()

        # Initialize WebSocket client if not already done
        if not self._ws_client:
            # Create WebSocket streams client
            ws_config = ConfigurationWebSocketStreams()
            self._ws_client = SpotWebSocketStreams(configuration=ws_config)

            # Connect to WebSocket (must be awaited - it's async)
            base_url = (
                "wss://testnet.binance.vision/ws"
                if self.testnet
                else "wss://stream.binance.com:9443/ws"
            )
            await self._ws_client.connect(url=base_url, configuration=ws_config)

        # Register callback for message events (only "message" is supported)
        if callback:

            def sync_handler(data):
                """Synchronous handler that schedules async callback."""
                try:
                    if isinstance(data, dict) and self._event_loop:
                        # Extract symbol from message if present, otherwise use provided symbol
                        msg_symbol = data.get("s", symbol).upper()
                        asyncio.run_coroutine_threadsafe(
                            callback(msg_symbol, data), self._event_loop
                        )
                except Exception as e:
                    logger.error(f"Error in WebSocket handler: {e}", exc_info=True)

            # Use "message" event (only supported event type in binance-sdk-spot)
            self._ws_client.on("message", sync_handler, symbol.lower())

        # Subscribe to ticker stream (ticker is async and must be awaited)
        await self._ws_client.ticker(symbol=symbol.lower())
        logger.info(f"Subscribed to WebSocket ticker for {symbol}")

        # Keep connection alive
        try:
            while (
                self._ws_active or not self._ws_active
            ):  # Run while connection is active
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            logger.debug(f"WebSocket watch_ticker cancelled for {symbol}")
            raise

    async def subscribe_ticker_updates(
        self, symbols: List[str], callback: Optional[Callable] = None
    ) -> None:
        """Subscribe to ticker updates for multiple symbols via native WebSocket.

        Creates a single WebSocket connection for all symbols.

        Args:
            symbols: List of symbols to subscribe to
            callback: Optional async callback function to receive ticker updates
        """
        self._ws_active = True
        self._event_loop = asyncio.get_event_loop()

        try:
            # Create WebSocket streams client if not already created
            if not self._ws_client:
                ws_config = ConfigurationWebSocketStreams()
                self._ws_client = SpotWebSocketStreams(configuration=ws_config)

                # Connect to WebSocket (must be awaited - it's async)
                base_url = (
                    "wss://testnet.binance.vision/ws"
                    if self.testnet
                    else "wss://stream.binance.com:9443/ws"
                )
                await self._ws_client.connect(url=base_url, configuration=ws_config)

            # Register callback for message events (only "message" is supported)
            if callback:

                def sync_handler(data):
                    """Handle incoming WebSocket messages for any symbol."""
                    try:
                        if isinstance(data, dict):
                            # Extract symbol from message
                            msg_symbol = data.get("s", "").upper()
                            if self._event_loop and msg_symbol:
                                asyncio.run_coroutine_threadsafe(
                                    callback(msg_symbol, data), self._event_loop
                                )
                    except Exception as e:
                        logger.error(
                            f"Error in combined WS handler: {e}", exc_info=True
                        )

                # Register handler for each symbol using "message" event
                for symbol in symbols:
                    self._ws_client.on("message", sync_handler, symbol.lower())

            # Subscribe to all symbols
            for symbol in symbols:
                await self._ws_client.ticker(symbol=symbol.lower())
                logger.info(f"Subscribed to WebSocket ticker for {symbol}")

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
            if self._ws_client:
                try:
                    await self._ws_client.close_connection()
                except Exception as e:
                    logger.warning(f"Error stopping WebSocket: {e}")
                self._ws_client = None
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
    "BinanceClient",
    "RateLimitConfig",
    "RetryConfig",
    "CircuitBreakerConfig",
    "APIRequest",
    "APIResponse",
    "RateLimiter",
    "CircuitBreaker",
]


if __name__ == "__main__":
    import os

    async def main():
        # Example usage
        api_key = os.environ.get("BINANCE_API_KEY")
        api_secret = os.environ.get("BINANCE_SECRET_KEY")

        if not api_key or not api_secret:
            print(
                "ERROR: BINANCE_API_KEY and BINANCE_SECRET_KEY environment variables must be set"
            )
            return

        binance_client = BinanceClient(
            api_key,
            api_secret,
            testnet=True,
        )

        # Test connection first
        print("Testing connection...")
        connected = await binance_client.test_connection()
        if connected:
            print("✓ Connection successful!")
            account_info = await binance_client.fetch_balance()
            print("\nAccount Info:")
            print(account_info)
        else:
            print("✗ Connection failed - check your API credentials and system time")
            print("  - Ensure BINANCE_API_KEY and BINANCE_SECRET_KEY are set correctly")
            print("  - Verify your system clock is synchronized")
            print("  - Check that your API key has the required permissions")

    asyncio.run(main())
