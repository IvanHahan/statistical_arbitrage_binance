"""In-memory position manager for backtesting and simulations."""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, cast

from loguru import logger

from src.domain import ExecutionResult, Position, Signal
from src.position_manager.base import BasePositionManager


class InMemoryPositionManager(BasePositionManager):
    """In-memory position manager for backtesting and simulations.

    Stores all positions in memory without database persistence.
    """

    def __init__(self, commission_rate: float = 0.0002):
        """Initialize in-memory position manager.

        Args:
            commission_rate: Trading commission rate (default: 0.02%)
        """
        super().__init__(commission_rate)
        self._active_positions_cache: Dict[str, Dict[str, Position]] = {}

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
    ) -> Optional[Position]:
        """Create a new position in memory.

        Args:
            signal: Trading signal
            execution_result: Execution result from exchange

        Returns:
            Created Position object, or None if any leg has entry_price=0
            (defensive guard, see T-032).
        """
        position = self._create_position_from_signal(signal, execution_result)

        corrupt_legs = [leg.symbol for leg in position.legs if leg.entry_price == 0]
        if corrupt_legs:
            logger.error(
                f"Refusing to persist in-memory position {position.id}: "
                f"legs with entry_price=0: {corrupt_legs}."
            )
            return None

        # Add to cache
        if signal.strategy not in self._active_positions_cache:
            self._active_positions_cache[signal.strategy] = {}
        self._active_positions_cache[signal.strategy][position.id] = position

        return position

    async def get_active_positions(
        self,
        strategy_type: Optional[str] = None,
        symbol: Optional[str] = None,
        lookback_days: Optional[int] = None,
    ) -> List[Position]:
        """Get all active positions for a strategy from memory.

        Args:
            strategy_type: Strategy type identifier

        Returns:
            List of open positions for the strategy
        """
        if strategy_type and strategy_type in self._active_positions_cache:
            return list(self._active_positions_cache[strategy_type].values())
        return []

    async def get_all_active_positions(self) -> List[Position]:
        """Get all active positions across all strategies from memory.

        Returns:
            List of all open positions
        """
        positions = [
            pos
            for positions_dict in self._active_positions_cache.values()
            for pos in positions_dict.values()
        ]
        logger.debug(f"Retrieved {len(positions)} total active positions from cache")
        return positions

    async def get_active_positions_with_symbol(self, symbol: str) -> List[Position]:
        """Get all active positions containing a specific symbol from memory.

        Args:
            symbol: Trading symbol to filter by

        Returns:
            List of open positions containing the symbol
        """
        all_positions = await self.get_all_active_positions()
        positions_with_symbol = [
            pos
            for pos in all_positions
            if any(leg.symbol == symbol for leg in pos.legs)
        ]
        logger.debug(
            f"Retrieved {len(positions_with_symbol)} active positions "
            f"containing {symbol}"
        )
        return positions_with_symbol

    async def close_position(
        self,
        position_id: str,
        exit_prices: Optional[Dict[str, float]] = None,
        expected_exit_prices: Optional[Dict[str, float]] = None,
        status: str = "CLOSED",
        reason: Optional[str] = None,
        metadata: Optional[dict] = None,
        # status narrowed to Literal["CLOSED", "FAILED"] at runtime via close_position
    ) -> Optional[Position]:
        """Close a position in memory and calculate final P&L.

        Args:
            position_id: Position identifier
            exit_prices: Optional dict mapping leg_id to exit_price
            expected_exit_prices: Optional dict mapping leg_id to expected exit price
            status: Final status ('CLOSED' or 'FAILED')

        Returns:
            Updated Position object if found, None otherwise
        """
        position = self._remove_position_from_cache(position_id)
        if not position:
            return None
        position.metadata["reason"] = reason or "N/A"
        if metadata:
            position.metadata.update(metadata)

        # Update leg P&L
        for leg in position.legs:
            self._calculate_leg_pnl(
                leg,
                exit_price=exit_prices.get(leg.id) if exit_prices else None,
                expected_exit_price=(
                    expected_exit_prices.get(leg.id) if expected_exit_prices else None
                ),
            )

        # Update position totals
        position.status = cast(Any, status)
        position.total_realized_pnl = sum(leg.realized_pnl for leg in position.legs)
        position.total_expected_pnl = sum(leg.expected_pnl for leg in position.legs)
        position.total_unrealized_pnl = 0.0
        position.close_time = datetime.now(timezone.utc)

        logger.info(
            f"Closed position {position_id} with profit: "
            f"{position.total_realized_pnl} and expected profit: "
            f"{position.total_expected_pnl}. "
            f"Reason {position.metadata.get('reason', 'N/A')}"
        )

        return position

    async def update_position_pnl(
        self,
        position: str | Position,
        current_prices: Dict[str, float],
        exit_prices: Dict[str, float] = {},
        expected_exit_prices: Dict[str, float] = {},
    ) -> Optional[Position]:
        """Update unrealized P&L for a position in memory.

        Args:
            position: Position object or position identifier
            current_prices: Dict mapping symbol to current price

        Returns:
            Updated Position object if found, None otherwise
        """
        position_id = position if isinstance(position, str) else position.id
        pos = self._find_position_in_cache(position_id)
        if not pos:
            logger.warning(f"Position {position_id} not found for P&L update")
            return None

        # Update leg P&L
        for leg in pos.legs:
            price = current_prices.get(leg.id) or current_prices.get(leg.symbol)
            if price is not None:
                self._calculate_leg_pnl(
                    leg,
                    current_price=price,
                    exit_price=exit_prices.get(leg.id),
                    expected_exit_price=expected_exit_prices.get(leg.id),
                )

        # Update position totals
        pos.total_unrealized_pnl = sum(leg.unrealized_pnl for leg in pos.legs)
        pos.total_expected_pnl = sum(leg.expected_pnl for leg in pos.legs)
        return pos

    async def get_position_summary(self, position_id: Optional[str] = None) -> Dict:
        """Get summary statistics for positions in memory.

        Args:
            position_id: Optional filter by position ID

        Returns:
            Dictionary with position statistics
        """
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

    async def has_active_position(self, strategy_id: str) -> bool:
        """Check if a strategy has any active positions in memory.

        Args:
            strategy_id: Strategy identifier

        Returns:
            True if strategy has at least one open position
        """
        positions = await self.get_active_positions(strategy_id)
        return len(positions) > 0

    async def _persist_position_update(self, position: Position) -> None:
        """Persist position updates to in-memory cache.

        Args:
            position: Position with updated PnL values
        """
        # Defensive check: reject updates for closed positions
        # This prevents race conditions where PositionMonitor tries to update a position
        # that TradeManager just closed
        if position.status != "OPEN":
            logger.debug(
                f"Skipped PnL update for non-OPEN position {position.id} "
                f"(status={position.status})"
            )
            return

        if position.strategy_type in self._active_positions_cache:
            self._active_positions_cache[position.strategy_type][position.id] = position
            logger.debug(f"Updated position {position.id} in cache with new PnL values")
