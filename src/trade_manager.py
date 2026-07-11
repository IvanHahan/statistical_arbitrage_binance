import asyncio
import json
import re
import time
from typing import Any, Dict, List, Literal, Optional

from loguru import logger
from pydantic import BaseModel

from src.domain import ExecutionResult, Position, Signal, TradeLeg
from src.execution import BaseExecutionEngine
from src.position_manager import BasePositionManager
from src.streams.consumer import BaseConsumer
from src.streams.listeners import TradeSignalListener
from src.streams.publisher import BasePublisher
from src.services.event_bus import EventType, get_bus
from src.utils.alerts import publish_alert

TELEGRAM_MAX_MESSAGE_LENGTH = 4096


def _invert_leg_side(side: str) -> Literal["BUY", "SELL"]:
    """Invert a position leg side to the close order side.

    LONG  -> SELL
    SHORT -> BUY
    """
    if side == "LONG":
        return "SELL"
    return "BUY"


_ERROR_CODE_PATTERN = re.compile(r"code=(-?\d+)")
_BARE_CODE_PATTERN = re.compile(r"^\s*(-?\d+)\s*$")


def _extract_error_code(error: Optional[str]) -> Optional[str]:
    """Extract a numeric Binance error code from an exception string.

    Recognises ``code=-NNNN`` tokens (as emitted by python-binance's
    ``APIError(code=-2019)``) and bare numeric strings like ``"-2019"``.

    Args:
        error: Raw exception string from an ``ExecutionResult.error`` field.

    Returns:
        The matched code as a string (e.g. ``"-2019"``) or ``None`` when the
        input is falsy or no code can be parsed.
    """
    if not error:
        return None
    match = _ERROR_CODE_PATTERN.search(error)
    if match:
        return match.group(1)
    bare = _BARE_CODE_PATTERN.match(error)
    if bare:
        return bare.group(1)
    return None


class CloseFailureRecord:
    """Tracks repeated close failures for a single position."""

    def __init__(self) -> None:
        self.count = 0
        self.last_failure_time = 0.0


class TradeManagerConfig(BaseModel):
    """Configuration for TradeManager.

    Attributes:
        max_positions: Maximum number of active positions allowed
    """

    position_budget_usd: float = 1000.0  # Default USD budget per position
    max_positions: int = 1  # Max concurrent open positions
    max_close_failures: int = 1  # Close attempts before cooldown
    close_failure_cooldown_sec: float = 900.0  # Cooldown after a close failure
    # Paper trading settings


TRADE_MANAGER_STREAM = "trade_on_demand"
TRADES_STREAM = "executed_trades"
POSITIONS_OPENED_STREAM = "positions:opened"
POSITIONS_CLOSED_STREAM = "positions:closed"
SYMBOLS_UNTRADEABLE_STREAM = "symbols:untradeable"
TRADING_LOCK_STREAM = "trading:lock"
TRADING_UNLOCK_STREAM = "trading:unlock"

# Safety net: stale strategy locks are auto-released after this many seconds.
MAX_LOCK_DURATION_SEC = 60.0


