"""Binance Futures API client with async support, rate limiting, and error handling.

Uses python-binance AsyncClient for native async, plain dict responses.
- No thread pool overhead (native async)
- No pydantic model unwrapping (raw dicts)
- No fragile string-to-method mapping (direct method calls)
- Returns domain models instead of raw APIResponse payloads

Keeps:
- Custom weight-based RateLimiter
- CircuitBreaker for resilience
- Retry logic with exponential backoff
- Prometheus metrics
"""

import asyncio
import re
import socket
import time
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional

import aiohttp
from binance import AsyncClient
from binance.exceptions import BinanceAPIException
from pydantic_settings import BaseSettings

from src.domain import (
    AccountInfo,
    AssetBalance,
    Candlestick,
    ExchangeInfo,
    FundingRateEntry,
    LeverageResult,
    LotSizeFilter,
    NotionalFilter,
    Order,
    OrderBook,
    PositionInfo,
    PriceFilter,
    SymbolInfo,
    Ticker24h,
)
from src.monitoring.metrics import (
    binance_api_errors_total,
    binance_api_request_latency_seconds,
    binance_api_requests_total,
)
from src.utils.logging import logger

from .utils import (
    CircuitBreaker,
    CircuitBreakerConfig,
    RateLimitConfig,
    RateLimiter,
    RetryConfig,
)


class BinanceClientError(Exception):
    """Base exception for Binance API errors."""

    pass


# Client-side error codes that should not trigger retries or circuit breaker.
# These indicate bad requests (invalid symbol, bad parameters, etc.) where
# retrying is guaranteed to fail and the service itself is healthy.
# NOTE: -2013 (Order does not exist) is intentionally omitted; on
# futures_get_order it can be a transient propagation delay between
# order placement and queryability, so we let the retry loop handle it.
_NON_RETRYABLE_CLIENT_CODES: frozenset[int] = frozenset(
    {
        -1121,  # Invalid symbol
        -1122,  # Invalid symbol status
        -1127,  # Bad interval
        -1128,  # Optional parameters bad
        -1130,  # Bad data
        -2010,  # New order rejected
        -2011,  # Cancel rejected
        -2014,  # API-key format invalid
        -2015,  # Rejected API key
        -4021,  # Invalid depth limit (e.g. limit=1; valid set is
        # {5, 10, 20, 50, 100, 500, 1000}). Retrying never helps;
        # each retry would re-fail and poison the circuit breaker.
        -4028,  # Leverage already set (no need to change)
        -4046,  # Margin type already set (no need to change)
    }
)


class BinanceClientConfig(BaseSettings):
    """Configuration settings for BinanceClient (REST + WebSocket).

    Single source of truth for both the REST client and the WebSocket
    client. Holds credentials, mode flag, SDK selection, and the
    rate-limit / retry / circuit-breaker knobs consumed by the REST
    client. See ADR-005 for the rationale (replaces the prior
    ``BinanceClientConfig`` + ``BinanceRestClientConfig`` split, which
    forced lockstep mutation of two configs on every mode switch).

    T-034b (ADR-011): the per-mode double credential fields are gone.
    Each image carries one credential set bound to ``BINANCE_API_KEY``
    / ``BINANCE_API_SECRET``; the image's mode is selected at
    construction (the runner passes ``mode=Settings.mode``). The
    image's mode is fixed at build time — there is no runtime mode
    flag flip on the config. See ADR-011 § D3.

    T-035: ``mode`` is kept on this config (the binance client
    reads ``self.config.mode`` to select the testnet vs mainnet
    endpoint). The ``Settings`` class (``src/utils/config.py``) has
    a ``_unify_binance_mode`` model validator that overrides
    ``Settings.binance.mode`` to match ``Settings.mode`` (the
    top-level ``MODE`` env var), so a stray ``binance.mode`` field
    in the simulation YAML (or a stray ``BINANCE_MODE`` env var)
    cannot silently override the per-image ``MODE`` env var and
    connect the runner to the wrong exchange. See ADR-012 § D1.

    Environment variables (via ``pydantic-settings``):
        BINANCE_API_KEY: API key (top-level field)
        BINANCE_API_SECRET: API secret (top-level field)
        BINANCE_MODE: testnet / live (default: "testnet"; unified
            with Settings.mode at the Settings level by the
            ``_unify_binance_mode`` model validator)
        BINANCE_SDK: "futures" or "spot" (default: "futures")
        BINANCE_RATE_LIMIT_CONFIG__LIMIT_PER_MINUTE: nested knob example
            (rate_limit_config.limit_per_minute via env_nested_delimiter "__")
    """

    api_key: str = ""
    api_secret: str = ""
    mode: str = "testnet"  # constructor arg; runner passes Settings.mode
    sdk: str = "futures"  # 'futures' or 'spot'
    rate_limit_config: RateLimitConfig = RateLimitConfig()
    retry_config: RetryConfig = RetryConfig()
    circuit_breaker_config: CircuitBreakerConfig = CircuitBreakerConfig()

    class Config:
        env_prefix = "binance_"
        env_nested_delimiter = "__"


