"""Base execution engine with common orchestration logic."""

import asyncio
import uuid
from abc import ABC, abstractmethod
from typing import List, Literal, Optional

from pydantic import BaseModel

from src.domain import ExecutionResult, Order, Signal, TradeLeg
from src.utils.logging import logger


class ExecutionConfig(BaseModel):
    """Configuration for the ExecutionEngine.

    Controls execution behavior and validates client-specific constraints:
    - Futures clients MUST provide leverage_ratio and margin_mode
    - Spot clients MUST NOT provide leverage_ratio or margin_mode

    Attributes:
        execution_mode: Execution engine type (
            'paper' for simulation, 'exchange' for real trading
        )
        dry_run: Dry-run mode flag. When True, the execution engine stubs order
            placement and the position manager stubs persistence. Composes with
            execution_mode. Binds from EXECUTION__DRY_RUN env var or
            ``execution: {dry_run: true}`` in the YAML. Startup-only; the operator
            changes the mode by editing the env file and restarting the container.
            See ADR-015 D1 + D5.
        client_type: Type of exchange client ('futures' or 'spot')
        order_timeout_seconds: Maximum time to wait for order execution
        max_retries: Maximum number of retry attempts for transient failures
        leverage_ratio: Leverage multiplier (futures only, e.g., 3.0 for 3x)
        margin_mode: Margin type for futures (futures only, 'ISOLATED' or 'CROSSED')
        slippage_bps: Simulated slippage in basis points (paper trading only)
    """

    execution_mode: Literal["paper", "exchange"] = "exchange"
    dry_run: bool = False
    client_type: Literal["futures", "spot"] = "futures"
    order_timeout_seconds: int = 30
    max_retries: int = 3
    leverage_ratio: int | None = None
    margin_mode: Literal["ISOLATED", "CROSSED"] | None = None
    poll_interval_ms: int = 500  # Interval between order status polls
    max_positions: int = 1  # Max concurrent open positions
    # Paper trading settings
    slippage_bps: float = 5.0  # Simulated slippage in basis points


class ConfigurationError(Exception):
    """Raised when ExecutionConfig fails validation."""

    pass


class BaseExecutionEngine(ABC):
    """Abstract base class for execution engines.

    Provides common orchestration logic for multi-leg signal execution.
    Subclasses implement the actual order placement mechanism:
    - ExchangeExecutionEngine: Places orders via exchange API
    - PaperExecutionEngine: Simulates fills locally without API

    Attributes:
        config: ExecutionConfig with timeout, retry, and client-type settings
        position_manager: Optional PositionManager for syncing positions
        consumer: Optional BaseConsumer for listening to signal streams
        publisher: Optional BasePublisher for publishing execution results
    """

    def __init__(
        self,
        config: ExecutionConfig,
    ):
        """Initialize BaseExecutionEngine.

        Args:
            config: ExecutionConfig with validation parameters
            position_manager: Optional BasePositionManager for syncing positions
            consumer: Optional BaseConsumer for listening to signal streams
            publisher: Optional BasePublisher for publishing execution results
        """
        self.config = config
        self.total_trades = 0
        self.is_listening = False

    @abstractmethod
    async def _execute_leg(self, leg: TradeLeg, idx: int) -> Order:
        """Execute a single trade leg.

        Args:
            leg: TradeLeg to execute
            idx: Index of the leg in the signal
            leg_budget: USD budget allocated to this leg

        Returns:
            Filled Order object
        """
        pass

    @abstractmethod
    async def _rollback(self, filled_orders: List[Order], execution_id: str) -> None:
        """Rollback filled orders on execution failure.

        Args:
            filled_orders: List of orders to reverse
            execution_id: Execution ID for logging
        """
        pass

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

        logger.info(
            f"Execution {execution_id}: Starting with {len(signal.legs)} legs "
            f"from signal {signal.id}"
        )
        # Execute all legs concurrently
        leg_tasks = [self._execute_leg(leg, idx) for idx, leg in enumerate(signal.legs)]
        results = await asyncio.gather(*leg_tasks, return_exceptions=True)

        # Separate successful orders from exceptions
        error: Optional[BaseException] = None
        for idx, result_item in enumerate(results):
            if isinstance(result_item, BaseException):
                error = result_item
                logger.error(
                    f"Execution {execution_id}: Leg {idx} FAILED - {str(result_item)}"
                )
            else:
                filled_orders.append(result_item)
                logger.info(
                    f"Execution {execution_id}: Leg {idx} filled - "
                    f"{result_item.side} {result_item.filled_qty} "
                    f"{result_item.symbol} @ {result_item.avg_price}"
                )

        # If any leg failed, rollback all successful ones (only for OPEN)
        if error:
            failed_symbols = [
                signal.legs[idx].symbol
                for idx, result_item in enumerate(results)
                if isinstance(result_item, BaseException)
            ]

            if signal.signal_type == "OPEN":
                logger.error(
                    f"Execution {execution_id}: FAILED - {str(error)}. "
                    f"Rolling back {len(filled_orders)} filled orders."
                )
                await self._rollback(filled_orders, execution_id)

                result = ExecutionResult(
                    id=execution_id,
                    signal_id=signal.id,
                    success=False,
                    orders=filled_orders,
                    total_latency_ms=sum(order.latency_ms for order in filled_orders),
                    error=str(error),
                    failed_symbols=failed_symbols,
                )
            else:
                # CLOSE / FORCE_CLOSE: partial fill is acceptable — close what we can
                logger.warning(
                    f"Execution {execution_id}: CLOSE partially failed — "
                    f"{len(filled_orders)}/{len(signal.legs)} legs filled. "
                    f"Skipping rollback."
                )
                result = ExecutionResult(
                    id=execution_id,
                    signal_id=signal.id,
                    success=bool(filled_orders),
                    orders=filled_orders,
                    total_latency_ms=sum(order.latency_ms for order in filled_orders),
                    error=str(error),
                    failed_symbols=failed_symbols,
                )
        else:
            # All legs successful
            total_latency_ms = sum(order.latency_ms for order in filled_orders)
            result = ExecutionResult(
                id=execution_id,
                signal_id=signal.id,
                success=True,
                orders=filled_orders,
                total_latency_ms=total_latency_ms,
            )
            logger.info(
                f"Execution {execution_id}: SUCCESS - "
                f"{len(filled_orders)} legs filled in {total_latency_ms}ms"
            )

        return result
