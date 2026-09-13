"""Signal execution and position sync as a long-lived :class:`Service`."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Dict, Literal, Optional

from loguru import logger
from pydantic import BaseModel

from src.data_operations.pnl import calculate_leg_pnl
from src.data_operations.positions import PositionCRUD
from src.domain import ExecutionResult, Position, PositionLeg, Signal, TradeLeg
from src.execution import BaseExecutionEngine
from src.services.event_bus import EventType
from src.services.event_bus.in_memory import Listener
from src.services.event_bus.service import RedisEventBusService
from src.services.service import Service
from src.services.event_bus.payloads import parse_signal
from src.utils.alerts import publish_alert

SERVICE_ID = "trading"

TELEGRAM_MAX_MESSAGE_LENGTH = 4096

# Legacy stream-key aliases kept for tests and scripts.
TRADE_MANAGER_STREAM = EventType.TRADE_ON_DEMAND
TRADES_STREAM = "executed_trades"
POSITIONS_OPENED_STREAM = EventType.POSITION_OPENED
POSITIONS_CLOSED_STREAM = EventType.POSITION_CLOSED
SYMBOLS_UNTRADEABLE_STREAM = EventType.SYMBOLS_UNTRADEABLE
TRADING_LOCK_STREAM = EventType.TRADING_LOCK
TRADING_UNLOCK_STREAM = EventType.TRADING_UNLOCK

MAX_LOCK_DURATION_SEC = 60.0


def _invert_leg_side(side: str) -> Literal["BUY", "SELL"]:
    """Invert a position leg side to the close order side."""
    if side == "LONG":
        return "SELL"
    return "BUY"


_ERROR_CODE_PATTERN = re.compile(r"code=(-?\d+)")
_BARE_CODE_PATTERN = re.compile(r"^\s*(-?\d+)\s*$")


def _extract_error_code(error: Optional[str]) -> Optional[str]:
    """Extract a numeric Binance error code from an exception string."""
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
    """Configuration for :class:`TradingService`."""

    position_budget_usd: float = 1000.0
    max_positions: int = 1
    max_close_failures: int = 1
    close_failure_cooldown_sec: float = 900.0
    # Used by the create/close PnL computation (owned by TradingService).
    commission_rate: float = 0.0005


class TradingService(Service):
    """Executes strategy signals and syncs positions via :class:`PositionCRUD`."""

    def __init__(
        self,
        config: TradeManagerConfig,
        event_bus_service: RedisEventBusService,
        position_crud: PositionCRUD,
        execution_engine: BaseExecutionEngine,
    ) -> None:
        super().__init__(service_id=SERVICE_ID, name="Trading")
        self.depends_on(event_bus_service)
        self.config = config
        self.total_trades = 0
        self.execution_engine = execution_engine
        self.position_crud = position_crud
        self._event_bus_service = event_bus_service
        self._listeners: list[Listener] = []
        self._close_failures: Dict[str, CloseFailureRecord] = {}
        self._locked_strategies: Dict[str, float] = {}

    async def should_start(self) -> bool:
        return True

    async def on_start(self) -> None:
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.TRADE_SIGNAL,
                self._on_trade_signal_event,
            )
        )
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.TRADE_ON_DEMAND,
                self._on_trade_signal_event,
            )
        )
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.TRADING_LOCK,
                self._on_trading_lock,
            )
        )
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.TRADING_UNLOCK,
                self._on_trading_unlock,
            )
        )
        self._mark_running()

    async def on_stop(self) -> None:
        for listener in list(self._listeners):
            self._event_bus_service.remove_listener(listener)
        self._listeners.clear()

    async def _on_trade_signal_event(self, payload: dict) -> None:
        await self.on_trade_signal(parse_signal(payload))

    async def on_trade_signal(self, signal: Signal) -> None:
        """Process an incoming trade signal."""
        try:
            logger.info(
                f"Received signal {signal.id} from stream: "
                f"type={signal.signal_type}, legs={len(signal.legs)}"
            )
            active_positions = await self.position_crud.get_all_active_positions()
            existing_position: Optional[Position] = None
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
                existing_position = next(
                    (pos for pos in active_positions if pos.id == signal.id), None
                )
                if not existing_position:
                    logger.warning(
                        "Position "
                        f"{signal.id} not found for "
                        f"{signal.signal_type} signal. Skipping."
                    )
                    return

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

            result = await self.execute(signal)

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
                    await self._event_bus_service.publish(
                        EventType.SYMBOLS_UNTRADEABLE,
                        {"symbols": failed_symbols},
                    )

            if (
                signal.signal_type in ("CLOSE", "FORCE_CLOSE")
                and result.success
                and result.error
            ):
                signal.metadata["partial_close"] = True

            position = await self.sync_position(
                signal, result, existing_position=existing_position
            )
            if position:
                # OPEN: signal metadata is the source of truth (includes budget).
                # CLOSE: keep persisted open-time metadata; only layer close flags
                # (reason, partial_close) — never replace the whole dict.
                if signal.signal_type == "OPEN":
                    position.metadata = signal.metadata
                else:
                    merged = dict(position.metadata or {})
                    for key, value in (signal.metadata or {}).items():
                        if key == "position_budget_usd":
                            continue
                        merged[key] = value
                    position.metadata = merged
                await self._event_bus_service.publish(
                    EventType.EXECUTED_TRADE,
                    {"data": position.model_dump_json()},
                )

                if signal.signal_type in ("CLOSE", "FORCE_CLOSE") and result.error:
                    await self._notify_partial_close(signal, result, position)

        except Exception as e:
            logger.error(f"Error processing signal from stream: {e}")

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
        """Return True if a strategy is currently trading-locked."""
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

    async def sync_position(
        self,
        signal: Signal,
        execution_result: ExecutionResult,
        existing_position: Optional[Position] = None,
    ) -> Optional[Position]:
        """Sync position to the store after successful execution."""
        if not self.position_crud:
            logger.warning("PositionCRUD not provided; skipping position sync.")
            return None

        position: Optional[Position] = None
        if execution_result.success:
            if signal.signal_type == "OPEN":
                position = await self._persist_open_position(signal, execution_result)
                if position is None:
                    logger.error(
                        f"_persist_open_position refused to persist signal "
                        f"{signal.id} (likely entry_price=0 on one or more "
                        f"legs). Position will not be tracked; manual review "
                        f"required."
                    )
                    return None
                payload = {
                    "data": position.model_dump_json(),
                    "strategy_type": position.strategy_type,
                }
                await self._event_bus_service.publish(
                    EventType.POSITION_OPENED, payload
                )
            elif signal.signal_type in ("CLOSE", "FORCE_CLOSE"):
                exit_prices = {
                    o.client_order_id: o.avg_price for o in execution_result.orders
                }
                expected_exit_prices = {
                    o.client_order_id: l.price
                    for o, l in zip(execution_result.orders, signal.legs)
                    if l.price is not None
                }

                close_metadata = dict(signal.metadata or {})
                # Open-time budget must survive close; close signals must not
                # rewrite it (even if a default was accidentally injected).
                close_metadata.pop("position_budget_usd", None)
                if execution_result.error:
                    close_metadata["partial_close"] = True
                position = await self._persist_close_position(
                    existing_position,
                    exit_prices=exit_prices,
                    expected_exit_prices=expected_exit_prices,
                    metadata=close_metadata or None,
                )
                if position is None:
                    logger.error(
                        f"_persist_close_position returned None for signal "
                        f"{signal.id} (CLOSE/FORCE_CLOSE). Position not "
                        f"published to lifecycle streams."
                    )
                    return None
                self.total_trades += 1
                payload = {
                    "data": position.model_dump_json(),
                    "strategy_type": position.strategy_type,
                }
                await self._event_bus_service.publish(
                    EventType.POSITION_CLOSED, payload
                )
            if position is not None:
                logger.info(f"Synchronized position {position.id} to database.")
            return position
        logger.info("Execution failed; no position to sync.")
        return None

    # ------------------------------------------------------------------
    # Position lifecycle persistence (owned by TradingService)
    # ------------------------------------------------------------------

    def _build_position_from_signal(
        self,
        signal: Signal,
        execution_result: ExecutionResult,
    ) -> Position:
        """Map a Signal + its fills into an OPEN :class:`Position`."""
        if not execution_result.success:
            raise ValueError(
                "Cannot create position from failed execution: "
                f"{execution_result.error}"
            )

        legs = []
        for leg, order in zip(signal.legs, execution_result.orders):
            legs.append(
                PositionLeg(
                    id=leg.id,
                    symbol=order.symbol,
                    side="LONG" if order.side == "BUY" else "SHORT",
                    expected_entry_price=leg.price or order.avg_price,
                    entry_price=order.avg_price,
                    quantity=order.filled_qty,
                    expected_pnl=0.0,
                )
            )

        metadata = {
            **signal.metadata,
            "total_latency_ms": execution_result.total_latency_ms,
        }

        return Position(
            id=signal.id,
            strategy_type=signal.strategy,
            status="OPEN",
            legs=legs,
            total_unrealized_pnl=sum(leg.expected_pnl for leg in legs),
            total_realized_pnl=0.0,
            total_expected_pnl=sum(leg.expected_pnl for leg in legs),
            metadata=metadata,
        )

    async def _persist_open_position(
        self,
        signal: Signal,
        execution_result: ExecutionResult,
    ) -> Optional[Position]:
        """Build a Position from the signal + fills, compute initial PnL, persist."""
        position = self._build_position_from_signal(signal, execution_result)

        corrupt_legs = [leg.symbol for leg in position.legs if leg.entry_price == 0]
        if corrupt_legs:
            logger.error(
                f"Refusing to persist position {position.id}: legs with "
                f"entry_price=0: {corrupt_legs}."
            )
            return None

        for leg in position.legs:
            calculate_leg_pnl(
                leg,
                current_price=leg.entry_price,
                commission_rate=self.config.commission_rate,
            )

        position.total_unrealized_pnl = sum(
            leg.unrealized_pnl for leg in position.legs
        )
        position.total_expected_pnl = sum(leg.expected_pnl for leg in position.legs)

        position = await self.position_crud.create(
            position_id=position.id,
            strategy_type=position.strategy_type,
            legs=position.legs,
            metadata=position.metadata,
        )
        if position is not None:
            await self.position_crud.store_pnl(position)
            logger.info(
                f"Created position {position.id} for strategy {signal.strategy} "
                f"with {len(position.legs)} legs (persisted to DB, PnL cached in Redis)"
            )
        return position

    async def _persist_close_position(
        self,
        position: Optional[Position],
        exit_prices: Optional[Dict[str, float]] = None,
        expected_exit_prices: Optional[Dict[str, float]] = None,
        status: str = "CLOSED",
        reason: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> Optional[Position]:
        """Compute realized PnL on close, persist final state, clear live PnL."""
        if position is None:
            logger.warning("Cannot close: position is None")
            return None

        if exit_prices:
            for leg in position.legs:
                exit_price = exit_prices.get(leg.id)
                expected_exit_price = (
                    expected_exit_prices.get(leg.id) if expected_exit_prices else None
                )
                if exit_price is not None:
                    calculate_leg_pnl(
                        leg,
                        current_price=exit_price,
                        exit_price=exit_price,
                        expected_exit_price=expected_exit_price,
                        commission_rate=self.config.commission_rate,
                    )
            position.total_unrealized_pnl = sum(
                leg.unrealized_pnl for leg in position.legs
            )
            position.total_realized_pnl = sum(
                leg.realized_pnl for leg in position.legs
            )
            position.total_expected_pnl = sum(
                leg.expected_pnl for leg in position.legs
            )

        leg_updates = [
            (
                leg.id,
                leg.unrealized_pnl,
                leg.realized_pnl,
                leg.expected_pnl,
                leg.current_price,
            )
            for leg in position.legs
        ]
        await self.position_crud.update_pnl(position.id, leg_updates)

        close_metadata: dict = {"reason": reason or "N/A"}
        if metadata:
            close_metadata.update(metadata)

        closed = await self.position_crud.close_position(
            position_id=position.id,
            exit_prices=exit_prices,
            expected_exit_prices=expected_exit_prices,
            status=status,
            metadata=close_metadata,
        )
        if closed is not None:
            await self.position_crud.cleanup_pnl(closed)
            logger.info(
                f"Closed position {position.id} with realized PnL: "
                f"{closed.total_realized_pnl:.4f}, "
                f"expected PnL: {closed.total_expected_pnl:.4f}. "
                f"Reason: {closed.metadata.get('reason', 'N/A')} "
                "(PnL persisted to DB)"
            )
        return closed

    async def execute(self, signal: Signal) -> ExecutionResult:
        try:
            # Budget defaults apply to OPEN only. CLOSE/FORCE_CLOSE already
            # carry filled quantities; injecting trade_manager.position_budget_usd
            # here stamps the global default into signal.metadata and later
            # overwrites the open-time budget on persist (e.g. agent $2000 → $300).
            if signal.signal_type == "OPEN":
                if "position_budget_usd" not in signal.metadata:
                    signal.metadata["position_budget_usd"] = (
                        self.config.position_budget_usd
                    )
                notional = signal.metadata["position_budget_usd"]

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
                    quantity=1,
                )
            ],
            confidence=1.0,
            metadata={"reason": "Manual open_position"},
        )
        await self._event_bus_service.publish(
            EventType.TRADE_ON_DEMAND,
            {"data": signal.model_dump_json()},
        )
        return signal

    async def close_position(self, position_id: str) -> None:
        position = await self.position_crud.get_by_id(position_id)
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
        await self._event_bus_service.publish(
            EventType.TRADE_ON_DEMAND,
            {"data": signal.model_dump_json()},
        )
        logger.info(f"Published FORCE_CLOSE signal for position {position.id}.")

    async def close_profitable_positions(self) -> int:
        """Close all positions with positive unrealized PnL."""
        active_positions = await self.position_crud.get_all_active_positions()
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
        active_positions = await self.position_crud.get_all_active_positions()
        logger.info(f"Closing {len(active_positions)} active positions.")

        for position in active_positions:
            await self.close_position(position.id)

        while await self.position_crud.has_active_positions():
            await asyncio.sleep(3)

    async def _notify_execution_failure(
        self, signal: Signal, result: ExecutionResult
    ) -> None:
        """Send a Telegram alert when position open/close execution fails."""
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
        """Send a warning-level alert when a position was only partially closed."""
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
