"""Signal consumer for automated order execution.

Consumes trading signals from Redis Streams and executes orders through the execution engine.
Integrates risk validation and portfolio tracking.

Architecture:
- Reads from Redis Stream: market_data:signals
- Validates signals via RiskManager
- Executes orders via ExecutionEngine
- Tracks trades in PortfolioManager
- Logs all execution events for audit trail

Design per methodology.md:
- Async-first architecture
- Graceful shutdown handling
- Comprehensive error handling and logging
- Metrics export for monitoring
"""

import ast
import asyncio
import json
from dataclasses import dataclass
from typing import Dict, Optional

from src.data.redis_client import RedisClient
from src.execution.binance_client import BinanceClient
from src.execution.execution_engine import ExecutionConfig, ExecutionEngine, Order
from src.monitoring.metrics import (
    signal_consumer_ack_failures,
    signal_consumer_orders_executed,
    signal_consumer_orders_failed,
    signal_consumer_signals_processed,
)
from src.portfolio.portfolio_manager import PortfolioManager
from src.risk.risk_manager import RiskConfig, RiskManager
from src.strategies.base_strategy import SignalType, StrategySignal
from src.utils.logging import logger


@dataclass
class SignalConsumerConfig:
    """Configuration for signal consumer."""

    redis_stream_key: str = "market_data:signals"
    consumer_group: str = "trading_engine"
    consumer_name: str = "signal_consumer_1"
    read_timeout_ms: int = 1000  # Block for 1 second waiting for signals
    poll_batch_size: int = 10  # Process up to 10 signals per batch
    position_size_usd: float = 1000.0  # Default position size in USD
    enable_trading: bool = True  # Kill switch for order execution


