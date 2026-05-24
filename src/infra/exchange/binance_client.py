"""Binance Futures API client with async support, rate limiting, and error handling.

Uses python-binance AsyncClient for native async, plain dict responses.
- No thread pool overhead (native async)
- No pydantic model unwrapping (raw dicts)
- No fragile string-to-method mapping (direct method calls)

Keeps:
- Custom weight-based RateLimiter
- CircuitBreaker for resilience
- Retry logic with exponential backoff
- Prometheus metrics
"""

import asyncio
import re
import time
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Tuple

from binance import AsyncClient
from binance.exceptions import BinanceAPIException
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
from src.monitoring.metrics import (
    binance_api_errors_total,
    binance_api_request_latency_seconds,
    binance_api_requests_total,
)
from src.utils.logging import logger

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


def _to_snake_case(name: str) -> str:
    """Convert camelCase to snake_case."""
    s1 = re.sub("(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub("([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def _normalize_keys(data: Any) -> Any:
    """Recursively convert all dict keys from camelCase to snake_case."""
    if isinstance(data, dict):
        return {_to_snake_case(k): _normalize_keys(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_normalize_keys(i) for i in data]
    return data


def _precision_from_step(step: str) -> int:
    """Count decimal places in a step size string (e.g. '0.001' -> 3)."""
    d = Decimal(str(step))
    return abs(d.as_tuple().exponent)


class BinanceClient:
    """Async Binance Futures client using python-binance."""

    def __init__(self, config: BinanceRestClientConfig):
        self.config = config
        if not config.api_key or not config.api_secret:
            raise ValueError("API key and secret key are required")
        self.rate_limiter = RateLimiter(config.rate_limit_config)
        self.circuit_breaker = CircuitBreaker(config.circuit_breaker_config)
        self.__client: Optional[AsyncClient] = None

        logger.info(f"BinanceClient initialized (testnet={config.testnet})")

    def _get_client(self) -> AsyncClient:
        if self.__client is None:
            self.__client = AsyncClient(
                api_key=self.config.api_key,
                api_secret=self.config.api_secret,
                testnet=self.config.testnet,
            )
        return self.__client

    async def close(self) -> None:
        """Close the underlying HTTP session."""
        if self.__client is not None:
            await self.__client.close_connection()
            self.__client = None

    async def _request(
        self,
        endpoint_name: str,
        call: Callable[[], Any],
        weight: int = 1,
    ) -> Tuple[bool, Any, Optional[str]]:
        """Execute an API call with rate limiting, circuit breaker, and retry.

        Args:
            endpoint_name: Metric label for the endpoint.
            call: Callable that returns an awaitable (coroutine factory).
            weight: API weight for rate limiting.

        Returns:
            Tuple of (success, normalized_data, error_message).
        """
        if not self.circuit_breaker.allow_request():
            error_msg = "Circuit breaker is open, rejecting request"
            logger.error(error_msg)
            return False, None, error_msg

        for attempt in range(self.config.retry_config.max_retries):
            try:
                await self.rate_limiter.acquire(tokens=weight)

                start_time = time.time()
                result = await call()
                latency_ms = (time.time() - start_time) * 1000

                # Normalize Binance camelCase responses to snake_case
                data = _normalize_keys(result)

                self.circuit_breaker.record_success()

                try:
                    binance_api_requests_total.labels(
                        endpoint=endpoint_name, method="GET"
                    ).inc()
                    binance_api_request_latency_seconds.labels(
                        endpoint=endpoint_name
                    ).observe(latency_ms / 1000.0)
                except Exception as e:
                    logger.warning(f"Failed to record API metrics: {e}")

                logger.debug(
                    f"{endpoint_name} succeeded (latency: {latency_ms:.2f}ms, attempt {attempt + 1})"
                )
                return True, data, None

            except BinanceAPIException as e:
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

                self.circuit_breaker.record_failure()
                try:
                    binance_api_errors_total.labels(
                        endpoint=endpoint_name,
                        error_code=str(e.code) if hasattr(e, "code") else "unknown",
                    ).inc()
                except Exception:
                    pass

                if attempt < self.config.retry_config.max_retries - 1:
                    backoff_ms = self.config.retry_config.get_backoff_ms(attempt)
                    wait_time = backoff_ms / 1000.0
                    logger.warning(
                        f"{endpoint_name} failed (attempt {attempt + 1}): {e}, "
                        f"retrying in {wait_time:.2f}s"
                    )
                    await asyncio.sleep(wait_time)
                else:
                    return (
                        False,
                        None,
                        f"{endpoint_name} failed after {self.config.retry_config.max_retries} attempts: {e}",
                    )

            except Exception as e:
                self.circuit_breaker.record_failure()
                if attempt < self.config.retry_config.max_retries - 1:
                    backoff_ms = self.config.retry_config.get_backoff_ms(attempt)
                    wait_time = backoff_ms / 1000.0
                    logger.warning(
                        f"{endpoint_name} failed (attempt {attempt + 1}): {e}, "
                        f"retrying in {wait_time:.2f}s"
                    )
                    await asyncio.sleep(wait_time)
                else:
                    return (
                        False,
                        None,
                        f"{endpoint_name} failed after {self.config.retry_config.max_retries} attempts: {e}",
                    )

        return (
            False,
            None,
            f"{endpoint_name} failed after {self.config.retry_config.max_retries} attempts",
        )

    async def test_connection(self) -> bool:
        """Test connection to Binance Futures API."""
        try:
            response = await self.fetch_balance()
            if response.success:
                logger.info("Successfully connected to Binance Futures API")
                return True
            logger.error(f"Connection test failed: {response.error}")
            return False
        except Exception as e:
            logger.error(f"Connection test error: {e}")
            return False

    def get_rate_limit_status(self) -> Dict[str, Any]:
        """Get current rate limiter status."""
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
        """Fetch futures account balance (returns list of asset balances)."""
        success, data, error = await self._request(
            "futures_account_balance",
            lambda: self._get_client().futures_account_balance(),
            weight=5,
        )
        return APIResponse(
            success=success,
            data=data,
            error={"code": "BALANCE_ERROR", "message": error} if error else None,
        )

    async def account_info(self) -> AccountInfo:
        """Fetch futures account information."""
        success, data, error = await self._request(
            "futures_account",
            lambda: self._get_client().futures_account(),
            weight=5,
        )
        if success and data:
            return AccountInfo(**data)
        raise BinanceClientError(f"Failed to fetch account info: {error}")

    async def fetch_ticker(self, symbol: str) -> APIResponse:
        """Fetch 24hr ticker for a futures symbol."""
        success, data, error = await self._request(
            "futures_ticker",
            lambda: self._get_client().futures_ticker(symbol=symbol),
            weight=1,
        )
        return APIResponse(
            success=success,
            data=data,
            error={"code": "API_ERROR", "message": error} if error else None,
        )

    async def fetch_order_book(self, symbol: str, limit: int = 20) -> APIResponse:
        """Fetch order book for a futures symbol."""
        weight = 5 if limit <= 100 else 10
        success, data, error = await self._request(
            "futures_order_book",
            lambda: self._get_client().futures_order_book(symbol=symbol, limit=limit),
            weight=weight,
        )
        return APIResponse(
            success=success,
            data=data,
            error={"code": "API_ERROR", "message": error} if error else None,
        )

    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str = "1m",
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
        limit: int = 100,
        timeout: float = 5,
        max_retries: int = 5,
    ) -> List[Candlestick]:
        """Fetch OHLCV candlestick data for a futures symbol."""
        weight = max(1, limit // 100)
        last_error = None

        params: Dict[str, Any] = {
            "symbol": symbol,
            "interval": timeframe,
            "limit": limit,
        }
        if start_time is not None:
            params["startTime"] = start_time
        if end_time is not None:
            params["endTime"] = end_time

        for attempt in range(1, max_retries + 1):
            try:
                coro = self._request(
                    "futures_klines",
                    lambda: self._get_client().futures_klines(**params),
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

                candlesticks = []
                for row in data:
                    try:
                        candlesticks.append(
                            Candlestick(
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
                        )
                    except (ValueError, IndexError, TypeError) as e:
                        logger.warning(f"Failed to parse candlestick data: {e}, row: {row}")
                        continue
                logger.debug(f"Fetched {len(candlesticks)} candlesticks for {symbol}")
                return candlesticks
            except asyncio.TimeoutError:
                last_error = f"Timeout after {timeout}s"
                logger.warning(f"fetch_ohlcv attempt {attempt} timed out after {timeout}s")
                await asyncio.sleep(1.5 * attempt)
            except Exception as e:
                last_error = str(e)
                logger.warning(f"fetch_ohlcv attempt {attempt} exception: {e}")
                await asyncio.sleep(1.5 * attempt)

        raise BinanceClientError(
            f"Failed to fetch OHLCV data after {max_retries} attempts: {last_error}"
        )

    async def fetch_pos_info(self, symbol: str) -> APIResponse:
        """Fetch position information for a symbol."""
        success, data, error = await self._request(
            "futures_position_information",
            lambda: self._get_client().futures_position_information(symbol=symbol),
            weight=5,
        )
        return APIResponse(
            success=success,
            data=data,
            error={"code": "API_ERROR", "message": error} if error else None,
        )

    async def place_order(self, order: Order) -> Order:
        """Place a futures order."""
        params: Dict[str, Any] = {
            "symbol": order.symbol,
            "side": order.side.upper(),
            "type": order.order_type.upper(),
            "quantity": order.qty,
            "newClientOrderId": order.client_order_id,
        }
        if order.price is not None:
            params["price"] = order.price
        if order.order_type == "limit":
            params["timeInForce"] = "GTC"

        success, data, error = await self._request(
            "futures_create_order",
            lambda: self._get_client().futures_create_order(**params),
            weight=1,
        )
        if not success or not data:
            raise BinanceClientError(f"Failed to place order: {error}")

        order.order_id = str(data["order_id"])
        order.filled_qty = float(data.get("executed_qty", 0))
        order.avg_price = float(data.get("avg_price", 0))
        order.status = data["status"]

        logger.info(
            f"Futures order placed: {order.symbol} {order.side} {order.qty} "
            f"(avg_price={order.avg_price}, filled={order.filled_qty})"
        )
        return order

    async def cancel_order(self, symbol: str, order_id: str) -> bool:
        """Cancel a futures order."""
        success, data, error = await self._request(
            "futures_cancel_order",
            lambda: self._get_client().futures_cancel_order(
                symbol=symbol, orderId=int(order_id)
            ),
            weight=1,
        )
        logger.info(
            f"Futures order cancelled: {symbol} {order_id} (success={success})"
        )
        return success

    async def fetch_order(self, symbol: str, order_id: str) -> Order:
        """Fetch futures order status."""
        success, data, error = await self._request(
            "futures_get_order",
            lambda: self._get_client().futures_get_order(
                symbol=symbol, orderId=int(order_id)
            ),
            weight=1,
        )
        if not success or not data:
            raise BinanceClientError(f"Failed to fetch order: {error}")

        return Order(
            symbol=symbol,
            order_id=str(data["order_id"]),
            status=data["status"],
            filled_qty=float(data.get("executed_qty", 0)),
            avg_price=float(data.get("avg_price", 0)),
            side=data["side"],
            order_type=data["type"].lower(),
            client_order_id=data.get("client_order_id", ""),
        )

    async def fetch_balance(self) -> APIResponse:
        """Fetch futures account info (single dict with balances)."""
        success, data, error = await self._request(
            "futures_account",
            lambda: self._get_client().futures_account(),
            weight=5,
        )
        return APIResponse(
            success=success,
            data=data,
            error={"code": "BALANCE_ERROR", "message": error} if error else None,
        )

    async def get_symbol_info(self, symbol: str) -> SymbolInfo:
        """Get trading rules and metadata for a symbol."""
        success, data, error = await self._request(
            "futures_exchange_info",
            lambda: self._get_client().futures_exchange_info(),
            weight=1,
        )
        if not success or not data:
            raise BinanceClientError(f"Failed to get symbol info: {error}")

        symbols = data.get("symbols", [])
        symbol_info = next((s for s in symbols if s.get("symbol") == symbol), None)
        if not symbol_info:
            raise BinanceClientError(f"Symbol {symbol} not found")

        filters = symbol_info.get("filters", [])
        lot_size = next((f for f in filters if f.get("filter_type") == "LOT_SIZE"), None)
        price_filter = next(
            (f for f in filters if f.get("filter_type") == "PRICE_FILTER"), None
        )

        if not lot_size or not price_filter:
            raise BinanceClientError(
                f"Missing required filters for {symbol}"
            )

        # Derive precision from step/tick sizes
        qty_precision = _precision_from_step(lot_size["step_size"])
        price_precision = _precision_from_step(price_filter["tick_size"])

        return SymbolInfo(
            symbol=symbol_info["symbol"],
            base_asset_precision=symbol_info.get("base_asset_precision", 0),
            quantity_precision=qty_precision,
            quote_precision=symbol_info.get("quote_precision", 0),
            price_precision=price_precision,
            lot_size_filter=LotSizeFilter(
                min_qty=float(lot_size["min_qty"]),
                max_qty=float(lot_size["max_qty"]),
                step_size=float(lot_size["step_size"]),
            ),
            price_filter=PriceFilter(
                min_price=float(price_filter["min_price"]),
                max_price=float(price_filter["max_price"]),
                tick_size=float(price_filter["tick_size"]),
            ),
        )

    async def set_leverage(self, symbol: str, leverage: int) -> APIResponse:
        """Set leverage for a futures symbol."""
        success, data, error = await self._request(
            "futures_change_leverage",
            lambda: self._get_client().futures_change_leverage(
                symbol=symbol, leverage=leverage
            ),
            weight=1,
        )
        logger.info(f"Set leverage for {symbol} to {leverage}x (success={success})")
        return APIResponse(
            success=success,
            data=data,
            error={"code": "LEVERAGE_ERROR", "message": error} if error else None,
        )

    async def set_margin_type(self, symbol: str, margin_type: str) -> APIResponse:
        """Set margin type (ISOLATED or CROSSED) for a futures symbol."""
        if margin_type not in ("ISOLATED", "CROSSED"):
            return APIResponse(
                success=False,
                data=None,
                error={
                    "code": "INVALID_MARGIN_TYPE",
                    "message": f"Invalid margin type: {margin_type}. Must be 'ISOLATED' or 'CROSSED'",
                },
            )

        success, data, error = await self._request(
            "futures_change_margin_type",
            lambda: self._get_client().futures_change_margin_type(
                symbol=symbol, marginType=margin_type
            ),
            weight=1,
        )
        logger.info(
            f"Set margin type for {symbol} to {margin_type} (success={success})"
        )
        return APIResponse(
            success=success,
            data=data,
            error={"code": "MARGIN_TYPE_ERROR", "message": error} if error else None,
        )

    async def get_position_info(self, symbol: Optional[str] = None) -> Optional[PositionInfo]:
        """Get current futures position information.

        Returns:
            PositionInfo for the symbol, or None if no position/open orders exist.
        """
        params = {"symbol": symbol} if symbol else {}
        success, data, error = await self._request(
            "futures_position_information",
            lambda: self._get_client().futures_position_information(**params),
            weight=5,
        )
        if not success or not data:
            return None

        positions = data if isinstance(data, list) else [data]
        if not positions:
            return None

        # Filter to the requested symbol, or return first if no symbol filter
        pos = positions[0]
        if symbol:
            for p in positions:
                if p.get("symbol") == symbol:
                    pos = p
                    break

        # Skip zero-position entries
        if float(pos.get("position_amt", 0)) == 0:
            # Still return the entry so caller can read leverage/margin_type
            pass

        return PositionInfo(
            symbol=pos["symbol"],
            break_even_price=float(pos.get("break_even_price", 0)),
            entry_price=float(pos.get("entry_price", 0)),
            is_auto_add_margin=bool(pos.get("is_auto_add_margin", False)),
            isolated_margin=float(pos.get("isolated_margin", 0)),
            isolated_wallet=float(pos.get("isolated_wallet", 0)),
            leverage=int(pos.get("leverage", 1)),
            liquidation_price=float(pos.get("liquidation_price", 0)),
            margin_type=pos.get("margin_type", "ISOLATED").upper(),
            mark_price=float(pos.get("mark_price", 0)),
            position_amt=float(pos.get("position_amt", 0)),
            position_side=pos.get("position_side", "BOTH"),
            un_realized_profit=float(pos.get("un_realized_profit", 0)),
            update_time=int(pos.get("update_time", 0)),
        )

    async def get_funding_rate(self, symbol: str, limit: int = 1) -> APIResponse:
        """Get funding rate history for a futures symbol."""
        success, data, error = await self._request(
            "futures_funding_rate",
            lambda: self._get_client().futures_funding_rate(symbol=symbol, limit=limit),
            weight=1,
        )
        return APIResponse(
            success=success,
            data=data,
            error={"code": "FUNDING_RATE_ERROR", "message": error} if error else None,
        )

    async def get_exchange_info(self) -> Dict[str, Any]:
        """Fetch exchange information including all trading symbols."""
        success, data, error = await self._request(
            "futures_exchange_info",
            lambda: self._get_client().futures_exchange_info(),
            weight=10,
        )
        if not success or not data:
            raise BinanceClientError(f"Failed to get exchange info: {error}")
        return data

    async def get_ticker_24h(self, symbol: str) -> Dict[str, Any]:
        """Fetch 24-hour ticker data for a symbol."""
        success, data, error = await self._request(
            "futures_ticker",
            lambda: self._get_client().futures_ticker(symbol=symbol),
            weight=1,
        )
        if not success or not data:
            raise BinanceClientError(f"Failed to get ticker for {symbol}: {error}")
        return data

    def get_status(self) -> Dict[str, Any]:
        """Get client status information."""
        return {
            "testnet": self.config.testnet,
            "circuit_breaker_state": self.circuit_breaker.state,
            "rate_limit_usage": self.rate_limiter.get_current_rate(),
        }

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()


__all__ = [
    "BinanceClient",
    "BinanceClientConfig",
    "BinanceClientError",
    "BinanceRestClientConfig",
    "RateLimitConfig",
    "RetryConfig",
    "CircuitBreakerConfig",
    "APIResponse",
    "RateLimiter",
    "CircuitBreaker",
]
