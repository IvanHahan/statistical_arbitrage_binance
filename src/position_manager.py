"""Position Manager for tracking and managing trading positions.

Single source of truth for position state, providing fast lookups and
integration with strategies and risk management.
"""

from datetime import datetime, timezone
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
        db_pool: Optional[DatabasePool] = None,
        commission_rate: float = 0.0005,
    ):
        """Initialize position manager.

        Args:
            db_pool: Database connection pool
        """
        self.position_crud = PositionCRUD(db_pool) if db_pool else None
        self.commission_rate = commission_rate
        self._active_positions_cache: Dict[str, Dict[str, Position]] = {}

    @property
    def _is_cache_only(self) -> bool:
        """Check if operating in cache-only mode."""
        return self.position_crud is None

    def _calculate_leg_pnl(
        self,
        leg: PositionLeg,
        current_price: Optional[float] = None,
        exit_price: Optional[float] = None,
        expected_exit_price: Optional[float] = None,
    ) -> None:
        """Calculate and update P&L for a position leg.

        Accounts for Binance trading commission of 0.05%.

        Args:
            leg: Position leg to update
            current_price: Current market price for unrealized P&L
            exit_price: Exit price for realized P&L
            expected_exit_price: Expected exit price for expected P&L
        """
        multiplier = 1 if leg.side == "LONG" else -1

        if current_price is not None:
            leg.unrealized_pnl = (
                (current_price - leg.entry_price) * leg.quantity * multiplier
                - leg.entry_price * leg.quantity * self.commission_rate
                - current_price * leg.quantity * self.commission_rate
            )
            leg.expected_pnl = (
                (current_price - leg.expected_entry_price) * leg.quantity * multiplier
                - leg.expected_entry_price * leg.quantity * self.commission_rate
                - current_price * leg.quantity * self.commission_rate
            )

        if exit_price is not None:
            leg.realized_pnl = (
                (exit_price - leg.entry_price) * leg.quantity * multiplier
                - leg.entry_price * leg.quantity * self.commission_rate
                - exit_price * leg.quantity * self.commission_rate
            )
            leg.exit_price = exit_price

        if expected_exit_price is not None:
            leg.expected_pnl = (
                (expected_exit_price - leg.expected_entry_price)
                * leg.quantity
                * multiplier
                - leg.expected_entry_price * leg.quantity * self.commission_rate
                - expected_exit_price * leg.quantity * self.commission_rate
            )
            leg.expected_exit_price = expected_exit_price

    def _find_position_in_cache(self, position_id: str) -> Optional[Position]:
        """Find a position in cache by ID.

        Args:
            position_id: Position identifier

        Returns:
            Position object if found, None otherwise
        """
        for positions_dict in self._active_positions_cache.values():
            if position_id in positions_dict:
                return positions_dict[position_id]
        return None

    def _remove_position_from_cache(self, position_id: str) -> Optional[Position]:
        """Remove a position from cache by ID.

        Args:
            position_id: Position identifier

        Returns:
            Removed position if found, None otherwise
        """
        for positions_dict in self._active_positions_cache.values():
            if position_id in positions_dict:
                return positions_dict.pop(position_id)
        return None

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

        metadata = {
            **signal.metadata,
            "total_latency_ms": execution_result.total_latency_ms,
        }

        if not self._is_cache_only:
            position = await self.position_crud.create(
                position_id=signal.id,
                strategy_type=signal.strategy,
                legs=legs,
                metadata=metadata,
            )
        else:
            # Create position in memory only
            position = Position(
                id=signal.id,
                strategy_type=signal.strategy,
                status="OPEN",
                legs=legs,
                total_unrealized_pnl=sum(leg.expected_pnl for leg in legs),
                total_realized_pnl=0.0,
                total_expected_pnl=sum(leg.expected_pnl for leg in legs),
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
            strategy_id: Strategy identifier

        Returns:
            List of open positions for the strategy
        """
        # Check cache first
        if strategy_type in self._active_positions_cache:
            logger.debug(f"Cache hit for strategy {strategy_type}")
            return list(self._active_positions_cache[strategy_type].values())

        # Cache miss - query database if available
        if self._is_cache_only:
            logger.debug(f"Cache-only mode: no positions for strategy {strategy_type}")
            return []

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
        if self._is_cache_only:
            positions = [
                pos
                for positions_dict in self._active_positions_cache.values()
                for pos in positions_dict.values()
            ]
            logger.debug(
                f"Retrieved {len(positions)} total active positions from cache"
            )
            return positions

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
        if not self._is_cache_only:
            position = await self.position_crud.close_position(
                position_id=position_id,
                exit_prices=exit_prices,
                expected_exit_prices=expected_exit_prices,
                status=status,
            )
        else:
            # Cache-only mode: find and update position
            position = self._remove_position_from_cache(position_id)
            if position:
                # Update leg P&L
                for leg in position.legs:
                    self._calculate_leg_pnl(
                        leg,
                        exit_price=exit_prices.get(leg.id) if exit_prices else None,
                        expected_exit_price=(
                            expected_exit_prices.get(leg.id)
                            if expected_exit_prices
                            else None
                        ),
                    )

                # Update position totals
                position.status = status
                position.total_realized_pnl = sum(
                    leg.realized_pnl for leg in position.legs
                )
                position.total_expected_pnl = sum(
                    leg.expected_pnl for leg in position.legs
                )
                position.total_unrealized_pnl = 0.0
                position.close_time = datetime.now(timezone.utc)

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
        if not self._is_cache_only:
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
            return updated_position
        else:
            # Cache-only mode
            position = self._find_position_in_cache(position_id)
            if not position:
                logger.warning(f"Position {position_id} not found for P&L update")
                return None

            # Update leg P&L
            for leg in position.legs:
                if leg.symbol in current_prices:
                    self._calculate_leg_pnl(
                        leg, current_price=current_prices[leg.symbol]
                    )

            # Update position totals
            position.total_unrealized_pnl = sum(
                leg.unrealized_pnl for leg in position.legs
            )
            position.total_expected_pnl = sum(leg.expected_pnl for leg in position.legs)
            position.updated_at = datetime.now(timezone.utc)
            return position

    async def get_position_summary(self, position_id: Optional[str] = None) -> Dict:
        """Get summary statistics for positions.

        Args:
            position_id: Optional filter by position ID

        Returns:
            Dictionary with position statistics
        """
        if self._is_cache_only:
            positions = [
                pos
                for positions_dict in self._active_positions_cache.values()
                for pos in positions_dict.values()
            ]
            if position_id:
                positions = [p for p in positions if p.id == position_id]

            return {
                "total_positions": len(positions),
                "total_unrealized_pnl": sum(p.total_unrealized_pnl for p in positions),
                "total_realized_pnl": sum(p.total_realized_pnl for p in positions),
                "total_expected_pnl": sum(p.total_expected_pnl for p in positions),
            }

        return await self.position_crud.get_position_summary(position_id)

    def _invalidate_strategy_cache(self, strategy_type: str) -> None:
        """Invalidate in-memory cache for a strategy.

        Args:
            strategy_type: Strategy type identifier
        """
        if strategy_type in self._active_positions_cache:
            del self._active_positions_cache[strategy_type]
            logger.debug(f"Invalidated cache for strategy {strategy_type}")

    async def has_active_position(self, strategy_id: str) -> bool:
        """Check if a strategy has any active positions.

        Args:
            strategy_id: Strategy identifier

        Returns:
            True if strategy has at least one open position
        """
        positions = await self.get_active_positions(strategy_id)
        return len(positions) > 0
