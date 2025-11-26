"""Persistent position manager with database storage."""

from typing import Dict, List, Optional

from loguru import logger

from src.data_operations.positions import PositionCRUD
from src.domain import ExecutionResult, Position, Signal
from src.infra.db import DatabasePool
from src.position_manager.base import BasePositionManager


class PersistentPositionManager(BasePositionManager):
    """Persistent position manager with database storage.

    Stores positions in database with in-memory caching for fast lookups.
    """

    def __init__(
        self,
        db_pool: DatabasePool,
        commission_rate: float = 0.0002,
    ):
        """Initialize persistent position manager.

        Args:
            db_pool: Database connection pool
            commission_rate: Trading commission rate (default: 0.02%)
        """
        super().__init__(commission_rate)
        self.position_crud = PositionCRUD(db_pool)
        self._active_positions_cache: Dict[str, Dict[str, Position]] = {}

    async def create_position(
        self,
        signal: Signal,
        execution_result: ExecutionResult,
    ) -> Position:
        """Create a new position in database.

        Args:
            signal: Trading signal
            execution_result: Execution result from exchange

        Returns:
            Created Position object
        """
        if not execution_result.success:
            raise ValueError(
                f"Cannot create position from failed execution: {execution_result.error}"
            )

        # Convert orders to position legs
        legs = []
        for leg, order in zip(signal.legs, execution_result.orders):
            from src.domain import PositionLeg

            multiplier = 1 if order.side == "BUY" else -1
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

        metadata = {
            **signal.metadata,
            "total_latency_ms": execution_result.total_latency_ms,
        }

        position = await self.position_crud.create(
            position_id=signal.id,
            strategy_type=signal.strategy,
            legs=legs,
            metadata=metadata,
        )

        # Add to cache
        if signal.strategy not in self._active_positions_cache:
            self._active_positions_cache[signal.strategy] = {}
        self._active_positions_cache[signal.strategy][position.id] = position

        return position

    async def get_active_positions(self, strategy_type: str) -> List[Position]:
        """Get all active positions for a strategy.

        Uses in-memory cache first, then database.

        Args:
            strategy_type: Strategy type identifier

        Returns:
            List of open positions for the strategy
        """
        # Check cache first
        if strategy_type in self._active_positions_cache:
            logger.debug(f"Cache hit for strategy {strategy_type}")
            return list(self._active_positions_cache[strategy_type].values())

        # Cache miss - query database
        positions = await self.position_crud.get_by_strategy(
            strategy_type=strategy_type,
            status="OPEN",
        )
        self._active_positions_cache[strategy_type] = {p.id: p for p in positions}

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

        # Update cache with fetched positions grouped by strategy
        for position in positions:
            if position.strategy_type not in self._active_positions_cache:
                self._active_positions_cache[position.strategy_type] = {}
            self._active_positions_cache[position.strategy_type][position.id] = position

        logger.debug(f"Retrieved {len(positions)} total active positions")
        return positions

    async def get_active_positions_with_symbol(self, symbol: str) -> List[Position]:
        """Get all active positions containing a specific symbol.

        Uses database query to find positions with the symbol.

        Args:
            symbol: Trading symbol to filter by

        Returns:
            List of open positions containing the symbol
        """
        # Query database for positions containing this symbol
        all_positions = await self.get_all_active_positions()
        positions_with_symbol = [
            pos
            for pos in all_positions
            if any(leg.symbol == symbol for leg in pos.legs)
        ]
        logger.debug(
            f"Retrieved {len(positions_with_symbol)} active positions containing {symbol}"
        )
        return positions_with_symbol

    async def close_position(
        self,
        position_id: str,
        exit_prices: Optional[Dict[str, float]] = None,
        expected_exit_prices: Optional[Dict[str, float]] = None,
        status: str = "CLOSED",
        reason: Optional[str] = None,
    ) -> Optional[Position]:
        """Close a position in database and calculate final P&L.

        Args:
            position_id: Position identifier
            exit_prices: Optional dict mapping leg_id to exit_price
            expected_exit_prices: Optional dict mapping leg_id to expected exit price
            status: Final status ('CLOSED' or 'FAILED')

        Returns:
            Updated Position object if found, None otherwise
        """
        position = await self.position_crud.close_position(
            position_id=position_id,
            exit_prices=exit_prices,
            expected_exit_prices=expected_exit_prices,
            status=status,
            metadata={"reason": reason or "N/A"},
        )

        # Remove from cache using strategy_type for direct lookup
        if position and position.strategy_type in self._active_positions_cache:
            self._active_positions_cache[position.strategy_type].pop(position_id, None)
            logger.debug(f"Removed position {position_id} from cache")

        logger.info(
            f"Closed position {position_id} with profit: {position.total_realized_pnl} and expected profit: {position.total_expected_pnl}. Reason {position.metadata.get('reason', 'N/A') }"
        )

        return position

    async def update_position_pnl(
        self,
        position_id: str,
        current_prices: Dict[str, float],
    ) -> Optional[Position]:
        """Update unrealized P&L for a position in database.

        Args:
            position_id: Position identifier
            current_prices: Dict mapping symbol to current price

        Returns:
            Updated Position object if found, None otherwise
        """
        position = await self.position_crud.get_by_id(position_id)
        if not position:
            logger.warning(f"Position {position_id} not found for P&L update")
            return None

        # Calculate P&L updates for database
        leg_updates = []
        for leg in position.legs:
            if leg.symbol in current_prices:
                multiplier = 1 if leg.side == "LONG" else -1
                current_price = current_prices[leg.symbol]
                unrealized_pnl = (
                    (current_price - leg.entry_price) * leg.quantity * multiplier
                )
                expected_pnl = (
                    (current_price - leg.expected_entry_price)
                    * leg.quantity
                    * multiplier
                )
                leg_updates.append(
                    (leg.id, unrealized_pnl, leg.realized_pnl, expected_pnl)
                )

        updated_position = await self.position_crud.update_pnl(
            position_id=position_id,
            leg_updates=leg_updates,
        )

        # Update cache with new position data
        if (
            updated_position
            and updated_position.strategy_type in self._active_positions_cache
        ):
            self._active_positions_cache[updated_position.strategy_type][
                position_id
            ] = updated_position

        return updated_position

    async def get_position_summary(self, position_id: Optional[str] = None) -> Dict:
        """Get summary statistics for positions from database.

        Args:
            position_id: Optional filter by position ID

        Returns:
            Dictionary with position statistics
        """
        return await self.position_crud.get_position_summary(position_id)

    async def has_active_position(self, strategy_id: str) -> bool:
        """Check if a strategy has any active positions.

        Args:
            strategy_id: Strategy identifier

        Returns:
            True if strategy has at least one open position
        """
        positions = await self.get_active_positions(strategy_id)
        return len(positions) > 0

    async def _persist_position_update(self, position: Position) -> None:
        """Persist position updates to database and cache.

        Args:
            position: Position with updated PnL values
        """
        leg_updates = [
            (leg.id, leg.unrealized_pnl, leg.realized_pnl, leg.expected_pnl)
            for leg in position.legs
        ]
        await self.position_crud.update_pnl(
            position_id=position.id,
            leg_updates=leg_updates,
        )

        # Update cache with new position data
        if position.strategy_type in self._active_positions_cache:
            self._active_positions_cache[position.strategy_type][position.id] = position
            logger.debug(
                f"Updated position {position.id} in database and cache with new PnL values"
            )
