"""Risk Manager implementation with stop-loss monitoring.

The RiskManager monitors all open positions and emits FORCE_CLOSE signals
when risk thresholds are breached. It:
1. Consumes market data from Redis streams (same as strategies)
2. Tracks stop-loss levels for each position leg
3. Publishes FORCE_CLOSE signals to execution engine
4. Supports both fixed and trailing stop-loss modes
"""

import asyncio
import json
from dataclasses import dataclass, field
from typing import Dict, Literal, Optional, Set

from pydantic import BaseModel

from src.domain import Position, Signal, TickData, TradeLeg
from src.monitoring.metrics import (
    risk_force_close_signals,
    risk_positions_monitored,
    risk_stop_loss_triggered,
)
from src.position_manager.base import BasePositionManager
from src.streams.consumer import BaseConsumer
from src.streams.publisher import BasePublisher
from src.utils.logging import logger


class RiskManagerConfig(BaseModel):
    """Configuration for RiskManager.

    Attributes:
        stop_loss_pct: Fixed stop-loss percentage (e.g., 5.0 = 5% loss triggers close)
        trailing_stop_pct: Trailing stop percentage from highest/lowest since entry
        take_profit_pct: Take-profit percentage (e.g., 10.0 = 10% gain triggers close)
        max_position_loss_usd: Maximum loss in USD per position before force close
        sync_interval_ms: Interval between position sync checks in milliseconds
        enabled: Whether risk management is active
        stop_loss_mode: 'fixed' uses entry price, 'trailing' tracks best price
        stream_prefix: Redis stream prefix for market data
        commission_rate: Trading commission rate (applied to both entry and exit)
    """

    stop_loss_pct: float = 5.0  # 5% default stop loss
    trailing_stop_pct: Optional[float] = None  # Optional trailing stop
    take_profit_pct: Optional[float] = None  # Optional take profit percentage
    max_position_loss_usd: Optional[float] = None  # Max USD loss per position
    sync_interval_ms: int = 1000  # Sync positions every 1s
    enabled: bool = True
    stop_loss_mode: Literal["fixed", "trailing"] = "trailing"
    stream_prefix: str = "market_data"
    commission_rate: float = 0.0005  # 0.05% default commission (Binance futures)


@dataclass
class PositionRiskState:
    """Tracks risk-related state for a single position.

    Attributes:
        position_id: Position identifier
        strategy_type: Strategy that created the position
        entry_prices: Dict mapping symbol to entry price
        best_prices: Dict mapping symbol to best price since entry (for trailing stop)
        stop_loss_prices: Dict mapping symbol to stop-loss trigger price
        take_profit_prices: Dict mapping symbol to take-profit trigger price
        sides: Dict mapping symbol to position side (LONG/SHORT)
        quantities: Dict mapping symbol to position quantity
        is_closing: Whether a close signal has already been sent
    """

    position_id: str
    strategy_type: str
    entry_prices: Dict[str, float] = field(default_factory=dict)
    best_prices: Dict[str, float] = field(default_factory=dict)
    stop_loss_prices: Dict[str, float] = field(default_factory=dict)
    take_profit_prices: Dict[str, float] = field(default_factory=dict)
    sides: Dict[str, str] = field(default_factory=dict)
    quantities: Dict[str, float] = field(default_factory=dict)
    is_closing: bool = False


