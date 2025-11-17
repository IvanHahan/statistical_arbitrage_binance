"""Position Manager for tracking and managing trading positions.

Single source of truth for position state, providing fast lookups and
integration with strategies and risk management.
"""

from typing import Dict, List, Optional

from loguru import logger

from src.data_operations.positions import PositionCRUD
from src.domain import ExecutionResult, Position, PositionLeg, Signal
from src.infra.db import DatabasePool


class PositionManager:
    """Manages position lifecycle and state.

    Responsibilities:
    - Track active positions per strategy
    - Create positions from execution results
    - Provide fast lookups for validators and risk managers
    - Maintain cache consistency with database
    """

    def __init__(
        self,
        db_pool: DatabasePool,
    ):
        """Initialize position manager.

        Args:
            db_pool: Database connection pool
        """
        self.position_crud = PositionCRUD(db_pool)
        self._active_positions_cache: Dict[str, List[Position]] = {}

    async def create_position(
        self,
        signal: Signal,
        execution_result: ExecutionResult,
    ) -> Position:
        if not execution_result.success:
            raise ValueError(
                f"Cannot create position from failed execution: {execution_result.error}"
            )

        # Convert orders to position legs
        legs = []
        for leg, order in zip(signal.legs, execution_result.orders):
            multiplier = 1 if order.side == "BUY" else -1
            # Initial expected_pnl represents entry slippage
            # Expected PnL at entry = (actual_price - expected_price) * quantity * multiplier
            expected_pnl = (order.avg_price - leg.price) * order.filled_qty * multiplier

            legs.append(
                PositionLeg(
                    id=leg.id,
                    symbol=order.symbol,
                    side="LONG" if order.side == "BUY" else "SHORT",
                    expected_entry_price=leg.price,
                    entry_price=order.avg_price,
                    quantity=order.filled_qty,
                    expected_pnl=expected_pnl,
                )
            )

        # Create position in database
        position = await self.position_crud.create(
            position_id=signal.id,
            strategy_type=signal.strategy,
            legs=legs,
            metadata={
                **signal.metadata,
                "total_latency_ms": execution_result.total_latency_ms,
            },
        )

        # Invalidate cache for this strategy
        self._invalidate_strategy_cache(signal.id)

        logger.info(
            f"Created position {position.id} for strategy {signal.id} "
            f"with {len(legs)} legs"
        )

        return position

    async def get_active_positions(self, strategy_type: str) -> List[Position]:
        """Get all active positions for a strategy.

        Uses in-memory cache first, then database.

        Args:
            strategy_id: Strategy identifier

        Returns:
            List of open positions for the strategy
        """
        # Check in-memory cache
        # if strategy_type in self._active_positions_cache:
        #     logger.debug(f"Cache hit for strategy {strategy_type}")
        #     return self._active_positions_cache[strategy_type]

        # Query database
        positions = await self.position_crud.get_by_strategy(
            strategy_type=strategy_type,
            status="OPEN",
        )

        # Update cache
        # self._active_positions_cache[strategy_type] = positions

        logger.debug(
            f"Retrieved {len(positions)} active positions for strategy {strategy_type}"
        )

        return positions

    async def get_all_active_positions(self) -> List[Position]:
        """Get all active positions across all strategies.

        Returns:
            List of all open positions
        """
        positions = await self.position_crud.get_open_positions()

        logger.debug(f"Retrieved {len(positions)} total active positions")

        return positions

    async def close_position(
        self,
        position_id: str,
        exit_prices: Optional[Dict[str, float]] = None,
        expected_exit_prices: Optional[Dict[str, float]] = None,
        status: str = "CLOSED",
    ) -> Optional[Position]:
        """Close a position and calculate final P&L.

        Args:
            position_id: Position identifier
            exit_prices: Optional dict mapping leg_id to exit_price
            status: Final status ('CLOSED' or 'FAILED')

        Returns:
            Updated Position object if found, None otherwise
        """
        position = await self.position_crud.close_position(
            position_id=position_id,
            exit_prices=exit_prices,
            expected_exit_prices=expected_exit_prices,
            status=status,
        )

        if position:
            # Invalidate cache for this strategy
            self._invalidate_strategy_cache(position.strategy_id)

            logger.info(
                f"Closed position {position_id} with status {status}, "
                f"realized P&L: ${position.total_realized_pnl:.2f}"
            )
        else:
            logger.warning(f"Position {position_id} not found for closing")

        return position

    async def update_position_pnl(
        self,
        position_id: str,
        current_prices: Dict[str, float],
    ) -> Optional[Position]:
        """Update unrealized P&L for a position based on current market prices.

        Args:
            position_id: Position identifier
            current_prices: Dict mapping symbol to current price

        Returns:
            Updated Position object if found, None otherwise
        """
        # Get current position
        position = await self.position_crud.get_by_id(position_id)
        if not position:
            logger.warning(f"Position {position_id} not found for P&L update")
            return None

        # Calculate unrealized P&L for each leg
        leg_updates = []
        for leg in position.legs:
            if leg.symbol in current_prices:
                current_price = current_prices[leg.symbol]
                # P&L = (current_price - entry_price) * quantity * (LONG=1, SHORT=-1)
                multiplier = 1 if leg.side == "LONG" else -1
                unrealized_pnl = (
                    (current_price - leg.entry_price) * leg.quantity * multiplier
                )
                # Expected P&L = (current_price - expected_entry_price) * quantity * (LONG=1, SHORT=-1)
                expected_pnl = (
                    (current_price - leg.expected_entry_price)
                    * leg.quantity
                    * multiplier
                )
                leg_updates.append(
                    (leg.id, unrealized_pnl, leg.realized_pnl, expected_pnl)
                )

        # Update in database
        updated_position = await self.position_crud.update_pnl(
            position_id=position_id,
            leg_updates=leg_updates,
        )

        if updated_position:
            # Invalidate cache
            self._invalidate_strategy_cache(updated_position.strategy_id)

        return updated_position

    async def get_position_summary(self, strategy_id: Optional[str] = None) -> Dict:
        """Get summary statistics for positions.

        Args:
            strategy_id: Optional filter by strategy

        Returns:
            Dictionary with position statistics
        """
        return await self.position_crud.get_position_summary(strategy_id)

    def _invalidate_strategy_cache(self, strategy_id: str) -> None:
        """Invalidate in-memory cache for a strategy.

        Args:
            strategy_id: Strategy identifier
        """
        if strategy_id in self._active_positions_cache:
            del self._active_positions_cache[strategy_id]
            logger.debug(f"Invalidated cache for strategy {strategy_id}")

    async def has_active_position(self, strategy_id: str) -> bool:
        """Check if a strategy has any active positions.

        Args:
            strategy_id: Strategy identifier

        Returns:
            True if strategy has at least one open position
        """
        positions = await self.get_active_positions(strategy_id)
        return len(positions) > 0
