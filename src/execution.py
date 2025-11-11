import asyncio
import time
import uuid
from typing import List, Literal

from pydantic import BaseModel

from src.domain import ExecutionResult, Order, Signal, TradeLeg
from src.infra.exchange import BinanceClient
from src.utils.logging import logger


class ExecutionConfig(BaseModel):
    """Configuration for the ExecutionEngine.

    Controls execution behavior and validates client-specific constraints:
    - Futures clients MUST provide leverage_ratio and margin_mode
    - Spot clients MUST NOT provide leverage_ratio or margin_mode

    Attributes:
        client_type: Type of exchange client ('futures' or 'spot')
        order_timeout_seconds: Maximum time to wait for order execution
        max_retries: Maximum number of retry attempts for transient failures
        leverage_ratio: Leverage multiplier (futures only, e.g., 3.0 for 3x)
        margin_mode: Margin type for futures (futures only, 'ISOLATED' or 'CROSSED')
    """

    client_type: Literal["futures", "spot"]
    order_timeout_seconds: int
    max_retries: int
    leverage_ratio: float | None = None
    margin_mode: Literal["ISOLATED", "CROSSED"] | None = None
    poll_interval_ms: int = 500  # Interval between order status polls


class ConfigurationError(Exception):
    """Raised when ExecutionConfig fails validation."""

    pass