class RiskManager:
    """Monitors positions and emits FORCE_CLOSE signals when risk limits are hit.

    The RiskManager:
    1. Consumes market data from Redis streams via consumer
    2. Maintains risk state for all open positions
    3. Checks stop-loss conditions on each tick
    4. Publishes FORCE_CLOSE signals to execution engine

    Usage:
        risk_manager = RiskManager(config, position_manager, consumer, publisher)
        risk_manager.start_listening()
    """

    def __init__(
        self,
        config: RiskManagerConfig,
        position_manager: BasePositionManager,
        consumer: BaseConsumer,
        publisher: BasePublisher,
    ):
        """Initialize RiskManager.

        Args:
            config: RiskManagerConfig with stop-loss parameters
            position_manager: Position manager for accessing open positions
            consumer: Consumer for subscribing to market data streams
            publisher: Publisher for emitting FORCE_CLOSE signals
        """
        self.config = config
        self.position_manager = position_manager
        self.consumer = consumer
        self.publisher = publisher

        # Configure consumer parser for TickData
        self.consumer.parser = lambda data: TickData(**json.loads(data["data"]))

        # Track risk state per position
        self._position_states: Dict[str, PositionRiskState] = {}

        # Track latest prices per symbol
        self._current_prices: Dict[str, float] = {}

        # Track which symbols we're subscribed to
        self._subscribed_symbols: Set[str] = set()

        # Positions being closed (avoid duplicate signals)
        self._closing_positions: Set[str] = set()

        # Running state
        self.is_listening = False
        self._sync_task: Optional[asyncio.Task] = None

        logger.info(
            f"RiskManager initialized: stop_loss={config.stop_loss_pct}%, "
            f"mode={config.stop_loss_mode}, enabled={config.enabled}"
        )

    def start_listening(self) -> None:
        """Start listening for market data and monitoring positions."""
        if not self.config.enabled:
            logger.info("RiskManager disabled in config, not starting")
            return

        if self.is_listening:
            logger.warning("RiskManager already listening")
            return

        self.is_listening = True

        # Start the position sync task
        self._sync_task = asyncio.create_task(self._sync_loop())

        # Start the consumer
        self.consumer.start()

        logger.info("RiskManager started listening")

    def stop_listening(self) -> None:
        """Stop listening for market data."""
        logger.info("Stopping RiskManager")
        self.is_listening = False

        if self._sync_task:
            self._sync_task.cancel()
            self._sync_task = None

        self.consumer.stop()

        logger.info("RiskManager stopped")

    async def on_tick(self, tick: TickData) -> None:
        """Process incoming market tick data.

        This is called by the consumer when new tick data arrives.
        Updates current prices and checks for stop-loss triggers.

        Args:
            tick: Market tick data with symbol and price
        """
        if not self.config.enabled or not self.is_listening:
            return

        # Update current price for symbol
        self._current_prices[tick.symbol] = tick.price

        # Check all positions that contain this symbol
        await self._check_positions_for_symbol(tick.symbol, tick.price)

    async def _sync_loop(self) -> None:
        """Background loop to sync positions from position manager."""
        while self.is_listening:
            try:
                # Sync positions from position manager
                await self._sync_positions()

                # Update metrics
                try:
                    risk_positions_monitored.set(len(self._position_states))
                except Exception:
                    pass  # Ignore metric errors

                # Wait for next sync interval
                await asyncio.sleep(self.config.sync_interval_ms / 1000)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in risk sync loop: {e}", exc_info=True)
                await asyncio.sleep(1.0)  # Back off on error

    async def _sync_positions(self) -> None:
        """Sync position states with position manager and update subscriptions."""
        try:
            active_positions = await self.position_manager.get_all_active_positions()
            active_position_ids = {pos.id for pos in active_positions}

            # Collect all symbols from active positions
            active_symbols: Set[str] = set()

            # Add new positions
            for position in active_positions:
                if position.id not in self._position_states:
                    self._add_position(position)

                # Collect symbols
                for leg in position.legs:
                    active_symbols.add(leg.symbol)

            # Remove closed positions
            closed_ids = set(self._position_states.keys()) - active_position_ids
            for pos_id in closed_ids:
                del self._position_states[pos_id]
                self._closing_positions.discard(pos_id)
                logger.debug(f"Removed closed position {pos_id} from risk tracking")

            # Update stream subscriptions for new symbols
            new_symbols = active_symbols - self._subscribed_symbols
            for symbol in new_symbols:
                stream_key = f"{self.config.stream_prefix}:{symbol}"
                self.consumer.register_callback(stream_key, self.on_tick)
                self._subscribed_symbols.add(symbol)
                logger.info(f"RiskManager subscribed to {stream_key}")

        except Exception as e:
            logger.error(f"Error syncing positions: {e}", exc_info=True)

    def _add_position(self, position: Position) -> None:
        """Add a new position to risk tracking.

        Calculates initial stop-loss and take-profit prices based on entry prices and config.

        Args:
            position: Position to track
        """
        state = PositionRiskState(
            position_id=position.id,
            strategy_type=position.strategy_type,
        )

        for leg in position.legs:
            state.entry_prices[leg.symbol] = leg.entry_price
            state.best_prices[leg.symbol] = leg.entry_price
            state.sides[leg.symbol] = leg.side
            state.quantities[leg.symbol] = leg.quantity

            # Calculate stop-loss price based on side
            stop_loss_price = self._calculate_stop_loss_price(
                entry_price=leg.entry_price,
                side=leg.side,
                stop_loss_pct=self.config.stop_loss_pct,
            )
            state.stop_loss_prices[leg.symbol] = stop_loss_price

            # Calculate take-profit price if configured
            if self.config.take_profit_pct:
                take_profit_price = self._calculate_take_profit_price(
                    entry_price=leg.entry_price,
                    side=leg.side,
                    take_profit_pct=self.config.take_profit_pct,
                )
                state.take_profit_prices[leg.symbol] = take_profit_price

            logger.info(
                f"Tracking position {position.id} leg {leg.symbol}: "
                f"entry={leg.entry_price:.4f}, side={leg.side}, "
                f"stop_loss={stop_loss_price:.4f}"
                + (
                    f", take_profit={state.take_profit_prices.get(leg.symbol, 0):.4f}"
                    if self.config.take_profit_pct
                    else ""
                )
            )

        self._position_states[position.id] = state

    def _calculate_stop_loss_price(
        self,
        entry_price: float,
        side: str,
        stop_loss_pct: float,
        best_price: Optional[float] = None,
    ) -> float:
        reference_price = best_price if best_price else entry_price
        commission_pct = self.config.commission_rate * 100 * 2  # Entry + Exit
        effective_stop_loss_pct = stop_loss_pct - commission_pct
        if side == "LONG":
            return reference_price * (1 - effective_stop_loss_pct / 100)
        else:
            return reference_price * (1 + effective_stop_loss_pct / 100)

    def _calculate_take_profit_price(
        self,
        entry_price: float,
        side: str,
        take_profit_pct: float,
    ) -> float:
        commission_pct = self.config.commission_rate * 100 * 2  # Entry + Exit
        effective_take_profit_pct = take_profit_pct - commission_pct
        if side == "LONG":
            return entry_price * (1 + effective_take_profit_pct / 100)
        else:
            return entry_price * (1 - effective_take_profit_pct / 100)

    async def _check_positions_for_symbol(
        self, symbol: str, current_price: float
    ) -> None:
        """Check all positions containing a symbol for stop-loss triggers.

        Args:
            symbol: Symbol that was updated
            current_price: Current price of the symbol
        """
        for position_id, state in list(self._position_states.items()):
            # Skip if already closing
            if state.is_closing or position_id in self._closing_positions:
                continue

            # Skip if symbol not in this position
            if symbol not in state.entry_prices:
                continue

            side = state.sides[symbol]
            stop_loss_price = state.stop_loss_prices[symbol]

            # Update trailing stop if enabled
            if self.config.stop_loss_mode == "trailing":
                updated = self._update_trailing_stop(state, symbol, current_price, side)
                if updated:
                    stop_loss_price = state.stop_loss_prices[symbol]

            # Check stop-loss condition
            stop_loss_hit = self._is_stop_loss_hit(
                current_price=current_price,
                stop_loss_price=stop_loss_price,
                side=side,
            )

            if stop_loss_hit:
                await self._trigger_stop_loss(position_id, state, symbol, current_price)
                continue

            # Check take-profit condition if configured
            if symbol in state.take_profit_prices:
                take_profit_price = state.take_profit_prices[symbol]
                take_profit_hit = self._is_take_profit_hit(
                    current_price=current_price,
                    take_profit_price=take_profit_price,
                    side=side,
                )

                if take_profit_hit:
                    await self._trigger_take_profit(
                        position_id, state, symbol, current_price
                    )

    def _update_trailing_stop(
        self,
        state: PositionRiskState,
        symbol: str,
        current_price: float,
        side: str,
    ) -> bool:
        """Update trailing stop if price moved favorably.

        Args:
            state: Position risk state
            symbol: Symbol to update
            current_price: Current market price
            side: Position side

        Returns:
            True if stop was updated, False otherwise
        """
        best_price = state.best_prices[symbol]

        # Check if price moved favorably
        if side == "LONG" and current_price > best_price:
            state.best_prices[symbol] = current_price
            new_stop = self._calculate_stop_loss_price(
                entry_price=state.entry_prices[symbol],
                side=side,
                stop_loss_pct=self.config.trailing_stop_pct
                or self.config.stop_loss_pct,
                best_price=current_price,
            )
            state.stop_loss_prices[symbol] = new_stop
            logger.debug(
                f"Trailing stop updated for {symbol}: "
                f"best={current_price:.4f}, stop={new_stop:.4f}"
            )
            return True

        elif side == "SHORT" and current_price < best_price:
            state.best_prices[symbol] = current_price
            new_stop = self._calculate_stop_loss_price(
                entry_price=state.entry_prices[symbol],
                side=side,
                stop_loss_pct=self.config.trailing_stop_pct
                or self.config.stop_loss_pct,
                best_price=current_price,
            )
            state.stop_loss_prices[symbol] = new_stop
            logger.debug(
                f"Trailing stop updated for {symbol}: "
                f"best={current_price:.4f}, stop={new_stop:.4f}"
            )
            return True

        return False

    def _is_stop_loss_hit(
        self,
        current_price: float,
        stop_loss_price: float,
        side: str,
    ) -> bool:
        """Check if stop-loss condition is met.

        Args:
            current_price: Current market price
            stop_loss_price: Stop-loss trigger price
            side: Position side

        Returns:
            True if stop-loss is triggered
        """
        if side == "LONG":
            # LONG: stop loss if price drops below stop level
            return current_price <= stop_loss_price
        else:
            # SHORT: stop loss if price rises above stop level
            return current_price >= stop_loss_price

    async def _trigger_stop_loss(
        self,
        position_id: str,
        state: PositionRiskState,
        trigger_symbol: str,
        trigger_price: float,
    ) -> None:
        """Emit FORCE_CLOSE signal for a position that hit stop-loss.

        Args:
            position_id: Position identifier
            state: Position risk state
            trigger_symbol: Symbol that triggered stop-loss
            trigger_price: Price at which stop-loss was triggered
        """
        # Mark as closing to avoid duplicate signals
        state.is_closing = True
        self._closing_positions.add(position_id)

        # Calculate loss percentage
        entry_price = state.entry_prices[trigger_symbol]
        side = state.sides[trigger_symbol]
        if side == "LONG":
            loss_pct = (entry_price - trigger_price) / entry_price * 100
        else:
            loss_pct = (trigger_price - entry_price) / entry_price * 100

        logger.warning(
            f"STOP LOSS TRIGGERED for position {position_id}: "
            f"symbol={trigger_symbol}, side={side}, "
            f"entry={entry_price:.4f}, current={trigger_price:.4f}, "
            f"loss={loss_pct:.2f}%"
        )

        # Record metric
        try:
            risk_stop_loss_triggered.labels(
                symbol=trigger_symbol,
                side=side,
            ).inc()
        except Exception:
            pass

        # Build closing legs for all symbols in position
        legs = []
        for symbol in state.entry_prices:
            current_price = self._current_prices.get(symbol, state.entry_prices[symbol])
            pos_side = state.sides[symbol]
            quantity = state.quantities[symbol]

            # Close side is opposite of position side
            close_side = "SELL" if pos_side == "LONG" else "BUY"

            leg = TradeLeg(
                symbol=symbol,
                side=close_side,
                quantity=quantity,
                price=current_price,
            )
            legs.append(leg)

        # Create FORCE_CLOSE signal
        # Use the original strategy name so execution engine routes it correctly
        signal = Signal(
            id=position_id,  # Use position ID so execution engine can find it
            strategy=state.strategy_type,  # Use original strategy for routing
            signal_type="FORCE_CLOSE",
            legs=legs,
            confidence=1.0,
            metadata={
                "reason": "stop_loss",
                "trigger_symbol": trigger_symbol,
                "trigger_price": trigger_price,
                "loss_pct": loss_pct,
                "triggered_by": "risk_manager",
            },
        )

        # Publish to execution engine
        await self._publish_signal(signal)

    def _is_take_profit_hit(
        self,
        current_price: float,
        take_profit_price: float,
        side: str,
    ) -> bool:
        """Check if take-profit condition is met.

        Args:
            current_price: Current market price
            take_profit_price: Take-profit trigger price
            side: Position side

        Returns:
            True if take-profit is triggered
        """
        if side == "LONG":
            # LONG: take profit if price rises above target level
            return current_price >= take_profit_price
        else:
            # SHORT: take profit if price drops below target level
            return current_price <= take_profit_price

    async def _trigger_take_profit(
        self,
        position_id: str,
        state: PositionRiskState,
        trigger_symbol: str,
        trigger_price: float,
    ) -> None:
        """Emit FORCE_CLOSE signal for a position that hit take-profit.

        Args:
            position_id: Position identifier
            state: Position risk state
            trigger_symbol: Symbol that triggered take-profit
            trigger_price: Price at which take-profit was triggered
        """
        # Mark as closing to avoid duplicate signals
        state.is_closing = True
        self._closing_positions.add(position_id)

        # Calculate profit percentage
        entry_price = state.entry_prices[trigger_symbol]
        side = state.sides[trigger_symbol]
        if side == "LONG":
            profit_pct = (trigger_price - entry_price) / entry_price * 100
        else:
            profit_pct = (entry_price - trigger_price) / entry_price * 100

        logger.info(
            f"TAKE PROFIT TRIGGERED for position {position_id}: "
            f"symbol={trigger_symbol}, side={side}, "
            f"entry={entry_price:.4f}, current={trigger_price:.4f}, "
            f"profit={profit_pct:.2f}%"
        )

        # Build closing legs for all symbols in position
        legs = []
        for symbol in state.entry_prices:
            current_price = self._current_prices.get(symbol, state.entry_prices[symbol])
            pos_side = state.sides[symbol]
            quantity = state.quantities[symbol]

            # Close side is opposite of position side
            close_side = "SELL" if pos_side == "LONG" else "BUY"

            leg = TradeLeg(
                symbol=symbol,
                side=close_side,
                quantity=quantity,
                price=current_price,
            )
            legs.append(leg)

        # Create FORCE_CLOSE signal
        signal = Signal(
            id=position_id,
            strategy=state.strategy_type,
            signal_type="FORCE_CLOSE",
            legs=legs,
            confidence=1.0,
            metadata={
                "reason": "take_profit",
                "trigger_symbol": trigger_symbol,
                "trigger_price": trigger_price,
                "profit_pct": profit_pct,
                "triggered_by": "risk_manager",
            },
        )

        # Publish to execution engine
        await self._publish_signal(signal)

    async def _publish_signal(self, signal: Signal) -> None:
        """Publish FORCE_CLOSE signal to execution engine.

        Publishes to the strategy's signal stream so execution engine picks it up.

        Args:
            signal: Signal to publish
        """
        # Publish to the strategy's signal stream for proper routing
        stream_name = f"signals:{signal.strategy}"
        signal_data = signal.model_dump_json()

        entry_id = await self.publisher.publish(stream_name, signal_data)

        if entry_id:
            logger.info(
                f"Published FORCE_CLOSE signal {signal.id} to {stream_name}: "
                f"legs={len(signal.legs)}, reason={signal.metadata.get('reason')}"
            )
            # Record metric
            try:
                risk_force_close_signals.labels(
                    reason=signal.metadata.get("reason", "unknown")
                ).inc()
            except Exception:
                pass
        else:
            logger.error(
                f"Failed to publish FORCE_CLOSE signal {signal.id} to {stream_name}"
            )

    def get_position_risk_state(self, position_id: str) -> Optional[PositionRiskState]:
        """Get risk state for a specific position.

        Args:
            position_id: Position identifier

        Returns:
            PositionRiskState if found, None otherwise
        """
        return self._position_states.get(position_id)

    def get_all_risk_states(self) -> Dict[str, PositionRiskState]:
        """Get all position risk states.

        Returns:
            Dict mapping position_id to PositionRiskState
        """
        return dict(self._position_states)

    def update_stop_loss(
        self,
        position_id: str,
        symbol: str,
        new_stop_loss_price: float,
    ) -> bool:
        """Manually update stop-loss price for a position leg.

        Args:
            position_id: Position identifier
            symbol: Symbol to update
            new_stop_loss_price: New stop-loss price

        Returns:
            True if updated successfully, False otherwise
        """
        state = self._position_states.get(position_id)
        if not state or symbol not in state.stop_loss_prices:
            logger.warning(
                f"Cannot update stop-loss: position {position_id} "
                f"or symbol {symbol} not found"
            )
            return False

        old_price = state.stop_loss_prices[symbol]
        state.stop_loss_prices[symbol] = new_stop_loss_price

        logger.info(
            f"Updated stop-loss for {position_id}/{symbol}: "
            f"{old_price:.4f} -> {new_stop_loss_price:.4f}"
        )
        return True