class BinanceRestClientConfig(BinanceClientConfig):
    """Backwards-compat alias for the collapsed unified config.

    ADR-005 unifies ``BinanceClientConfig`` (used by the WS client) and
    ``BinanceRestClientConfig`` (used by the REST client) into a single
    config. This alias keeps the old name importable for any
    downstream consumer that still references it.
    """

    pass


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


def _is_placeholder_api_secret(value: str) -> bool:
    """Return True if the supplied credential looks like a template placeholder.

    Placeholders are empty strings or anything starting with ``your_``
    (case-insensitive). Templates such as
    ``BINANCE_API_KEY=your_api_key_here`` are the canonical examples
    — they pass a naive truthiness check but would still be rejected
    by Binance. The guard in :class:`BinanceClient.__init__` funnels
    through here so the rule is one place. See ADR-005 § Decision 2
    and ADR-011.
    """
    if not value:
        return True
    return value.strip().lower().startswith("your_")


def _precision_from_step(step: str) -> int:
    """Count decimal places in a step size string (e.g. '0.001' -> 3)."""
    d = Decimal(str(step))
    exponent = d.as_tuple().exponent
    if isinstance(exponent, int):
        return abs(exponent)
    return 0


def _parse_notional_filter(filters: List[Dict[str, Any]]) -> Optional[NotionalFilter]:
    """Extract the MIN_NOTIONAL / NOTIONAL filter from exchange info.

    Binance returns either the legacy ``MIN_NOTIONAL`` filter (with
    ``minNotional`` / ``applyToMarket`` / ``avgPriceMins``) or the newer
    ``NOTIONAL`` filter (with ``notional``). Returns ``None`` when no
    notional filter is present so calibration can skip the check.
    """
    min_notional_filter = next(
        (f for f in filters if f.get("filter_type") == "MIN_NOTIONAL"), None
    )
    if min_notional_filter is not None:
        try:
            min_notional = float(min_notional_filter.get("min_notional", 0))
        except (TypeError, ValueError):
            min_notional = 0.0
        return NotionalFilter(
            min_notional=min_notional,
            apply_to_market=bool(min_notional_filter.get("apply_to_market", True)),
            avg_price_mins=int(min_notional_filter.get("avg_price_mins", 0) or 0),
        )

    notional_filter = next(
        (f for f in filters if f.get("filter_type") == "NOTIONAL"), None
    )
    if notional_filter is None:
        return None

    raw = notional_filter.get("notional")
    try:
        min_notional = float(raw) if raw is not None else 0.0
    except (TypeError, ValueError):
        min_notional = 0.0
    apply_to_market = bool(
        notional_filter.get("apply_min_to_market", True)
        or notional_filter.get("apply_to_market", True)
    )
    return NotionalFilter(
        min_notional=min_notional,
        apply_to_market=apply_to_market,
        avg_price_mins=int(notional_filter.get("avg_price_mins", 0) or 0),
    )


