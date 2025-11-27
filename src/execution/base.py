"""Base execution engine with common orchestration logic."""

import asyncio
import json
import uuid
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, List, Literal, Optional

from pydantic import BaseModel

from src.domain import ExecutionResult, Order, Signal, TradeLeg
from src.position_manager import BasePositionManager
from src.streams.consumer import BaseConsumer
from src.streams.publisher import BasePublisher
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.domain import SymbolInfo


class ExecutionConfig(BaseModel):
    """Configuration for the ExecutionEngine.

    Controls execution behavior and validates client-specific constraints:
    - Futures clients MUST provide leverage_ratio and margin_mode
    - Spot clients MUST NOT provide leverage_ratio or margin_mode

    Attributes:
        execution_mode: Execution engine type ('paper' for simulation, 'exchange' for real trading)
        client_type: Type of exchange client ('futures' or 'spot')
        order_timeout_seconds: Maximum time to wait for order execution
        max_retries: Maximum number of retry attempts for transient failures
        leverage_ratio: Leverage multiplier (futures only, e.g., 3.0 for 3x)
        margin_mode: Margin type for futures (futures only, 'ISOLATED' or 'CROSSED')
        slippage_bps: Simulated slippage in basis points (paper trading only)
    """

    execution_mode: Literal["paper", "exchange"] = "exchange"
    client_type: Literal["futures", "spot"] = "futures"
    order_timeout_seconds: int = 30
    max_retries: int = 3
    leverage_ratio: float | None = 1
    margin_mode: Literal["ISOLATED", "CROSSED"] = "ISOLATED"
    poll_interval_ms: int = 500  # Interval between order status polls
    position_budget_usd: float = 1000.0  # Default USD budget per position
    max_positions: int = 1  # Max concurrent open positions
    max_trades: int = 10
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
        position_manager: Optional[BasePositionManager] = None,
        consumer: Optional[BaseConsumer] = None,
        publisher: Optional[BasePublisher] = None,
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
        self.position_manager = position_manager
        self.consumer = consumer
        self.publisher = publisher
        if self.consumer:
            self.consumer.parser = lambda data: Signal(**json.loads(data["data"]))

    def register_strategies(self, strategies: List[str]) -> None:
        """Register strategy streams to listen for signals.

        Args:
            strategies: List of strategy stream names
        """
        if not self.consumer:
            logger.error("Consumer not configured; cannot register strategies.")
            return

        for strategy in strategies:
            self.consumer.register_callback(f"signals:{strategy}", self._on_signal)
            logger.info(f"Registered strategy stream: {strategy}")

    @abstractmethod
    async def _execute_leg(self, leg: TradeLeg, idx: int, leg_budget: float) -> Order:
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

        try:
            logger.info(
                f"Execution {execution_id}: Starting with {len(signal.legs)} legs "
                f"from signal {signal.id}"
            )
            leg_budget = self.config.position_budget_usd / len(signal.legs)
            # Execute each leg sequentially
            # Execute all legs concurrently
            leg_tasks = [
                self._execute_leg(leg, idx, leg_budget)
                for idx, leg in enumerate(signal.legs)
            ]
            filled_orders = await asyncio.gather(*leg_tasks)

            for idx, order in enumerate(filled_orders):
                logger.info(
                    f"Execution {execution_id}: Leg {idx} filled - "
                    f"{order.side} {order.filled_qty} {order.symbol} @ {order.avg_price}"
                )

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

            # Publish execution result
            await self._publish_result(result)

        except Exception as e:
            # Rollback all filled orders on any failure
            logger.error(
                f"Execution {execution_id}: FAILED - {str(e)}. "
                f"Rolling back {len(filled_orders)} filled orders."
            )
            await self._rollback(filled_orders, execution_id)

            result = ExecutionResult(
                id=execution_id,
                signal_id=signal.id,
                success=False,
                orders=filled_orders,
                total_latency_ms=sum(order.latency_ms for order in filled_orders),
                error=str(e),
            )

            # Publish failed execution result
            await self._publish_result(result)

        return result

    async def sync_position(self, signal: Signal, execution_result: ExecutionResult):
        """Sync position to database after successful execution.

        Args:
            signal: Signal that was executed
            execution_result: Result of the execution
        """
        if not self.position_manager:
            logger.warning("PositionManager not provided; skipping position sync.")
            return

        if execution_result.success:
            if signal.signal_type == "OPEN":
                position = await self.position_manager.create_position(
                    signal, execution_result
                )
            elif signal.signal_type in ("CLOSE", "FORCE_CLOSE"):
                position = await self.position_manager.close_position(
                    signal.id,
                    {o.client_order_id: o.avg_price for o in execution_result.orders},
                    {
                        o.client_order_id: l.price
                        for o, l in zip(execution_result.orders, signal.legs)
                    },
                    reason=signal.metadata.get("reason", None),
                )
                self.total_trades += 1
            logger.info(f"Synchronized position {position.id} to database.")
        else:
            logger.info("Execution failed; no position to sync.")

    async def _publish_result(self, result: ExecutionResult) -> None:
        """Publish execution result to Redis stream.

        Args:
            result: ExecutionResult to publish
        """
        if not self.publisher:
            logger.debug("Publisher not configured; skipping result publishing.")
            return

        stream_name = "execution:results"

        # Convert result to dict for Redis
        result_data = result.model_dump_json()

        entry_id = await self.publisher.publish(stream_name, result_data)

        if entry_id:
            logger.debug(
                f"Published execution result {result.id} to {stream_name} "
                f"with entry_id {entry_id}"
            )
        else:
            logger.error(
                f"Failed to publish execution result {result.id} to {stream_name}"
            )

    async def _on_signal(self, signal: Signal) -> None:
        """Process incoming signal from stream.

        Args:
            signal: Signal object from Redis stream
        """
        try:
            # Convert stream data to Signal object

            logger.info(
                f"Received signal {signal.id} from stream: "
                f"type={signal.signal_type}, legs={len(signal.legs)}"
            )
            active_positions = await self.position_manager.get_all_active_positions()
            if (
                signal.signal_type == "OPEN"
                and len(active_positions) >= self.config.max_positions
            ):
                logger.warning(
                    f"Max active positions reached ({self.config.max_positions}). "
                    f"Skipping signal {signal.id}."
                )
                return

            if signal.signal_type in ("CLOSE", "FORCE_CLOSE"):
                position = next(
                    (pos for pos in active_positions if pos.id == signal.id), None
                )
                if not position:
                    logger.warning(
                        f"Position {signal.id} not found for {signal.signal_type} signal. Skipping."
                    )
                    return

            # Execute the signal
            result = await self.execute(signal)

            # Sync position if position_manager is available
            await self.sync_position(signal, result)

            if self.total_trades >= self.config.max_trades:
                logger.info(
                    f"Reached max trades limit ({self.config.max_trades}). "
                    f"Stopping execution engine."
                )
                self.stop_listening()

        except Exception as e:
            logger.error(f"Error processing signal from stream: {e}")

    def start_listening(self, stream: str = "signals:pairsstrategy") -> None:
        """Start listening for signals from Redis stream.

        Args:
            stream: Redis stream name to consume from (default: signals:pairsstrategy)
        """
        if not self.consumer:
            logger.error("Consumer not configured; cannot start listening.")
            return

        logger.info(f"ExecutionEngine starting to listen for signals on {stream}")
        self.is_listening = True
        self.consumer.start()

    def stop_listening(self) -> None:
        """Stop listening for signals."""
        if not self.consumer:
            logger.error("Consumer not configured; cannot stop listening.")
            return

        logger.info("ExecutionEngine stopping signal listening")
        self.is_listening = False
        self.consumer.stop()