class ExecutionEngine:
    """Orchestrates order execution using a BinanceClient.

    Implements atomic multi-leg execution with rollback on partial failure.
    Validates configuration based on client type (futures vs spot).

    Attributes:
        client: BinanceClient instance for placing/canceling orders
        config: ExecutionConfig with timeout, retry, and client-type settings
    """

    def __init__(
        self,
        client: "BinanceClient",
        config: ExecutionConfig,
    ):
        """Initialize ExecutionEngine.

        Args:
            client: BinanceClient instance (supports both futures and spot)
            config: ExecutionConfig with validation parameters

        Raises:
            ConfigurationError: If config doesn't match client type
        """
        self.client = client
        self.config = config
        self._symbol_info_cache = {}
        self._validate_config()
        logger.info(
            f"ExecutionEngine initialized with {config.client_type} client "
            f"(timeout={config.order_timeout_seconds}s, retries={config.max_retries})"
        )

    def _validate_config(self) -> None:
        """Validate configuration matches expected constraints.

        Raises:
            ConfigurationError: If futures config is missing leverage/margin_mode,
                               or if spot config incorrectly includes them
        """
        if self.config.client_type == "futures":
            if self.config.leverage_ratio is None:
                raise ConfigurationError(
                    "Futures client requires leverage_ratio to be set"
                )
            if self.config.margin_mode not in ["ISOLATED", "CROSSED"]:
                raise ConfigurationError(
                    f"Futures client requires margin_mode to be 'ISOLATED' or 'CROSSED', "
                    f"got {self.config.margin_mode}"
                )
        elif self.config.client_type == "spot":
            if self.config.leverage_ratio is not None:
                raise ConfigurationError("Spot client does not support leverage_ratio")
            if self.config.margin_mode is not None:
                raise ConfigurationError("Spot client does not support margin_mode")

    async def execute(self, signal: Signal) -> ExecutionResult:
        """Execute a multi-leg signal atomically.

        Executes each leg sequentially. On any failure, rolls back all previously
        filled orders to maintain portfolio atomicity.

        Args:
            signal: Signal with one or more trade legs to execute

        Returns:
            ExecutionResult with success status, filled orders, and any errors

        Side Effects:
            - Places market orders on exchange (actual trades)
            - On failure, cancels/reverses all filled orders
        """
        execution_id = str(uuid.uuid4())
        filled_orders: List[Order] = []

        try:
            logger.info(
                f"Execution {execution_id}: Starting with {len(signal.legs)} legs "
                f"from signal {signal.signal_id}"
            )

            # Execute each leg sequentially
            for idx, leg in enumerate(signal.legs):
                order = await self._execute_leg(leg, idx)
                filled_orders.append(order)
                logger.info(
                    f"Execution {execution_id}: Leg {idx} filled - "
                    f"{order.side} {order.filled_qty} {order.symbol} @ {order.avg_price}"
                )

            # All legs successful
            total_latency_ms = sum(order.latency_ms for order in filled_orders)
            result = ExecutionResult(
                execution_id=execution_id,
                signal_id=signal.signal_id,
                success=True,
                orders=filled_orders,
                total_latency_ms=total_latency_ms,
            )
            logger.info(
                f"Execution {execution_id}: SUCCESS - "
                f"{len(filled_orders)} legs filled in {total_latency_ms}ms"
            )

        except Exception as e:
            # Rollback all filled orders on any failure
            logger.error(
                f"Execution {execution_id}: FAILED - {str(e)}. "
                f"Rolling back {len(filled_orders)} filled orders."
            )
            await self._rollback(filled_orders, execution_id)

            result = ExecutionResult(
                execution_id=execution_id,
                signal_id=signal.signal_id,
                success=False,
                orders=filled_orders,
                total_latency_ms=sum(order.latency_ms for order in filled_orders),
                error=str(e),
            )

        return result

    async def _execute_leg(self, leg: TradeLeg, idx: int) -> Order:
        """Execute a single trade leg.

        Converts USD target size to quantity and places market order via client.

        Args:
            leg: TradeLeg with symbol, side, and target USD size
            idx: Index of this leg in the parent signal

        Returns:
            Order with filled details (order_id, avg_price, filled_qty, commission, latency_ms)

        Raises:
            Exception: If order placement or execution fails
        """
        # Calculate quantity from USD target and expected price
        quantity = leg.target_size_usd / leg.expected_price
        quantity = await self._round_quantity(quantity, leg.symbol)

        logger.debug(
            f"Executing leg {idx}: {leg.side} {quantity} {leg.symbol} "
            f"@ target USD {leg.target_size_usd}"
        )

        # Create Order object
        order = Order(
            symbol=leg.symbol,
            side=leg.side,
            qty=quantity,
            order_type="market",
            market="futures" if self.config.client_type == "futures" else "spot",
        )

        # Place market order via client
        order = await self.client.place_order(order)

        filled_order = await self._poll_order_status(order.order_id, order.symbol)

        return filled_order

    async def _rollback(self, filled_orders: List[Order], execution_id: str) -> None:
        """Reverse all filled orders to maintain atomicity.

        Places offsetting orders for each filled leg (BUY -> SELL, SELL -> BUY)
        to close positions.

        Args:
            filled_orders: List of Order objects that were successfully filled
            execution_id: Execution ID for logging context
        """
        for idx, order in enumerate(filled_orders):
            try:
                # Reverse order: BUY becomes SELL, SELL becomes BUY
                reverse_side = "SELL" if order.side == "BUY" else "BUY"

                logger.warning(
                    f"Execution {execution_id}: Rolling back leg {idx} - "
                    f"Placing {reverse_side} {order.filled_qty} {order.symbol}"
                )

                reverse_order = Order(
                    symbol=order.symbol,
                    side=reverse_side,
                    qty=order.filled_qty,
                    order_type="market",
                    market=order.market,
                )

                await self.client.place_order(reverse_order)
                logger.info(f"Execution {execution_id}: Rollback leg {idx} SUCCESS")

            except Exception as e:
                logger.error(
                    f"Execution {execution_id}: Rollback leg {idx} FAILED - {str(e)}. "
                    f"Manual intervention may be required."
                )

    async def _poll_order_status(self, order_id: str, symbol: str) -> Order:
        """Poll order status until filled or timeout.

        Args:
            order_id: Order ID to track
            symbol: Trading symbol

        Returns:
            Dict with status, filled_amount, average_price, commission
        """
        start_time = time.time()
        poll_interval = self.config.poll_interval_ms / 1000.0  # Convert to seconds

        while time.time() - start_time < self.config.order_timeout_seconds:
            await asyncio.sleep(poll_interval)

            # Fetch order status from Binance API
            order = await self.client.fetch_order(symbol, order_id)

            if order.status in ["PARTIALLY_FILLED", "NEW"]:
                # Continue polling for partial fills
                logger.debug(f"Order {order_id} partially filled: {order.filled_qty}")
                continue
            else:
                return order

        return order

    async def _round_quantity(self, quantity: float, symbol: str) -> float:
        """Round quantity to appropriate precision for Binance.

        Binance has different step sizes for different symbols to avoid
        "Filter failure: LOT_SIZE" errors. This method fetches precision
        from cached exchange info or uses conservative defaults.

        Args:
            quantity: Raw calculated quantity
            symbol: Trading symbol (e.g., 'BTCUSDT')

        Returns:
            Rounded quantity that meets Binance precision requirements
        """
        from decimal import ROUND_DOWN, Decimal

        # Try to get precision from cache
        symbol_info = self._symbol_info_cache.get(symbol)
        if not symbol_info:
            # Fetch and cache symbol precision if not present
            await self._fetch_symbol_precision(symbol)
            symbol_info = self._symbol_info_cache.get(symbol)

        if symbol_info:
            # Use stepSize from LOT_SIZE filter
            step_size = symbol_info.lot_size_filter.step_size
            # Round down to nearest step size
            decimal_qty = Decimal(str(quantity))
            decimal_step = Decimal(str(step_size))

            # Calculate: floor(quantity / stepSize) * stepSize
            rounded = float((decimal_qty // decimal_step) * decimal_step)

            logger.debug(
                f"Rounded quantity for {symbol}: {quantity:.8f} → {rounded:.8f} "
                f"(stepSize={step_size})"
            )
        else:
            # Fallback: use conservative default (2 decimals)
            # This will be used on first order, then cache will be populated
            logger.warning(
                f"No precision info cached for {symbol}, using default 2 decimals. "
                f"Consider calling _fetch_symbol_precision() first."
            )
            decimal_qty = Decimal(str(quantity))
            rounded = float(decimal_qty.quantize(Decimal("0.01"), rounding=ROUND_DOWN))

        return rounded

    async def _fetch_symbol_precision(self, symbol: str) -> None:

        symbol_info = await self.client.get_symbol_info(symbol=symbol)
        self._symbol_info_cache[symbol] = symbol_info