class BinanceClient:
    """Async Binance Futures client using python-binance. Returns domain models."""

    def __init__(self, config: "BinanceClientConfig | BinanceRestClientConfig"):
        self.config = config
        if _is_placeholder_api_secret(config.api_key) or _is_placeholder_api_secret(
            config.api_secret
        ):
            raise ValueError(
                "Binance API key and secret are required and must not be the "
                "template placeholder ('your_*' or empty). "
                "Set BINANCE_API_KEY and BINANCE_API_SECRET to real values. "
                "See ADR-005 § Decision 2 and ADR-011."
            )
        self.rate_limiter = RateLimiter(config.rate_limit_config)
        self.circuit_breaker = CircuitBreaker(config.circuit_breaker_config)
        self.__client: Optional[AsyncClient] = None

        logger.info(f"BinanceClient initialized (mode={config.mode})")

    def _get_client(self) -> AsyncClient:
        if self.__client is None:
            # Use the threaded resolver with IPv4 only to avoid intermittent
            # aiodns/IPv6 timeouts on some environments (e.g., macOS resolving
            # testnet.binancefuture.com).
            connector = aiohttp.TCPConnector(
                resolver=aiohttp.ThreadedResolver(), family=socket.AF_INET
            )
            self.__client = AsyncClient(
                api_key=self.config.api_key,
                api_secret=self.config.api_secret,
                testnet=self.config.mode == "testnet",
                session_params={"connector": connector},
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
    ) -> Any:
        """Execute an API call with rate limiting, circuit breaker, and retry.

        Args:
            endpoint_name: Metric label for the endpoint.
            call: Callable that returns an awaitable (coroutine factory).
            weight: API weight for rate limiting.

        Returns:
            Normalized response data (dict/list with snake_case keys).

        Raises:
            BinanceClientError: On persistent failure.
        """
        if not self.circuit_breaker.allow_request():
            raise BinanceClientError("Circuit breaker is open, rejecting request")

        for attempt in range(self.config.retry_config.max_retries):
            try:
                await self.rate_limiter.acquire(tokens=weight)

                start_time = time.time()
                result = await call()
                latency_ms = (time.time() - start_time) * 1000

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
                    f"{endpoint_name} succeeded "
                    f"(latency: {latency_ms:.2f}ms, attempt {attempt + 1})"
                )
                return data

            except BinanceAPIException as e:
                error_code = e.code if hasattr(e, "code") else 0
                error_str = str(e).lower()

                # Rate limit: back off and retry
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

                # Client-side errors (bad symbol, bad params, etc.):
                # don't retry, don't trip circuit breaker — raise immediately.
                if error_code in _NON_RETRYABLE_CLIENT_CODES:
                    try:
                        binance_api_errors_total.labels(
                            endpoint=endpoint_name,
                            error_code=str(error_code),
                        ).inc()
                    except Exception:
                        pass
                    raise BinanceClientError(f"{endpoint_name}: {e}")

                self.circuit_breaker.record_failure()
                try:
                    binance_api_errors_total.labels(
                        endpoint=endpoint_name,
                        error_code=str(error_code) if error_code else "unknown",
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
                    raise BinanceClientError(
                        f"{endpoint_name} failed after "
                        f"{self.config.retry_config.max_retries} attempts: {e}"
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
                    raise BinanceClientError(
                        f"{endpoint_name} failed after "
                        f"{self.config.retry_config.max_retries} attempts: {e}"
                    )

        raise BinanceClientError(
            f"{endpoint_name} failed after "
            f"{self.config.retry_config.max_retries} attempts"
        )

    async def test_connection(self) -> bool:
        """Test connection to Binance Futures API."""
        try:
            await self.fetch_balance()
            logger.info("Successfully connected to Binance Futures API")
            return True
        except BinanceClientError as e:
            logger.error(f"Connection test failed: {e}")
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

    async def account_balance(self) -> List[AssetBalance]:
        """Fetch futures account balance (list of asset balances)."""
        data = await self._request(
            "futures_account_balance",
            lambda: self._get_client().futures_account_balance(),
            weight=5,
        )
        balances = data if isinstance(data, list) else []
        return [
            AssetBalance(
                asset=b.get("asset", ""),
                balance=float(b.get("balance", 0)),
                available_balance=float(b.get("available_balance", 0)),
                cross_wallet_balance=float(b.get("cross_wallet_balance", 0)),
                cross_un_pnl=float(b.get("cross_un_pnl", 0)),
                max_withdraw_amount=float(b.get("max_withdraw_amount", 0)),
                margin_available=bool(b.get("margin_available", True)),
                update_time=int(b.get("update_time", 0)),
            )
            for b in balances
        ]

    async def account_info(self) -> AccountInfo:
        """Fetch futures account information including all symbol positions."""
        data = await self._request(
            "futures_account",
            lambda: self._get_client().futures_account(),
            weight=5,
        )
        positions_raw = data.get("positions", []) if isinstance(data, dict) else []
        positions = (
            [_parse_position_info(p) for p in positions_raw] if positions_raw else None
        )
        account_data = {k: v for k, v in data.items() if k != "positions"}
        return AccountInfo(**account_data, positions=positions)

    async def fetch_ticker(self, symbol: str) -> Ticker24h:
        """Fetch 24hr ticker for a futures symbol."""
        data = await self._request(
            "futures_ticker",
            lambda: self._get_client().futures_ticker(symbol=symbol),
            weight=1,
        )
        return Ticker24h(
            symbol=data.get("symbol", symbol),
            open_time=int(data.get("open_time", 0)),
            open_price=float(data.get("open_price", 0)),
            high_price=float(data.get("high_price", 0)),
            low_price=float(data.get("low_price", 0)),
            last_price=float(data.get("last_price", 0)),
            volume=float(data.get("volume", 0)),
            close_time=int(data.get("close_time", 0)),
            quote_volume=float(data.get("quote_volume", 0)),
            count=int(data.get("count", 0)),
            taker_buy_volume=float(data.get("taker_buy_volume", 0)),
            taker_buy_quote_volume=float(data.get("taker_buy_quote_volume", 0)),
            price_change=float(data.get("price_change", 0)),
            price_change_percent=float(data.get("price_change_percent", 0)),
            weighted_avg_price=float(data.get("weighted_avg_price", 0)),
            first_id=int(data.get("first_id", 0)),
            last_id=int(data.get("last_id", 0)),
        )

    async def fetch_order_book(self, symbol: str, limit: int = 20) -> OrderBook:
        """Fetch order book for a futures symbol."""
        weight = 5 if limit <= 100 else 10
        data = await self._request(
            "futures_order_book",
            lambda: self._get_client().futures_order_book(symbol=symbol, limit=limit),
            weight=weight,
        )
        return OrderBook(
            last_update_id=int(data.get("last_update_id", 0)),
            bids=data.get("bids", []),
            asks=data.get("asks", []),
            symbol=data.get("symbol"),
            message_output_time=data.get("message_output_time"),
            transaction_time=data.get("transaction_time"),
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
                data = await asyncio.wait_for(
                    self._request(
                        "futures_klines",
                        lambda: self._get_client().futures_klines(**params),
                        weight=weight,
                    ),
                    timeout=timeout,
                )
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
            except BinanceClientError as e:
                last_error = str(e)
                logger.warning(f"fetch_ohlcv attempt {attempt} failed: {e}")
                await asyncio.sleep(1.5 * attempt)
            except Exception as e:
                last_error = str(e)
                logger.warning(f"fetch_ohlcv attempt {attempt} exception: {e}")
                await asyncio.sleep(1.5 * attempt)

        raise BinanceClientError(
            f"Failed to fetch OHLCV data after {max_retries} attempts: {last_error}"
        )

    async def fetch_pos_info(self, symbol: str) -> List[PositionInfo]:
        """Fetch position information for a symbol."""
        data = await self._request(
            "futures_position_information",
            lambda: self._get_client().futures_position_information(symbol=symbol),
            weight=5,
        )
        positions = data if isinstance(data, list) else []
        return [_parse_position_info(p) for p in positions]

    async def place_order(self, order: Order) -> Order:
        """Place a futures order.

        For a market order the synchronous response usually already contains
        the final ``avg_price`` and ``filled_qty``. Fill-price recovery from
        ``userTrades`` (for the Binance testnet's avgPrice=0 quirk) is
        performed in :meth:`fetch_order`, the natural observation point
        used by the execution engine's poll loop. See T-032.
        """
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

        data = await self._request(
            "futures_create_order",
            lambda: self._get_client().futures_create_order(**params),
            weight=1,
        )

        order.order_id = str(data["order_id"])
        order.filled_qty = float(data.get("executed_qty", 0))
        order.avg_price = float(data.get("avg_price", 0))
        order.status = data["status"]

        logger.info(
            f"Futures order placed: {order.symbol} {order.side} {order.qty} "
            f"(avg_price={order.avg_price}, filled={order.filled_qty})"
        )
        return order

    async def recover_avg_price(
        self,
        symbol: str,
        order_id: str,
        order_time_ms: int,
        max_attempts: int = 3,
        retry_delay_seconds: float = 0.5,
    ) -> Optional[float]:
        """Recover the actual fill price for an order from userTrades.

        Binance Futures testnet (and occasionally mainnet during heavy load)
        returns avgPrice=0 in place_order / fetch_order / allOrders responses
        even when the order has filled (executedQty > 0). The user's trade
        ledger (GET /fapi/v1/userTrades) is the canonical record of the
        actual fill price and is unaffected by this bug. userTrades is
        order-scoped (keyed by the exchange's orderId, not by symbol), so
        it is safe to use when the PairsStrategy has multiple open
        positions on the same symbol.

        Args:
            symbol: Trading symbol (e.g., "ILVUSDT").
            order_id: Exchange-assigned order id (string or int).
            order_time_ms: Order submission time in milliseconds since
                epoch. Used as a startTime filter so we don't scan the
                whole trade history.
            max_attempts: Number of times to retry if userTrades returns
                no matching trade. The matching engine may take a few
                hundred ms to record the trade after place_order returns.
            retry_delay_seconds: Wait between retries.

        Returns:
            The VWAP of all fills for this order, or None if no matching
            trade was found within max_attempts.
        """
        if not order_id:
            return None
        try:
            numeric_order_id = int(order_id)
        except (TypeError, ValueError):
            return None

        for attempt in range(max_attempts):
            try:
                trades = await self._get_client().futures_account_trades(
                    symbol=symbol,
                    startTime=order_time_ms - 1000,
                    endTime=order_time_ms + 30000,
                    limit=20,
                )
            except Exception as e:
                logger.warning(
                    f"userTrades recovery for {symbol} order {order_id} "
                    f"attempt {attempt + 1} failed: {e}"
                )
                trades = []

            matching = [t for t in trades if t.get("orderId") == numeric_order_id]
            if matching:
                total_qty = 0.0
                total_notional = 0.0
                for t in matching:
                    qty = float(t.get("qty", 0))
                    price = float(t.get("price", 0))
                    total_qty += qty
                    total_notional += qty * price
                if total_qty > 0 and total_notional > 0:
                    vwap = total_notional / total_qty
                    if attempt > 0:
                        logger.info(
                            f"Recovered avg_price for {symbol} order "
                            f"{order_id} from userTrades on attempt "
                            f"{attempt + 1}: price={vwap}"
                        )
                    else:
                        logger.warning(
                            f"Recovered avg_price for {symbol} order "
                            f"{order_id} from userTrades: price={vwap} "
                            f"(order response had avg_price=0 with "
                            f"filled_qty={matching[0].get('qty')})"
                        )
                    return vwap

            if attempt < max_attempts - 1:
                import asyncio as _asyncio

                await _asyncio.sleep(retry_delay_seconds)

        logger.error(
            f"Could not recover avg_price for {symbol} order {order_id} "
            f"from userTrades after {max_attempts} attempts. "
            f"Position will be refused by create_position."
        )
        return None

    async def cancel_order(self, symbol: str, order_id: str) -> bool:
        """Cancel a futures order."""
        await self._request(
            "futures_cancel_order",
            lambda: self._get_client().futures_cancel_order(
                symbol=symbol, orderId=int(order_id)
            ),
            weight=1,
        )
        logger.info(f"Futures order cancelled: {symbol} {order_id}")
        return True

    async def fetch_order(
        self,
        symbol: str,
        order_id: str,
        order_time_ms: Optional[int] = None,
    ) -> Order:
        """Fetch futures order status.

        Args:
            symbol: Trading symbol.
            order_id: Exchange-assigned order id.
            order_time_ms: Order submission time in ms since epoch. If
                provided AND the response has avgPrice=0 with filled_qty>0,
                triggers a recovery from userTrades.
        """
        data = await self._request(
            "futures_get_order",
            lambda: self._get_client().futures_get_order(
                symbol=symbol, orderId=int(order_id)
            ),
            weight=1,
        )

        order = Order(
            symbol=symbol,
            order_id=str(data["order_id"]),
            status=data["status"],
            filled_qty=float(data.get("executed_qty", 0)),
            avg_price=float(data.get("avg_price", 0)),
            side=data["side"],
            order_type=data["type"].lower(),
            client_order_id=data.get("client_order_id", ""),
        )

        if (
            order.avg_price == 0
            and order.filled_qty > 0
            and order_time_ms is not None
            and order.order_id
        ):
            recovered = await self.recover_avg_price(
                symbol, order.order_id, order_time_ms
            )
            if recovered is not None:
                order.avg_price = recovered

        return order

    async def fetch_balance(self) -> AccountInfo:
        """Fetch futures account information."""
        data = await self._request(
            "futures_account",
            lambda: self._get_client().futures_account(),
            weight=5,
        )
        positions_raw = data.get("positions", []) if isinstance(data, dict) else []
        positions = (
            [_parse_position_info(p) for p in positions_raw] if positions_raw else None
        )
        account_data = {k: v for k, v in data.items() if k != "positions"}
        return AccountInfo(**account_data, positions=positions)

    async def get_symbol_info(self, symbol: str) -> SymbolInfo:
        """Get trading rules and metadata for a symbol."""
        data = await self._request(
            "futures_exchange_info",
            lambda: self._get_client().futures_exchange_info(),
            weight=1,
        )
        symbols = data.get("symbols", [])
        symbol_info = next((s for s in symbols if s.get("symbol") == symbol), None)
        if not symbol_info:
            raise BinanceClientError(f"Symbol {symbol} not found")

        filters = symbol_info.get("filters", [])
        lot_size = next(
            (f for f in filters if f.get("filter_type") == "LOT_SIZE"), None
        )
        price_filter = next(
            (f for f in filters if f.get("filter_type") == "PRICE_FILTER"), None
        )

        if not lot_size or not price_filter:
            raise BinanceClientError(f"Missing required filters for {symbol}")

        qty_precision = _precision_from_step(lot_size["step_size"])
        price_precision = _precision_from_step(price_filter["tick_size"])

        notional_filter = _parse_notional_filter(filters)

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
            notional_filter=notional_filter,
        )

    async def set_leverage(self, symbol: str, leverage: int) -> LeverageResult:
        """Set leverage for a futures symbol.

        Silently succeeds if leverage is already set (Binance error -4028).
        """
        try:
            data = await self._request(
                "futures_change_leverage",
                lambda: self._get_client().futures_change_leverage(
                    symbol=symbol, leverage=leverage
                ),
                weight=1,
            )
            logger.info(f"Set leverage for {symbol} to {leverage}x")
            return LeverageResult(
                leverage=int(data["leverage"]),
                max_notional_value=str(data.get("max_notional_value", "")),
                symbol=data.get("symbol", symbol),
            )
        except BinanceClientError as e:
            err_str = str(e)
            if "-4028" in err_str or "no need to change" in err_str.lower():
                logger.debug(f"Leverage for {symbol} already {leverage}x")
                return LeverageResult(
                    leverage=leverage,
                    max_notional_value="",
                    symbol=symbol,
                )
            raise

    async def set_margin_type(self, symbol: str, margin_type: str) -> None:
        """Set margin type (ISOLATED or CROSSED) for a futures symbol.

        Silently succeeds if margin type is already set (Binance error -4046).
        """
        if margin_type not in ("ISOLATED", "CROSSED"):
            raise BinanceClientError(
                f"Invalid margin type: {margin_type}. Must be 'ISOLATED' or 'CROSSED'"
            )

        try:
            await self._request(
                "futures_change_margin_type",
                lambda: self._get_client().futures_change_margin_type(
                    symbol=symbol, marginType=margin_type
                ),
                weight=1,
            )
            logger.info(f"Set margin type for {symbol} to {margin_type}")
        except BinanceClientError as e:
            # -4046 = No need to change margin type (already set)
            if "-4046" in str(e) or "no need to change" in str(e).lower():
                logger.debug(f"Margin type for {symbol} already {margin_type}")
                return
            raise

    async def get_position_info(
        self, symbol: Optional[str] = None
    ) -> Optional[PositionInfo]:
        """Get current futures position information.

        Returns:
            PositionInfo for the symbol, or None if no position/open orders exist.
        """
        params = {"symbol": symbol} if symbol else {}
        data = await self._request(
            "futures_position_information",
            lambda: self._get_client().futures_position_information(**params),
            weight=5,
        )
        positions = data if isinstance(data, list) else []
        if not positions:
            return None

        pos = positions[0]
        if symbol:
            for p in positions:
                if p.get("symbol") == symbol:
                    pos = p
                    break

        return _parse_position_info(pos)

    async def get_funding_rate(
        self, symbol: str, limit: int = 1
    ) -> List[FundingRateEntry]:
        """Get funding rate history for a futures symbol."""
        data = await self._request(
            "futures_funding_rate",
            lambda: self._get_client().futures_funding_rate(symbol=symbol, limit=limit),
            weight=1,
        )
        entries = data if isinstance(data, list) else []
        return [
            FundingRateEntry(
                symbol=e.get("symbol", symbol),
                funding_rate=float(e.get("funding_rate", 0)),
                funding_time=int(e.get("funding_time", 0)),
                mark_price=float(e["mark_price"]) if "mark_price" in e else None,
            )
            for e in entries
        ]

    async def get_exchange_info(self) -> ExchangeInfo:
        """Fetch exchange information including all trading symbols."""
        data = await self._request(
            "futures_exchange_info",
            lambda: self._get_client().futures_exchange_info(),
            weight=10,
        )
        return ExchangeInfo(**data)

    async def fetch_all_tickers(self) -> List[Ticker24h]:
        """Fetch 24-hour ticker data for all symbols (weight 40).

        Returns:
            List of Ticker24h for every trading pair.
        """
        data = await self._request(
            "futures_ticker_all",
            lambda: self._get_client().futures_ticker(),
            weight=40,
        )
        if isinstance(data, dict):
            data = [data]
        return [
            Ticker24h(
                symbol=item.get("symbol", ""),
                open_time=int(item.get("open_time", 0)),
                open_price=float(item.get("open_price", 0)),
                high_price=float(item.get("high_price", 0)),
                low_price=float(item.get("low_price", 0)),
                last_price=float(item.get("last_price", 0)),
                volume=float(item.get("volume", 0)),
                close_time=int(item.get("close_time", 0)),
                quote_volume=float(item.get("quote_volume", 0)),
                count=int(item.get("count", 0)),
                taker_buy_volume=float(item.get("taker_buy_volume", 0)),
                taker_buy_quote_volume=float(item.get("taker_buy_quote_volume", 0)),
                price_change=float(item.get("price_change", 0)),
                price_change_percent=float(item.get("price_change_percent", 0)),
                weighted_avg_price=float(item.get("weighted_avg_price", 0)),
                first_id=int(item.get("first_id", 0)),
                last_id=int(item.get("last_id", 0)),
            )
            for item in data
        ]

    async def fetch_book_tickers(self) -> List[Dict[str, Any]]:
        """Fetch best bid/ask for every futures symbol (weight 2).

        Hits ``/fapi/v1/ticker/bookTicker`` with no symbol filter, which
        returns the full bookTicker list in one call. Each entry is
        normalized to snake_case keys by :func:`_normalize_keys`:

            ``symbol``, ``bid_price``, ``bid_qty``, ``ask_price``,
            ``ask_qty``, ``time``.

        The collector's pre-fetch uses this to seed its
        ``_last_known_tick`` cache so the heartbeat job has data from
        t=0 instead of waiting for the first reactive WS message (which
        can be 20+ minutes for low-liquidity pairs).

        Returns:
            List of bookTicker dicts (snake_case keys). Empty list on
            empty payload; per-entry defensive defaults applied at the
            call site (the collector validates fields it needs).
        """
        data = await self._request(
            "futures_book_ticker",
            lambda: self._get_client().futures_orderbook_ticker(),
            weight=2,
        )
        if isinstance(data, dict):
            data = [data]
        return data  # type: ignore[no-any-return]

    async def fetch_book_ticker(self, symbol: str) -> Dict[str, Any]:
        """Fetch best bid/ask for a single futures symbol (weight 2).

        Hits ``/fapi/v1/ticker/bookTicker?symbol=XXX`` and returns a
        single bookTicker dict with snake_case keys:

            ``symbol``, ``bid_price``, ``bid_qty``, ``ask_price``,
            ``ask_qty``, ``time``.

        This is the per-symbol counterpart to :meth:`fetch_book_tickers`
        and is the right call for touch-price lookups (e.g. dry-run
        fill realism): it returns just the best bid/ask — no depth
        pagination, no invalid-``limit`` validation, weight 2 either
        way. Avoids the ``/fapi/v1/depth`` endpoint, whose ``limit``
        must be in ``{5, 10, 20, 50, 100, 500, 1000}`` (``-4021``
        otherwise); see :data:`_NON_RETRYABLE_CLIENT_CODES`.

        Args:
            symbol: Trading symbol (e.g. ``"BTCUSDT"``).

        Returns:
            Single bookTicker dict (snake_case keys). Empty dict on
            empty payload; the caller is responsible for defensive
            field access (``ticker.get("bid_price")``).
        """
        data = await self._request(
            "futures_book_ticker",
            lambda: self._get_client().futures_orderbook_ticker(symbol=symbol),
            weight=2,
        )
        if isinstance(data, list):
            data = data[0] if data else {}
        return data  # type: ignore[no-any-return]

    async def get_ticker_24h(self, symbol: str) -> Ticker24h:
        """Fetch 24-hour ticker data for a symbol."""
        data = await self._request(
            "futures_ticker",
            lambda: self._get_client().futures_ticker(symbol=symbol),
            weight=1,
        )
        return Ticker24h(
            symbol=data.get("symbol", symbol),
            open_time=int(data.get("open_time", 0)),
            open_price=float(data.get("open_price", 0)),
            high_price=float(data.get("high_price", 0)),
            low_price=float(data.get("low_price", 0)),
            last_price=float(data.get("last_price", 0)),
            volume=float(data.get("volume", 0)),
            close_time=int(data.get("close_time", 0)),
            quote_volume=float(data.get("quote_volume", 0)),
            count=int(data.get("count", 0)),
            taker_buy_volume=float(data.get("taker_buy_volume", 0)),
            taker_buy_quote_volume=float(data.get("taker_buy_quote_volume", 0)),
            price_change=float(data.get("price_change", 0)),
            price_change_percent=float(data.get("price_change_percent", 0)),
            weighted_avg_price=float(data.get("weighted_avg_price", 0)),
            first_id=int(data.get("first_id", 0)),
            last_id=int(data.get("last_id", 0)),
        )

    def get_status(self) -> Dict[str, Any]:
        """Get client status information."""
        return {
            "mode": self.config.mode,
            "circuit_breaker_state": self.circuit_breaker.state,
            "rate_limit_usage": self.rate_limiter.get_current_rate(),
        }

    async def __aenter__(self) -> "BinanceClient":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()


def _parse_position_info(data: Dict[str, Any]) -> PositionInfo:
    """Parse normalized position dict into PositionInfo model."""
    return PositionInfo(
        symbol=data["symbol"],
        break_even_price=float(data.get("break_even_price", 0)),
        entry_price=float(data.get("entry_price", 0)),
        is_auto_add_margin=bool(data.get("is_auto_add_margin", False)),
        isolated_margin=float(data.get("isolated_margin", 0)),
        isolated_wallet=float(data.get("isolated_wallet", 0)),
        leverage=int(data.get("leverage", 1)),
        liquidation_price=float(data.get("liquidation_price", 0)),
        margin_type=data.get("margin_type", "ISOLATED").upper(),
        mark_price=float(data.get("mark_price", 0)),
        position_amt=float(data.get("position_amt", 0)),
        position_side=data.get("position_side", "BOTH"),
        un_realized_profit=float(
            data["un_realized_profit"]
            if "un_realized_profit" in data
            else data.get("unrealized_profit", 0)
        ),
        update_time=int(data.get("update_time", 0)),
    )


__all__ = [
    "BinanceClient",
    "BinanceClientConfig",
    "BinanceClientError",
    "BinanceRestClientConfig",
    "RateLimitConfig",
    "RetryConfig",
    "CircuitBreakerConfig",
    "RateLimiter",
    "CircuitBreaker",
]
