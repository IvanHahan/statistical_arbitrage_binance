"""Base position manager with common P&L calculation logic."""

from abc import ABC, abstractmethod
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel

from src.domain import ExecutionResult, Position, PositionLeg, Signal


class PositionManagerConfig(BaseModel):
    """Configuration for the PositionManager.

    Controls position tracking behavior:
    - in_memory: For backtesting and simulations, stores positions in RAM
    - persistent: For production, persists positions to PostgreSQL database

    Attributes:
        mode: Position manager mode ('in_memory' or 'persistent')
        commission_rate: Trading commission rate (default: 0.02%)
    """

    mode: Literal["in_memory", "persistent"] = "persistent"
    commission_rate: float = 0.0005


class BasePositionManager(ABC):
    """Abstract base class for position managers.

    Responsibilities:
    - Track active positions per strategy
    - Create positions from execution results
    - Provide fast lookups for validators and risk managers
    """

    def __init__(self, commission_rate: float = 0.0002):
        """Initialize base position manager.

        Args:
            commission_rate: Trading commission rate (default: 0.02%)
        """
        self.commission_rate = commission_rate

    def _calculate_leg_pnl(
        self,
        leg: PositionLeg,
        current_price: Optional[float] = None,
        exit_price: Optional[float] = None,
        expected_exit_price: Optional[float] = None,
    ) -> None:
        """Calculate and update P&L for a position leg.

        Accounts for Binance trading commission.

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

    def _create_position_from_signal(
        self,
        signal: Signal,
        execution_result: ExecutionResult,
    ) -> Position:
        """Create a Position object from signal and execution result.

        Args:
            signal: Trading signal
            execution_result: Execution result from exchange

        Returns:
            Position object (not persisted)
        """
        if not execution_result.success:
            raise ValueError(
                f"Cannot create position from failed execution: {execution_result.error}"
            )

        # Convert orders to position legs
        legs = []
        for leg, order in zip(signal.legs, execution_result.orders):
            multiplier = 1 if order.side == "BUY" else -1
            # Initial expected_pnl represents entry slippage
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

    @abstractmethod
    async def create_position(
        self,
        signal: Signal,
        execution_result: ExecutionResult,
    ) -> Position:
        """Create a new position from signal and execution result.

        Args:
            signal: Trading signal
            execution_result: Execution result from exchange

        Returns:
            Created Position object
        """
        pass

    @abstractmethod
    async def get_active_positions(self, strategy_type: str) -> List[Position]:
        """Get all active positions for a strategy.

        Args:
            strategy_type: Strategy type identifier

        Returns:
            List of open positions for the strategy
        """
        pass

    @abstractmethod
    async def get_all_active_positions(self) -> List[Position]:
        """Get all active positions across all strategies.

        Returns:
            List of all open positions
        """
        pass

    @abstractmethod
    async def get_active_positions_with_symbol(self, symbol: str) -> List[Position]:
        """Get all active positions containing a specific symbol.

        Args:
            symbol: Trading symbol to filter by

        Returns:
            List of open positions containing the symbol
        """
        pass

    @abstractmethod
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
            expected_exit_prices: Optional dict mapping leg_id to expected exit price
            status: Final status ('CLOSED' or 'FAILED')

        Returns:
            Updated Position object if found, None otherwise
        """
        pass

    @abstractmethod
    async def get_position_summary(self, position_id: Optional[str] = None) -> Dict:
        """Get summary statistics for positions.

        Args:
            position_id: Optional filter by position ID

        Returns:
            Dictionary with position statistics
        """
        pass

    @abstractmethod
    async def has_active_position(self, strategy_id: str) -> bool:
        """Check if a strategy has any active positions.

        Args:
            strategy_id: Strategy identifier

        Returns:
            True if strategy has at least one open position
        """
        pass

    async def update_active_positions_by_symbol(
        self,
        symbol: str,
        current_price: float,
    ) -> int:
        positions = await self.get_active_positions_with_symbol(symbol)
        for position in positions:
            current_prices = dict()
            if position.status == "OPEN":
                for leg in position.legs:
                    if leg.symbol == symbol and leg.status == "OPEN":
                        current_prices[leg.id] = current_price

            position = await self.update_position_pnl(
                position,
                current_prices=current_prices,
            )

    async def get_position_by_id(self, position_id: str) -> Position:
        pass

    async def update_position_pnl(
        self,
        position: str | Position,
        current_prices: Dict[str, float],
        exit_prices: Dict[str, float] = {},
        expected_exit_prices: Dict[str, float] = {},
    ) -> Optional[Position]:
        position = (
            await self.get_position_by_id(position)
            if isinstance(position, str)
            else position
        )
        for leg in position.legs:
            price = current_prices.get(leg.id)
            if price is None:
                continue
            self._calculate_leg_pnl(
                leg,
                current_price=price,
                exit_price=exit_prices.get(leg.id, price),
                expected_exit_price=expected_exit_prices.get(leg.id, price),
            )
        # Update position-level P&L aggregates
        position.total_unrealized_pnl = sum(leg.unrealized_pnl for leg in position.legs)
        position.total_expected_pnl = sum(leg.expected_pnl for leg in position.legs)

        # Persist the updated position
        await self._persist_position_update(position)
        return position

    @abstractmethod
    async def _persist_position_update(self, position: Position) -> None:
        """Persist position updates to storage.

        Args:
            position: Position with updated PnL values
        """
        pass