class SignalConsumer:
    """Consumes trading signals and executes orders."""

    def __init__(
        self,
        binance_client: BinanceClient,
        portfolio_manager: PortfolioManager,
        redis_client: RedisClient,
        execution_config: Optional[ExecutionConfig] = None,
        risk_config: Optional[RiskConfig] = None,
        consumer_config: Optional[SignalConsumerConfig] = None,
    ):
        """Initialize signal consumer.

        Args:
            binance_client: Binance API client
            portfolio_manager: Portfolio tracker
            redis_client: Redis client for signal stream
            execution_config: ExecutionEngine configuration
            risk_config: RiskManager configuration
            consumer_config: SignalConsumer configuration
        """
        self.binance_client = binance_client
        self.portfolio_manager = portfolio_manager
        self.redis_client = redis_client

        self.execution_config = execution_config or ExecutionConfig()
        self.risk_config = risk_config or RiskConfig()
        self.consumer_config = consumer_config or SignalConsumerConfig()

        # Initialize execution and risk components
        self.risk_manager = RiskManager(config=self.risk_config)
        self.execution_engine = ExecutionEngine(
            binance_client=binance_client,
            risk_manager=self.risk_manager,
            config=self.execution_config,
            portfolio_manager=portfolio_manager,
        )

        # State tracking
        self.running = False
        self.signals_processed = 0
        self.orders_executed = 0
        self.orders_failed = 0

        logger.info(
            f"SignalConsumer initialized: stream={self.consumer_config.redis_stream_key}, "
            f"group={self.consumer_config.consumer_group}"
        )

    async def start(self) -> None:
        """Start consuming signals from Redis Stream.

        Creates consumer group if needed and begins listening for signals.
        """
        self.running = True
        logger.info("SignalConsumer starting...")

        try:
            # Create consumer group if it doesn't exist
            await self._ensure_consumer_group()

            # Main consumption loop
            while self.running:
                try:
                    await self._consume_batch()
                except asyncio.CancelledError:
                    logger.info("SignalConsumer received cancel signal")
                    break
                except Exception as e:
                    logger.error(
                        f"Error in signal consumption loop: {e}", exc_info=True
                    )
                    await asyncio.sleep(5)  # Backoff on error

        except Exception as e:
            logger.error(f"Fatal error in SignalConsumer: {e}", exc_info=True)
        finally:
            await self.stop()

    async def stop(self) -> None:
        """Stop consuming signals and clean up resources."""
        logger.info(
            f"SignalConsumer stopping (processed={self.signals_processed}, "
            f"executed={self.orders_executed}, failed={self.orders_failed})"
        )
        self.running = False

    async def _ensure_consumer_group(self) -> None:
        """Create consumer group if it doesn't exist."""
        try:
            # Try to create the consumer group
            # If it already exists, Redis will return an error, which we ignore
            await self.redis_client.client.xgroup_create(
                self.consumer_config.redis_stream_key,
                self.consumer_config.consumer_group,
                id="$",  # Start reading new messages
                mkstream=True,
            )
            logger.info(
                f"Created consumer group: {self.consumer_config.consumer_group}"
            )
        except Exception as e:
            if "BUSYGROUP" in str(e):
                logger.debug(
                    f"Consumer group already exists: {self.consumer_config.consumer_group}"
                )
            else:
                logger.warning(f"Could not create consumer group: {e}")

    async def _consume_batch(self) -> None:
        """Read and process a batch of signals from Redis Stream."""
        try:
            # Read pending messages first (in case of previous crashes)
            pending = await self.redis_client.client.xreadgroup(
                self.consumer_config.consumer_group,
                self.consumer_config.consumer_name,
                {self.consumer_config.redis_stream_key: ">"},  # New messages only
                count=self.consumer_config.poll_batch_size,
                block=self.consumer_config.read_timeout_ms,
            )

            if not pending:
                logger.debug("No new signals in stream")
                return

            # Process signals
            for stream_key, messages in pending:
                for message_id, message_data in messages:
                    try:
                        await self._process_signal(message_id, message_data)
                    except Exception as e:
                        logger.error(
                            f"Error processing signal {message_id}: {e}", exc_info=True
                        )
                        # Acknowledge even on error to prevent infinite loops
                        await self._acknowledge_signal(message_id)

        except Exception as e:
            logger.error(f"Error in batch consumption: {e}", exc_info=True)

    async def _process_signal(self, message_id: bytes, message_data: Dict) -> None:
        """Process a single signal and execute order if appropriate.

        Args:
            message_id: Redis message ID (for acknowledgment)
            message_data: Signal data from Redis Stream
        """
        try:
            # Parse signal data (synchronous operation)
            signal = self._parse_signal(message_data)
            if not signal:
                logger.warning(f"Could not parse signal from {message_data}")
                return

            logger.info(
                f"Processing signal: {signal.signal} for {signal.pair} "
                f"(confidence={signal.confidence:.2f})"
            )

            # Validate signal via risk manager
            validation_result = self.risk_manager.validate_signal(signal)

            if not validation_result.approved:
                logger.warning(
                    f"Signal rejected by risk manager: {validation_result.reason}"
                )
                self.orders_failed += 1
                signal_consumer_orders_failed.labels(
                    consumer_name=self.consumer_config.consumer_name,
                    reason="risk_rejected",
                ).inc()
                await self._acknowledge_signal(message_id)
                return

            # Check if trading is enabled
            if not self.consumer_config.enable_trading:
                logger.info(
                    f"Trading disabled; would execute {signal.signal} for {signal.pair}"
                )
                await self._acknowledge_signal(message_id)
                return

            # Execute order
            quantity = await self._calculate_quantity(signal.pair[0])
            if quantity is None:
                logger.error(
                    f"Failed to calculate quantity for {signal.pair[0]}, skipping order"
                )
                self.orders_failed += 1
                signal_consumer_orders_failed.labels(
                    consumer_name=self.consumer_config.consumer_name,
                    reason="quantity_calculation_failed",
                ).inc()
                await self._acknowledge_signal(message_id)
                return

            order_obj = Order(
                symbol=signal.pair[0],  # Use first symbol of pair for simplicity
                side=self._signal_to_side(signal.signal),
                amount=quantity,
                order_type="market",
                correlation_id=f"signal_{signal.signal}_{signal.pair[0]}_{int(signal.timestamp.timestamp()) if hasattr(signal.timestamp, 'timestamp') else signal.timestamp}",
            )
            result = await self.execution_engine.place_order(order_obj)

            if result and result.success:
                logger.info(f"Order executed: {result.order_id} for {signal.pair}")
                self.orders_executed += 1
                signal_consumer_orders_executed.labels(
                    consumer_name=self.consumer_config.consumer_name,
                    symbol=signal.pair[0],
                ).inc()
                # Trade is automatically recorded by ExecutionEngine.place_order()
                # Metrics are also recorded by ExecutionEngine
            else:
                logger.warning(f"Order failed or not filled: {result}")
                self.orders_failed += 1
                signal_consumer_orders_failed.labels(
                    consumer_name=self.consumer_config.consumer_name,
                    reason="execution_failed",
                ).inc()
                # Metrics are recorded by ExecutionEngine

        except Exception as e:
            logger.error(f"Error processing signal {message_id}: {e}", exc_info=True)
            self.orders_failed += 1
            signal_consumer_orders_failed.labels(
                consumer_name=self.consumer_config.consumer_name,
                reason="exception",
            ).inc()
            # Exception metrics are recorded by ExecutionEngine if order was placed
        finally:
            # Always acknowledge the message to prevent reprocessing
            await self._acknowledge_signal(message_id)
            self.signals_processed += 1
            signal_consumer_signals_processed.labels(
                consumer_name=self.consumer_config.consumer_name
            ).inc()

    async def _acknowledge_signal(
        self, message_id: bytes, max_retries: int = 3
    ) -> None:
        """Acknowledge a Redis Stream message with retry logic.

        Args:
            message_id: Redis message ID to acknowledge
            max_retries: Maximum number of retry attempts
        """
        for attempt in range(max_retries):
            try:
                await self.redis_client.client.xack(
                    self.consumer_config.redis_stream_key,
                    self.consumer_config.consumer_group,
                    message_id,
                )
                return
            except Exception as e:
                logger.error(
                    f"Failed to acknowledge message {message_id} "
                    f"(attempt {attempt + 1}/{max_retries}): {e}"
                )
                signal_consumer_ack_failures.labels(
                    consumer_name=self.consumer_config.consumer_name
                ).inc()
                if attempt < max_retries - 1:
                    await asyncio.sleep(0.1 * (attempt + 1))  # Exponential backoff

    def _parse_signal(self, message_data: Dict) -> Optional[StrategySignal]:
        """Parse signal from Redis message data.

        Args:
            message_data: Raw message data from Redis

        Returns:
            Parsed signal dict or None if parsing fails
        """
        try:
            # Convert bytes to strings if needed (optimized with dict comprehension)
            parsed = {
                k.decode() if isinstance(k, bytes) else k: (
                    v.decode() if isinstance(v, bytes) else v
                )
                for k, v in message_data.items()
            }

            # Parse signal type
            signal_type_str = parsed.get("signal")
            try:
                signal_type = SignalType[signal_type_str]
            except (KeyError, AttributeError):
                logger.error(f"Invalid signal type: {signal_type_str}")
                return None

            # Parse pair
            pair_str = parsed.get("pair", "").split("/")
            if len(pair_str) != 2:
                logger.error(f"Invalid pair format: {parsed.get('pair')}")
                return None
            return StrategySignal(
                signal=signal_type,
                pair=tuple(pair_str),
                z_score=float(parsed.get("z_score", 0)),
                correlation=float(parsed.get("correlation", 0)),
                confidence=float(parsed.get("confidence", 0)),
                timestamp=parsed.get("timestamp"),
                metadata=self._parse_metadata(parsed.get("metadata")),
            )
        except Exception as e:
            logger.error(f"Error parsing signal: {e}")
            return None

    def _parse_metadata(self, metadata_str: Optional[str]) -> Dict:
        """Parse metadata from string representation.

        Args:
            metadata_str: Metadata as string (dict repr or JSON)

        Returns:
            Parsed metadata dict or empty dict on error
        """
        if not metadata_str:
            return {}
        try:
            # Try JSON first
            return json.loads(metadata_str)
        except json.JSONDecodeError:
            # Use ast.literal_eval for safe evaluation (no code execution)
            try:
                return ast.literal_eval(metadata_str)
            except (ValueError, SyntaxError):
                logger.warning(f"Could not parse metadata: {metadata_str}")
                return {}

    def _signal_to_side(self, signal_type: SignalType) -> str:
        """Convert signal type to order side.

        Args:
            signal_type: Trading signal type

        Returns:
            Order side: "BUY" or "SELL"
        """
        if signal_type == SignalType.BUY:
            return "BUY"
        elif signal_type == SignalType.SELL:
            return "SELL"
        else:
            raise ValueError(f"Invalid signal type for order: {signal_type}")

    async def _calculate_quantity(self, symbol: str) -> Optional[float]:
        """Calculate order quantity based on current market price.

        Fetches current ticker price from Binance and calculates quantity
        based on configured position size in USD.

        Args:
            symbol: Trading symbol (e.g., 'BTCUSDT')

        Returns:
            Order quantity in base asset, or None if price fetch fails
        """
        try:
            # Fetch current ticker price
            ticker_response = await self.binance_client.fetch_ticker(symbol)

            if not ticker_response.success or not ticker_response.data:
                logger.error(
                    f"Failed to fetch ticker for {symbol}: {ticker_response.error}"
                )
                return None

            # Extract last price from ticker data
            # binance-connector returns dict with 'lastPrice' key
            last_price = float(ticker_response.data.get("lastPrice", 0))

            if last_price <= 0:
                logger.error(f"Invalid price for {symbol}: {last_price}")
                return None

            # Calculate quantity: position_size_usd / current_price
            quantity = self.consumer_config.position_size_usd / last_price

            logger.debug(
                f"Calculated quantity for {symbol}: "
                f"${self.consumer_config.position_size_usd} / ${last_price:.2f} = {quantity:.8f}"
            )

            return quantity

        except Exception as e:
            logger.error(f"Error calculating quantity for {symbol}: {e}", exc_info=True)
            return None

    def get_metrics(self) -> Dict:
        """Get consumer metrics and statistics.

        Returns:
            Dict with processing statistics
        """
        return {
            "consumer_name": self.consumer_config.consumer_name,
            "running": self.running,
            "signals_processed": self.signals_processed,
            "orders_executed": self.orders_executed,
            "orders_failed": self.orders_failed,
            "success_rate": (
                self.orders_executed / self.signals_processed
                if self.signals_processed > 0
                else 0.0
            ),
        }
