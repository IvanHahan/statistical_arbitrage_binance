import asyncio
import json
import time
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
        simulation_mode: If True, uses simulated execution (no real trades)
        slippage_bps: Simulated slippage in basis points (simulation only)
    """

    client_type: Literal["futures", "spot"] = "futures"
    order_timeout_seconds: int = 30
    max_retries: int = 3
    leverage_ratio: float | None = 1
    margin_mode: Literal["ISOLATED", "CROSSED"] = "ISOLATED"
    poll_interval_ms: int = 500  # Interval between order status polls
    position_budget_usd: float = 1000.0  # Default USD budget per position
    max_positions: int = 1  # Max concurrent open positions
    max_trades: int = 10
    # Simulation-specific settings
    slippage_bps: float = 5.0  # Simulated slippage in basis points


class ConfigurationError(Exception):
    """Raised when ExecutionConfig fails validation."""

    pass


class BaseExecutionEngine(ABC):
    """Abstract base class for execution engines.

    Provides common orchestration logic for multi-leg signal execution.
    Subclasses implement the actual order placement mechanism:
    - LiveExecutionEngine: Places real orders via BinanceClient
    - SimulationExecutionEngine: Simulates fills without exchange API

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
            position_manager: Optional PositionManager for syncing positions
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
            elif signal.signal_type == "CLOSE":
                position = await self.position_manager.close_position(
                    signal.id,
                    {o.client_order_id: o.avg_price for o in execution_result.orders},
                    {
                        o.client_order_id: l.price
                        for o, l in zip(execution_result.orders, signal.legs)
                    },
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

            if signal.signal_type == "CLOSE":
                position = next(
                    (pos for pos in active_positions if pos.id == signal.id), None
                )
                if not position:
                    logger.warning(
                        f"Position {signal.id} not found for CLOSE signal. Skipping."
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


class ExchangeExecutionEngine(BaseExecutionEngine):
    """Execution engine that places orders via exchange API.

    Works with both mainnet (real money) and testnet (paper money).
    Places actual orders on the exchange and polls for fill status.
    Implements rollback by placing offsetting orders on failure.

    Attributes:
        client: BinanceClient instance for placing/canceling orders
    """

    def __init__(
        self,
        client: "BinanceClient",
        config: ExecutionConfig,
        position_manager: Optional[PositionManager] = None,
        consumer: Optional[BaseConsumer] = None,
        publisher: Optional[BasePublisher] = None,
    ):
        """Initialize ExchangeExecutionEngine.

        Args:
            client: BinanceClient instance (supports both futures and spot)
            config: ExecutionConfig with validation parameters
            position_manager: Optional PositionManager for syncing positions
            consumer: Optional BaseConsumer for listening to signal streams
            publisher: Optional BasePublisher for publishing execution results

        Raises:
            ConfigurationError: If config doesn't match client type
        """
        super().__init__(config, position_manager, consumer, publisher)
        self.client = client
        self._symbol_info_cache = {}
        self._validate_config()
        logger.info(
            f"ExchangeExecutionEngine initialized with {config.client_type} client "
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

    async def _execute_leg(self, leg: TradeLeg, idx: int, leg_budget: float) -> Order:
        """Execute a single trade leg via the exchange client.

        Args:
            leg: TradeLeg to execute
            idx: Index of the leg in the signal
            leg_budget: USD budget allocated to this leg

        Returns:
            Filled Order object
        """
        # Calculate quantity from USD target and expected price
        quantity = leg.quantity or leg_budget / leg.price

        logger.debug(
            f"Executing leg {idx}: {leg.side} {quantity} {leg.symbol} "
            f"@ target USD {leg_budget} and expected price {leg.price}"
        )

        # Create Order object
        order = Order(
            symbol=leg.symbol,
            side=leg.side,
            qty=quantity,
            order_type="market",
            market="futures" if self.config.client_type == "futures" else "spot",
            client_order_id=leg.id,
        )

        order = await self._calibrate_order(order)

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
            Order with updated status, filled_amount, average_price, commission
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

    async def _fetch_symbol_precision(self, symbol: str) -> None:
        """Fetch and cache symbol precision info from exchange."""
        symbol_info = await self.client.get_symbol_info(symbol=symbol)
        self._symbol_info_cache[symbol] = symbol_info

    async def _calibrate_order(self, order: Order) -> Order:
        """Calibrate order to meet Binance precision requirements.

        Adjusts qty to LOT_SIZE step_size and price to quote precision.

        Args:
            order: Order with qty and price to calibrate

        Returns:
            Order with calibrated qty and price
        """
        from decimal import ROUND_DOWN, Decimal

        # Get symbol info
        symbol_info: SymbolInfo = self._symbol_info_cache.get(order.symbol)
        if not symbol_info:
            await self._fetch_symbol_precision(order.symbol)
            symbol_info = self._symbol_info_cache.get(order.symbol)

        if not symbol_info:
            return order

        # Calibrate quantity to step_size
        if order.qty and order.qty > 0:
            lot_size = symbol_info.lot_size_filter
            decimal_qty = Decimal(str(order.qty))
            decimal_step = Decimal(str(lot_size.step_size))

            # Round down to step_size
            calibrated_qty = float((decimal_qty // decimal_step) * decimal_step)

            # Clamp to min/max bounds
            calibrated_qty = max(
                lot_size.min_qty, min(calibrated_qty, lot_size.max_qty)
            )
            order.qty = calibrated_qty

        # Calibrate price (limit orders only)
        if order.order_type == "limit" and order.price and order.price > 0:
            decimal_price = Decimal(str(order.price))
            precision = symbol_info.price_precision

            # Build quantize string: "0.XX" where X count = precision
            quantize_str = "1" if precision == 0 else "0." + "0" * precision

            # Round down to precision
            calibrated_price = float(
                decimal_price.quantize(Decimal(quantize_str), rounding=ROUND_DOWN)
            )
            order.price = calibrated_price

        return order


class PaperExecutionEngine(BaseExecutionEngine):
    """Execution engine for paper trading and backtesting.

    Simulates order fills locally using signal prices with optional slippage.
    Does NOT use any exchange API - purely local simulation.
    Registers trades to position manager for P&L tracking.

    Attributes:
        slippage_bps: Simulated slippage in basis points
    """

    def __init__(
        self,
        config: ExecutionConfig,
        position_manager: Optional[PositionManager] = None,
        consumer: Optional[BaseConsumer] = None,
        publisher: Optional[BasePublisher] = None,
    ):
        """Initialize PaperExecutionEngine.

        Args:
            config: ExecutionConfig with validation parameters
            position_manager: Optional PositionManager for syncing positions
            consumer: Optional BaseConsumer for listening to signal streams
            publisher: Optional BasePublisher for publishing execution results

        Note:
            Does NOT require a BinanceClient - no exchange API calls.
        """
        super().__init__(config, position_manager, consumer, publisher)
        self.slippage_bps = config.slippage_bps
        logger.info(
            f"PaperExecutionEngine initialized "
            f"(slippage={self.slippage_bps}bps, budget=${config.position_budget_usd})"
        )

    async def _execute_leg(self, leg: TradeLeg, idx: int, leg_budget: float) -> Order:
        """Simulate execution of a single trade leg.

        Calculates fill price with slippage applied in the direction
        unfavorable to the trader (higher for BUY, lower for SELL).

        Args:
            leg: TradeLeg to simulate
            idx: Index of the leg in the signal
            leg_budget: USD budget allocated to this leg

        Returns:
            Simulated filled Order object
        """
        import random

        # Calculate quantity from USD target and expected price
        quantity = leg.quantity or leg_budget / leg.price

        # Apply slippage (unfavorable direction for trader)
        # Random slippage between 0 and max slippage_bps
        actual_slippage_bps = random.uniform(0, self.slippage_bps)
        slippage_multiplier = actual_slippage_bps / 10000.0

        if leg.side == "BUY":
            # Slippage makes buy price higher
            fill_price = leg.price * (1 + slippage_multiplier)
        else:
            # Slippage makes sell price lower
            fill_price = leg.price * (1 - slippage_multiplier)

        # Simulate execution latency (1-50ms)
        simulated_latency_ms = random.randint(1, 50)

        logger.debug(
            f"Simulating leg {idx}: {leg.side} {quantity} {leg.symbol} "
            f"@ {fill_price:.6f} (expected: {leg.price:.6f}, slippage: {actual_slippage_bps:.2f}bps)"
        )

        # Create filled Order object
        order = Order(
            symbol=leg.symbol,
            side=leg.side,
            qty=quantity,
            order_type="market",
            market="futures" if self.config.client_type == "futures" else "spot",
            client_order_id=leg.id,
            order_id=f"SIM-{leg.id}",
            status="FILLED",
            filled_qty=quantity,
            avg_price=fill_price,
            commission=quantity * fill_price * 0.0004,  # Simulate 0.04% commission
            latency_ms=simulated_latency_ms,
        )

        return order

    async def _rollback(self, filled_orders: List[Order], execution_id: str) -> None:
        """Simulate rollback of filled orders.

        In simulation mode, rollback is a no-op since no real orders exist.
        Just logs the rollback for tracking purposes.

        Args:
            filled_orders: List of Order objects that were simulated
            execution_id: Execution ID for logging context
        """
        for idx, order in enumerate(filled_orders):
            reverse_side = "SELL" if order.side == "BUY" else "BUY"
            logger.warning(
                f"Execution {execution_id}: Simulated rollback leg {idx} - "
                f"{reverse_side} {order.filled_qty} {order.symbol} (no real orders to cancel)"
            )


# Backwards compatibility alias
ExecutionEngine = ExchangeExecutionEngine