class TradeManager(TradeSignalListener):
    """Trade manager that integrates with execution engine and position manager."""

    def __init__(
        self,
        config: TradeManagerConfig,
        consumer: BaseConsumer,
        publisher: BasePublisher,
        position_manager: BasePositionManager,
        execution_engine: BaseExecutionEngine,
    ):
        """Initialize trade manager.

        Args:
            execution_engine: Execution engine instance
            position_manager: Position manager instance
        """
        self.config = config
        self.total_trades = 0
        self.execution_engine = execution_engine
        self.position_manager = position_manager
        self.consumer = consumer
        self.publisher = publisher
        self._close_failures: Dict[str, CloseFailureRecord] = {}
        self._locked_strategies: Dict[str, float] = {}

    def register_strategies(self, strategies: List[str]) -> None:
        """Register strategy streams to listen for signals.

        Args:
            strategies: List of strategy stream names
        """
        if not self.consumer:
            logger.error("Consumer not configured; cannot register strategies.")
            return

        def _parser(data: Any) -> Signal:
            return Signal(**json.loads(data["data"]))

        for strategy in strategies:
            self.consumer.register_callback(
                f"signals:{strategy}", self.on_trade_signal, parser=_parser
            )
            logger.info(f"Registered strategy stream: {strategy}")

        self._register_trading_lock_callbacks()

    async def on_trade_signal(self, signal: Signal) -> None:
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

            if signal.signal_type == "OPEN" and self._is_strategy_locked(
                signal.strategy
            ):
                logger.warning(
                    f"Strategy {signal.strategy} is trading-locked. "
                    f"Skipping OPEN signal {signal.id}."
                )
                return

            if signal.signal_type in ("CLOSE", "FORCE_CLOSE"):
                position = next(
                    (pos for pos in active_positions if pos.id == signal.id), None
                )
                if not position:
                    logger.warning(
                        "Position "
                        f"{signal.id} not found for "
                        f"{signal.signal_type} signal. Skipping."
                    )
                    return

                # Check cooldown for repeated close failures.
                # This is per-position: a failure for position A does not
                # block position B, OPEN signals, or any other stream event.
                failure_record = self._close_failures.get(signal.id)
                if failure_record:
                    time_since_last = time.time() - failure_record.last_failure_time
                    if (
                        failure_record.count >= self.config.max_close_failures
                        and time_since_last < self.config.close_failure_cooldown_sec
                    ):
                        cool_down_remaining = (
                            self.config.close_failure_cooldown_sec - time_since_last
                        )
                        logger.warning(
                            "Position "
                            f"{signal.id} close has failed "
                            f"{failure_record.count} times. "
                            "Cooling down for "
                            f"{cool_down_remaining:.0f}s. "
                            "Skipping "
                            f"{signal.signal_type} signal."
                        )
                        return

            # Execute the signal
            result = await self.execute(signal)

            # Track close failures to prevent death loops
            if signal.signal_type in ("CLOSE", "FORCE_CLOSE"):
                if result.success:
                    self._close_failures.pop(signal.id, None)
                else:
                    record = self._close_failures.setdefault(
                        signal.id, CloseFailureRecord()
                    )
                    record.count += 1
                    record.last_failure_time = time.time()
                    logger.warning(
                        f"Position {signal.id} close attempt {record.count} failed. "
                        f"Will skip after {self.config.max_close_failures} failures."
                    )

            if not result.success:
                await self._notify_execution_failure(signal, result)
                if signal.signal_type == "OPEN":
                    failed_symbols = result.failed_symbols or [
                        leg.symbol for leg in signal.legs
                    ]
                    await self.publisher.publish(
                        SYMBOLS_UNTRADEABLE_STREAM,
                        {"data": json.dumps({"symbols": failed_symbols})},
                    )

            # Annotate partial close in metadata so it persists through
            # close_position and renders in the Telegram UI
            if (
                signal.signal_type in ("CLOSE", "FORCE_CLOSE")
                and result.success
                and result.error
            ):
                signal.metadata["partial_close"] = True

            # Sync position if position_manager is available
            position = await self.sync_position(signal, result)
            if position:
                position.metadata = signal.metadata
                await get_bus().publish(
                    EventType.EXECUTED_TRADE,
                    {"data": position.model_dump_json()},
                )

                # Notify operator about partial close
                if signal.signal_type in ("CLOSE", "FORCE_CLOSE") and result.error:
                    await self._notify_partial_close(signal, result, position)

        except Exception as e:
            logger.error(f"Error processing signal from stream: {e}")

    def _register_trading_lock_callbacks(self) -> None:
        """Register listeners for trading lock/unlock events."""
        if not self.consumer:
            return

        from typing import cast

        def _parse_lock_event(data: Any) -> dict:
            return cast(dict, json.loads(data["data"]))

        self.consumer.register_callback(
            TRADING_LOCK_STREAM, self._on_trading_lock, parser=_parse_lock_event
        )
        self.consumer.register_callback(
            TRADING_UNLOCK_STREAM, self._on_trading_unlock, parser=_parse_lock_event
        )
        logger.info("Registered trading lock/unlock streams")

    async def _on_trading_lock(self, event: dict) -> None:
        """Activate the trading lock for a strategy."""
        strategy = event.get("strategy")
        if not strategy or not isinstance(strategy, str):
            logger.warning(f"Ignoring malformed trading:lock event: {event}")
            return
        self._locked_strategies[strategy] = time.time()
        logger.info(f"Trading lock activated for {strategy}")

    async def _on_trading_unlock(self, event: dict) -> None:
        """Release the trading lock for a strategy."""
        strategy = event.get("strategy")
        if not strategy or not isinstance(strategy, str):
            logger.warning(f"Ignoring malformed trading:unlock event: {event}")
            return
        if strategy in self._locked_strategies:
            del self._locked_strategies[strategy]
            logger.info(f"Trading lock released for {strategy}")

    def _is_strategy_locked(self, strategy: str) -> bool:
        """Return True if a strategy is currently trading-locked.

        Stale locks (older than ``MAX_LOCK_DURATION_SEC``) are
        auto-released as a safety net against a lost unlock event.
        """
        lock_time = self._locked_strategies.get(strategy)
        if lock_time is None:
            return False
        if time.time() - lock_time > MAX_LOCK_DURATION_SEC:
            del self._locked_strategies[strategy]
            logger.warning(
                f"Stale trading lock for {strategy} auto-released after "
                f"{MAX_LOCK_DURATION_SEC}s"
            )
            return False
        return True

    def start_listening(self) -> None:
        """Start listening for signals from Redis stream.

        Args:
            stream: Redis stream name to consume from (default: signals:pairsstrategy)
        """
        if not self.consumer:
            logger.error("Consumer not configured; cannot start listening.")
            return

        logger.info("TradeManager starting to listen for signals")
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

    async def sync_position(
        self, signal: Signal, execution_result: ExecutionResult
    ) -> Optional[Position]:
        """Sync position to database after successful execution.

        Also publishes lifecycle events to ``positions:opened`` and
        ``positions:closed`` so that strategies can react to position
        transitions without polling.

        Args:
            signal: Signal that was executed
            execution_result: Result of the execution
        """
        if not self.position_manager:
            logger.warning("PositionManager not provided; skipping position sync.")
            return

        position: Optional[Position] = None
        if execution_result.success:
            if signal.signal_type == "OPEN":
                position = await self.position_manager.create_position(
                    signal, execution_result
                )
                if position is None:
                    logger.error(
                        f"create_position refused to persist signal "
                        f"{signal.id} (likely entry_price=0 on one or more "
                        f"legs). Position will not be tracked; manual review "
                        f"required."
                    )
                    return
                payload = {"data": position.model_dump_json()}
                # Strategy-specific lifecycle event
                await self.publisher.publish(
                    f"{POSITIONS_OPENED_STREAM}:{position.strategy_type}", payload
                )
                # Generic lifecycle event for downstream consumers
                await self.publisher.publish(POSITIONS_OPENED_STREAM, payload)
            elif signal.signal_type in ("CLOSE", "FORCE_CLOSE"):
                exit_prices = {
                    o.client_order_id: o.avg_price for o in execution_result.orders
                }
                expected_exit_prices = {
                    o.client_order_id: l.price
                    for o, l in zip(execution_result.orders, signal.legs)
                    if l.price is not None
                }

                # close_position calculates and persists final PnL atomically
                close_metadata = {}
                if execution_result.error:
                    close_metadata["partial_close"] = True
                position = await self.position_manager.close_position(
                    signal.id,
                    exit_prices=exit_prices,
                    expected_exit_prices=expected_exit_prices,
                    metadata=close_metadata or None,
                )
                if position is None:
                    logger.error(
                        f"close_position returned None for signal "
                        f"{signal.id} (CLOSE/FORCE_CLOSE). Position not "
                        f"published to lifecycle streams."
                    )
                    return
                self.total_trades += 1
                payload = {"data": position.model_dump_json()}
                # Strategy-specific lifecycle event
                await self.publisher.publish(
                    f"{POSITIONS_CLOSED_STREAM}:{position.strategy_type}", payload
                )
                # Generic lifecycle event for downstream consumers
                await self.publisher.publish(POSITIONS_CLOSED_STREAM, payload)
            if position is not None:
                logger.info(f"Synchronized position {position.id} to database.")
            return position
        else:
            logger.info("Execution failed; no position to sync.")

    async def execute(self, signal: Signal) -> ExecutionResult:
        try:
            # The strategy that emits the signal owns the notional via
            # signal.metadata["position_budget_usd"]. If unset, fall
            # back to the TradeManagerConfig default.
            if "position_budget_usd" not in signal.metadata:
                signal.metadata["position_budget_usd"] = self.config.position_budget_usd
            notional = signal.metadata["position_budget_usd"]

            # Uniform sizing contract: each leg carries a ``ratio``
            # (budget fraction; all ratios should sum to 1). The
            # TradeManager normalizes as a safety net so a strategy
            # that forgets to normalize still gets a correct split.
            total_ratio = sum(leg.ratio for leg in signal.legs)
            for leg in signal.legs:
                if total_ratio > 0:
                    leg_budget = (leg.ratio / total_ratio) * notional
                else:
                    leg_budget = notional / len(signal.legs)

                if leg.quantity or leg.price:
                    quantity = leg.quantity or leg_budget / leg.price
                    leg.quantity = quantity
                else:
                    leg.quote_qty = leg_budget
            return await self.execution_engine.execute(signal)

        except Exception as e:
            logger.error(f"Error executing signal {signal.id}: {e}")
            raise

    async def open_position(self, symbol: str, direction: str = "LONG") -> Signal:
        side = "BUY" if direction == "LONG" else "SELL"
        signal = Signal(
            strategy="manual",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol=symbol,
                    side=side,
                    quantity=1,  # todo: implement quote qty
                )
            ],
            confidence=1.0,
            metadata={"reason": "Manual open_position"},
        )
        await self.publisher.publish(
            TRADE_MANAGER_STREAM, {"data": signal.model_dump_json()}
        )
        return signal

    async def close_position(self, position_id: str) -> None:
        position = await self.position_manager.get_position_by_id(position_id)
        if not position:
            logger.warning(f"Position {position_id} not found among active positions.")
            return

        signal = Signal(
            id=position.id,
            strategy=position.strategy_type,
            signal_type="FORCE_CLOSE",
            legs=[
                TradeLeg(
                    id=leg.id,
                    symbol=leg.symbol,
                    side=_invert_leg_side(leg.side),
                    price=leg.current_price or leg.entry_price,
                    quantity=leg.quantity,
                )
                for leg in position.legs
            ],
            confidence=1.0,
            metadata={"reason": "Manual close_position"},
        )
        await self.publisher.publish(
            TRADE_MANAGER_STREAM, {"data": signal.model_dump_json()}
        )
        logger.info(f"Published FORCE_CLOSE signal for position {position.id}.")

    async def close_profitable_positions(self) -> int:
        """Close all positions with positive unrealized PnL.

        Returns:
            Number of positions queued for closing.
        """
        active_positions = await self.position_manager.get_all_active_positions()
        profitable_positions = [
            pos for pos in active_positions if pos.total_unrealized_pnl > 0
        ]
        logger.info(
            f"Closing {len(profitable_positions)} profitable positions "
            f"out of {len(active_positions)} total active."
        )

        for position in profitable_positions:
            await self.close_position(position.id)

        return len(profitable_positions)

    async def close_all_positions(self) -> None:
        active_positions = await self.position_manager.get_all_active_positions()
        logger.info(f"Closing {len(active_positions)} active positions.")

        for position in active_positions:
            await self.close_position(position.id)

        while await self.position_manager.has_active_positions():
            await asyncio.sleep(3)  # Allow some time for signals to be processed

    async def _notify_execution_failure(
        self, signal: Signal, result: ExecutionResult
    ) -> None:
        """Send a Telegram alert when position open/close execution fails.

        Notification is intentionally best-effort: any failure in the
        Telegram transport is swallowed so it cannot break the trade loop.
        """
        if signal.signal_type == "OPEN":
            action = "Open"
        elif signal.signal_type in ("CLOSE", "FORCE_CLOSE"):
            action = "Close"
        else:
            action = signal.signal_type.title()

        symbols = ", ".join(leg.symbol for leg in signal.legs)
        error = result.error or "Unknown error"
        code = _extract_error_code(result.error)
        code_suffix = f" [code={code}]" if code else ""
        legs_count = len(signal.legs)
        failure_count = self._close_failures.get(signal.id)
        failure_count_str = (
            f"\nFailure #{failure_count.count}/{self.config.max_close_failures}"
            if failure_count and signal.signal_type in ("CLOSE", "FORCE_CLOSE")
            else ""
        )

        msg = (
            f"❌ Position {action} Failed\n\n"
            f"Strategy: {signal.strategy}\n"
            f"Symbols ({legs_count}): {symbols}\n"
            f"Signal ID: {signal.id}\n"
            f"Error: {error}{code_suffix}"
            f"{failure_count_str}"
        )

        if len(msg) > TELEGRAM_MAX_MESSAGE_LENGTH:
            msg = msg[: TELEGRAM_MAX_MESSAGE_LENGTH - 1] + "…"

        await publish_alert(msg, level="error")

    async def _notify_partial_close(
        self, signal: Signal, result: ExecutionResult, position: Position
    ) -> None:
        """Send a warning-level alert when a position was only partially closed.

        Fires when a CLOSE/FORCE_CLOSE signal partially fills (some legs
        succeed, some fail).  The position is already marked CLOSED in the
        DB with whatever legs did fill; the operator needs to know that
        the residual position may still be open on the exchange.
        """
        filled = len(result.orders)
        total = len(signal.legs)
        symbols = ", ".join(leg.symbol for leg in signal.legs)
        error = result.error or "Unknown error"

        msg = (
            f"⚠️ Position Partially Closed\n\n"
            f"Strategy: {signal.strategy}\n"
            f"Symbols: {symbols}\n"
            f"Filled: {filled}/{total} legs\n"
            f"Realized PnL: {position.total_realized_pnl:.2f}\n"
            f"Signal ID: {signal.id}\n"
            f"Error: {error}"
        )

        if len(msg) > TELEGRAM_MAX_MESSAGE_LENGTH:
            msg = msg[: TELEGRAM_MAX_MESSAGE_LENGTH - 1] + "…"

        await publish_alert(msg, level="warning")


_trade_manager: Optional[TradeManager] = None


def get_trade_manager() -> Optional[TradeManager]:
    """Get singleton TradeManager instance."""
    return _trade_manager


def init_trade_manager(
    config: TradeManagerConfig,
    consumer: BaseConsumer,
    publisher: BasePublisher,
    position_manager: BasePositionManager,
    execution_engine: BaseExecutionEngine,
) -> TradeManager:
    """Initialize singleton TradeManager instance.

    Args:
        config: TradeManager configuration
        consumer: Stream consumer instance
        position_manager: Position manager instance
        execution_engine: Execution engine instance

    Returns:
        Initialized TradeManager instance
    """
    global _trade_manager
    if _trade_manager is None:
        _trade_manager = TradeManager(
            config=config,
            consumer=consumer,
            position_manager=position_manager,
            publisher=publisher,
            execution_engine=execution_engine,
        )
    assert _trade_manager is not None
    return _trade_manager
