import uuid
from typing import TYPE_CHECKING, List, Literal

from pydantic import BaseModel

from src.domain import ExecutionResult, Order, Signal, TradeLeg
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.infra.exchange import BinanceClient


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
        filled_order = await self.client.place_order(order)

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
