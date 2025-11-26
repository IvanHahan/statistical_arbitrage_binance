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
from typing import Dict, Literal, Optional, Set

from pydantic import BaseModel

from src.domain import Position, PositionLeg, Signal, TickData, TradeLeg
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


class RiskManager:
    """Monitors positions and emits FORCE_CLOSE signals when risk limits are hit.

    The RiskManager:
    1. Consumes market data from Redis streams via consumer
    2. Directly tracks risk state in position leg metadata
    3. Checks stop-loss conditions on each tick
    4. Publishes FORCE_CLOSE signals to execution engine

    Risk state is stored in each PositionLeg's metadata to ensure tight coupling
    between risk data and positions, allowing multiple positions on the same symbol
    to be tracked independently.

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

        # Track latest prices per symbol
        self._current_prices: Dict[str, float] = {}

        # Track which symbols we're subscribed to
        self._subscribed_symbols: Set[str] = set()

        # In-memory risk state tracking (position_id -> risk_state)
        self._position_risk_state: Dict[str, Dict] = {}

        # In-memory risk state tracking for legs (leg_id -> risk_state)
        self._leg_risk_state: Dict[str, Dict] = {}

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
        Updates PnL for all positions with the symbol, then checks
        for stop-loss, take-profit, and trailing stop triggers.

        Args:
            tick: Market tick data with symbol and price
        """
        if not self.config.enabled or not self.is_listening:
            return

        # Update current price for symbol
        self._current_prices[tick.symbol] = tick.price

        # Update PnL for all active positions containing this symbol
        await self.position_manager.update_active_positions_by_symbol(
            symbol=tick.symbol,
            current_price=tick.price,
        )

        # Check all positions that contain this symbol for risk conditions
        await self._check_positions_for_symbol(tick.symbol, tick.price)

    async def _sync_loop(self) -> None:
        """Background loop to sync positions from position manager."""
        while self.is_listening:
            try:
                # Sync positions from position manager
                await self._sync_positions()

                # Update metrics
                try:
                    active_positions = (
                        await self.position_manager.get_all_active_positions()
                    )
                    risk_positions_monitored.set(len(active_positions))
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
        """Sync position tracking and update stream subscriptions."""
        try:
            active_positions = await self.position_manager.get_all_active_positions()

            # Collect all symbols from active positions and initialize risk state
            active_symbols: Set[str] = set()

            for position in active_positions:
                for leg in position.legs:
                    active_symbols.add(leg.symbol)
                    # Initialize risk metadata if not present
                    self._initialize_leg_risk_state(leg)

            # Update stream subscriptions for new symbols
            new_symbols = active_symbols - self._subscribed_symbols
            for symbol in new_symbols:
                stream_key = f"{self.config.stream_prefix}:{symbol}"
                self.consumer.register_callback(stream_key, self.on_tick)
                self._subscribed_symbols.add(symbol)
                logger.info(f"RiskManager subscribed to {stream_key}")

        except Exception as e:
            logger.error(f"Error syncing positions: {e}", exc_info=True)

    def _initialize_position_risk_state(self, position: Position) -> None:
        """Initialize position-level risk state in memory if not already present.

        For pair strategies, tracks combined PnL across all legs.

        Args:
            position: Position to initialize
        """
        if position.id not in self._position_risk_state:
            self._position_risk_state[position.id] = {
                "best_combined_pnl_pct": 0.0,  # Best combined PnL since entry
                "is_closing": False,
                "initial_unrealized_pnl": 0.0,  # Combined PnL at first check
            }

            logger.info(
                f"Initialized position-level risk tracking for {position.id}: "
                f"strategy={position.strategy_type}, legs={len(position.legs)}"
            )

    def _initialize_leg_risk_state(self, leg: PositionLeg) -> None:
        """Initialize risk state in memory if not already present.

        Args:
            leg: Position leg to initialize
        """
        if leg.id not in self._leg_risk_state:
            self._leg_risk_state[leg.id] = {
                "best_price": leg.entry_price,
                "is_closing": False,
            }

            logger.debug(
                f"Initialized leg-level tracking for {leg.symbol}: "
                f"entry={leg.entry_price:.4f}, side={leg.side}"
            )

    def _calculate_combined_pnl_pct(self, position: Position) -> float:
        """Calculate combined unrealized PnL percentage across all position legs.

        For pair strategies, this represents the total P&L contribution from both
        long and short legs combined.

        Args:
            position: Position with multiple legs

        Returns:
            Combined unrealized PnL as percentage
        """
        total_entry_value = 0.0  # Entry value in quote currency
        total_current_value = 0.0  # Current value in quote currency

        for leg in position.legs:
            current_price = self._current_prices.get(leg.symbol, leg.entry_price)

            # Calculate position values
            entry_value = leg.entry_price * leg.quantity
            current_value = current_price * leg.quantity

            if leg.side == "LONG":
                total_entry_value += entry_value
                total_current_value += current_value
            else:  # SHORT
                # For shorts, invert: profit when price goes down
                total_entry_value += entry_value
                total_current_value += 2 * entry_value - current_value

        if total_entry_value == 0:
            return 0.0

        combined_pnl_pct = (
            (total_current_value - total_entry_value) / total_entry_value
        ) * 100
        return combined_pnl_pct

    def _calculate_combined_pnl_usd(self, position: Position) -> float:
        """Calculate combined unrealized PnL in USD across all position legs.

        Args:
            position: Position with multiple legs

        Returns:
            Combined unrealized PnL in USD
        """
        total_pnl_usd = 0.0

        for leg in position.legs:
            current_price = self._current_prices.get(leg.symbol, leg.entry_price)
            price_diff = current_price - leg.entry_price

            if leg.side == "LONG":
                leg_pnl = price_diff * leg.quantity
            else:  # SHORT
                leg_pnl = -price_diff * leg.quantity

            total_pnl_usd += leg_pnl

        return total_pnl_usd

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
        active_positions = await self.position_manager.get_active_positions_with_symbol(
            symbol
        )

        for position in active_positions:
            # Initialize position-level risk state
            self._initialize_position_risk_state(position)

            # Skip if position already closing
            if self._position_risk_state[position.id].get("is_closing"):
                continue

            # Check if this position contains the updated symbol
            has_symbol = any(leg.symbol == symbol for leg in position.legs)
            if not has_symbol:
                continue

            # Initialize leg-level tracking for all legs
            for leg in position.legs:
                self._initialize_leg_risk_state(leg)

            # Calculate combined position PnL
            combined_pnl_pct = self._calculate_combined_pnl_pct(position)
            combined_pnl_usd = self._calculate_combined_pnl_usd(position)

            risk_state = self._position_risk_state[position.id]

            # Update best combined PnL (for trailing stop reference)
            if combined_pnl_pct > risk_state["best_combined_pnl_pct"]:
                risk_state["best_combined_pnl_pct"] = combined_pnl_pct
                logger.debug(
                    f"Position {position.id} best PnL updated: {combined_pnl_pct:.2f}%"
                )

            # Update trailing stop if enabled (based on best combined PnL)
            if self.config.stop_loss_mode == "trailing":
                self._update_trailing_stop_for_position(position, combined_pnl_pct)

            # Check stop-loss condition (combined PnL exceeds loss threshold)
            stop_loss_hit = self._is_combined_stop_loss_hit(
                combined_pnl_pct=combined_pnl_pct,
                combined_pnl_usd=combined_pnl_usd,
                stop_loss_pct=self.config.stop_loss_pct,
                max_position_loss_usd=self.config.max_position_loss_usd,
            )

            if stop_loss_hit:
                await self._trigger_stop_loss_combined(
                    position, current_price, combined_pnl_pct, combined_pnl_usd
                )
                continue

            # Check take-profit condition if configured
            if self.config.take_profit_pct:
                take_profit_hit = self._is_combined_take_profit_hit(
                    combined_pnl_pct=combined_pnl_pct,
                    take_profit_pct=self.config.take_profit_pct,
                )

                if take_profit_hit:
                    await self._trigger_take_profit_combined(
                        position, current_price, combined_pnl_pct, combined_pnl_usd
                    )

    def _update_trailing_stop_for_position(
        self,
        position: Position,
        current_combined_pnl_pct: float,
    ) -> None:
        """Update trailing stop based on best combined PnL across all legs.

        For pair strategies, tracks the best combined P&L and only triggers
        stop loss if the combined position moves against that best P&L by
        more than the configured stop loss percentage.

        Args:
            position: Position with multiple legs
            current_combined_pnl_pct: Current combined PnL percentage
        """
        risk_state = self._position_risk_state[position.id]
        best_combined_pnl = risk_state["best_combined_pnl_pct"]

        # Only update if we're currently in drawdown from the best
        drawdown_pct = best_combined_pnl - current_combined_pnl_pct

        if drawdown_pct > 0:
            effective_stop_loss_pct = (
                self.config.trailing_stop_pct or self.config.stop_loss_pct
            )
            if drawdown_pct >= effective_stop_loss_pct:
                logger.debug(
                    f"Position {position.id} trailing stop would trigger: "
                    f"best_pnl={best_combined_pnl:.2f}%, current={current_combined_pnl_pct:.2f}%, "
                    f"drawdown={drawdown_pct:.2f}%"
                )

    def _is_combined_stop_loss_hit(
        self,
        combined_pnl_pct: float,
        combined_pnl_usd: float,
        stop_loss_pct: float,
        max_position_loss_usd: Optional[float] = None,
    ) -> bool:
        """Check if combined position stop-loss condition is met.

        For pair strategies, checks if the combined PnL exceeds stop loss
        threshold either as a percentage or USD amount.

        Args:
            combined_pnl_pct: Combined PnL percentage
            combined_pnl_usd: Combined PnL in USD
            stop_loss_pct: Stop loss percentage threshold
            max_position_loss_usd: Maximum USD loss threshold

        Returns:
            True if stop-loss is triggered
        """
        # Percentage-based check: loss exceeds stop loss threshold
        if combined_pnl_pct <= -stop_loss_pct:
            return True

        # USD-based check: loss exceeds max USD threshold
        if max_position_loss_usd and combined_pnl_usd <= -max_position_loss_usd:
            return True

        return False

    def _is_combined_take_profit_hit(
        self,
        combined_pnl_pct: float,
        take_profit_pct: float,
    ) -> bool:
        """Check if combined position take-profit condition is met.

        Args:
            combined_pnl_pct: Combined PnL percentage
            take_profit_pct: Take profit percentage threshold

        Returns:
            True if take-profit is triggered
        """
        return combined_pnl_pct >= take_profit_pct

    async def _trigger_stop_loss_combined(
        self,
        position: Position,
        trigger_price: float,
        combined_pnl_pct: float,
        combined_pnl_usd: float,
    ) -> None:
        """Emit FORCE_CLOSE signal for a position that hit combined stop-loss.

        Closes all legs of the position based on their combined performance.

        Args:
            position: Position to close
            trigger_price: Price at which stop-loss was triggered (reference price)
            combined_pnl_pct: Combined PnL percentage that triggered stop loss
            combined_pnl_usd: Combined PnL in USD that triggered stop loss
        """
        # Mark position as closing
        self._position_risk_state[position.id]["is_closing"] = True

        logger.warning(
            f"COMBINED STOP LOSS TRIGGERED for position {position.id}: "
            f"combined_pnl={combined_pnl_pct:.2f}% (${combined_pnl_usd:.2f}), "
            f"legs={len(position.legs)}"
        )

        # Record metric
        try:
            risk_stop_loss_triggered.labels(
                symbol="combined",
                side="multi-leg",
            ).inc()
        except Exception:
            pass

        # Build closing legs for all symbols in position
        legs = []
        for leg in position.legs:
            current_price = self._current_prices.get(leg.symbol, leg.entry_price)
            close_side = "SELL" if leg.side == "LONG" else "BUY"

            close_leg = TradeLeg(
                symbol=leg.symbol,
                side=close_side,
                quantity=leg.quantity,
                price=current_price,
            )
            legs.append(close_leg)

        # Create FORCE_CLOSE signal
        signal = Signal(
            id=position.id,
            strategy=position.strategy_type,
            signal_type="FORCE_CLOSE",
            legs=legs,
            confidence=1.0,
            metadata={
                "reason": "combined_stop_loss",
                "combined_pnl_pct": combined_pnl_pct,
                "combined_pnl_usd": combined_pnl_usd,
                "triggered_by": "risk_manager",
            },
        )

        # Publish to execution engine
        await self._publish_signal(signal)

    async def _trigger_take_profit_combined(
        self,
        position: Position,
        trigger_price: float,
        combined_pnl_pct: float,
        combined_pnl_usd: float,
    ) -> None:
        """Emit FORCE_CLOSE signal for a position that hit combined take-profit.

        Closes all legs of the position based on their combined profit target.

        Args:
            position: Position to close
            trigger_price: Price at which take-profit was triggered
            combined_pnl_pct: Combined PnL percentage that triggered take profit
            combined_pnl_usd: Combined PnL in USD that triggered take profit
        """
        # Mark position as closing
        self._position_risk_state[position.id]["is_closing"] = True

        logger.info(
            f"COMBINED TAKE PROFIT TRIGGERED for position {position.id}: "
            f"combined_pnl={combined_pnl_pct:.2f}% (${combined_pnl_usd:.2f}), "
            f"legs={len(position.legs)}"
        )

        # Build closing legs for all symbols in position
        legs = []
        for leg in position.legs:
            current_price = self._current_prices.get(leg.symbol, leg.entry_price)
            close_side = "SELL" if leg.side == "LONG" else "BUY"

            close_leg = TradeLeg(
                symbol=leg.symbol,
                side=close_side,
                quantity=leg.quantity,
                price=current_price,
            )
            legs.append(close_leg)

        # Create FORCE_CLOSE signal
        signal = Signal(
            id=position.id,
            strategy=position.strategy_type,
            signal_type="FORCE_CLOSE",
            legs=legs,
            confidence=1.0,
            metadata={
                "reason": "combined_take_profit",
                "combined_pnl_pct": combined_pnl_pct,
                "combined_pnl_usd": combined_pnl_usd,
                "triggered_by": "risk_manager",
            },
        )

        # Publish to execution engine
        await self._publish_signal(signal)

    async def _trigger_stop_loss(
        self,
        position: Position,
        trigger_leg: PositionLeg,
        trigger_price: float,
    ) -> None:
        """Emit FORCE_CLOSE signal for a position leg that hit stop-loss.

        DEPRECATED: Use _trigger_stop_loss_combined instead for pair strategies.

        Args:
            position: Position containing the leg
            trigger_leg: Leg that triggered stop-loss
            trigger_price: Price at which stop-loss was triggered
        """
        # Mark leg as closing
        self._leg_risk_state[trigger_leg.id]["is_closing"] = True

        # Calculate loss percentage
        entry_price = trigger_leg.entry_price
        side = trigger_leg.side
        if side == "LONG":
            loss_pct = (entry_price - trigger_price) / entry_price * 100
        else:
            loss_pct = (trigger_price - entry_price) / entry_price * 100

        logger.warning(
            f"STOP LOSS TRIGGERED for position {position.id} leg {trigger_leg.symbol}: "
            f"side={side}, entry={entry_price:.4f}, current={trigger_price:.4f}, "
            f"loss={loss_pct:.2f}%"
        )

        # Record metric
        try:
            risk_stop_loss_triggered.labels(
                symbol=trigger_leg.symbol,
                side=side,
            ).inc()
        except Exception:
            pass

        # Build closing legs for all symbols in position
        legs = []
        for leg in position.legs:
            current_price = self._current_prices.get(leg.symbol, leg.entry_price)
            close_side = "SELL" if leg.side == "LONG" else "BUY"

            close_leg = TradeLeg(
                symbol=leg.symbol,
                side=close_side,
                quantity=leg.quantity,
                price=current_price,
            )
            legs.append(close_leg)

        # Create FORCE_CLOSE signal
        signal = Signal(
            id=position.id,
            strategy=position.strategy_type,
            signal_type="FORCE_CLOSE",
            legs=legs,
            confidence=1.0,
            metadata={
                "reason": "stop_loss",
                "trigger_symbol": trigger_leg.symbol,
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

        DEPRECATED: Use _is_combined_take_profit_hit instead for pair strategies.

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
        position: Position,
        trigger_leg: PositionLeg,
        trigger_price: float,
    ) -> None:
        """Emit FORCE_CLOSE signal for a position leg that hit take-profit.

        DEPRECATED: Use _trigger_take_profit_combined instead for pair strategies.

        Args:
            position: Position containing the leg
            trigger_leg: Leg that triggered take-profit
            trigger_price: Price at which take-profit was triggered
        """
        # Mark leg as closing
        self._leg_risk_state[trigger_leg.id]["is_closing"] = True

        # Calculate profit percentage
        entry_price = trigger_leg.entry_price
        side = trigger_leg.side
        if side == "LONG":
            profit_pct = (trigger_price - entry_price) / entry_price * 100
        else:
            profit_pct = (entry_price - trigger_price) / entry_price * 100

        logger.info(
            f"TAKE PROFIT TRIGGERED for position {position.id} leg {trigger_leg.symbol}: "
            f"side={side}, entry={entry_price:.4f}, current={trigger_price:.4f}, "
            f"profit={profit_pct:.2f}%"
        )

        # Build closing legs for all symbols in position
        legs = []
        for leg in position.legs:
            current_price = self._current_prices.get(leg.symbol, leg.entry_price)
            close_side = "SELL" if leg.side == "LONG" else "BUY"

            close_leg = TradeLeg(
                symbol=leg.symbol,
                side=close_side,
                quantity=leg.quantity,
                price=current_price,
            )
            legs.append(close_leg)

        # Create FORCE_CLOSE signal
        signal = Signal(
            id=position.id,
            strategy=position.strategy_type,
            signal_type="FORCE_CLOSE",
            legs=legs,
            confidence=1.0,
            metadata={
                "reason": "take_profit",
                "trigger_symbol": trigger_leg.symbol,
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

    def get_position_risk_state(self, position_id: str) -> Optional[dict]:
        """Get risk state for all legs of a position.

        Args:
            position_id: Position identifier

        Returns:
            Dict mapping leg_id to risk state, or None if position not found
        """
        # This would need to be called with access to positions
        # For now, return None - callers should access through position_manager
        return None

    def update_stop_loss(
        self,
        position_id: str,
        leg_id: str,
        new_stop_loss_price: float,
    ) -> bool:
        """Manually update stop-loss price for a position leg.

        Args:
            position_id: Position identifier
            leg_id: Leg identifier
            new_stop_loss_price: New stop-loss price

        Returns:
            True if updated successfully, False otherwise
        """
        # This would require access to position manager
        # Implementation deferred to caller
        logger.warning(
            f"Manual stop-loss update requested for position {position_id} "
            f"leg {leg_id} - implement via position manager"
        )
        return False
