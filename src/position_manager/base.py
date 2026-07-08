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
    - hybrid: For production, uses Redis for live PnL and DB for persistence

    Attributes:
        mode: Position manager mode ('in_memory', 'persistent', or 'hybrid')
        commission_rate: Trading commission rate (default: 0.02%)
    """

    mode: Literal["in_memory", "persistent", "hybrid"] = "hybrid"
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
        multiplier = 1 if leg.side == "LONG" else -1

        if current_price is not None:
            leg.current_price = current_price
            # Commission is paid both on entry and exit, always negative
            commission = (
                (leg.entry_price + current_price) * leg.quantity * self.commission_rate
            )
            leg.unrealized_pnl = (
                current_price - leg.entry_price
            ) * leg.quantity * multiplier - commission
            expected_commission = (
                (leg.expected_entry_price + current_price)
                * leg.quantity
                * self.commission_rate
            )
            leg.expected_pnl = (
                current_price - leg.expected_entry_price
            ) * leg.quantity * multiplier - expected_commission

        if exit_price is not None:
            commission = (
                (leg.entry_price + exit_price) * leg.quantity * self.commission_rate
            )
            leg.realized_pnl = (
                exit_price - leg.entry_price
            ) * leg.quantity * multiplier - commission
            leg.exit_price = exit_price
        else:
            leg.realized_pnl = 0.0
            leg.exit_price = 0

        if expected_exit_price is not None:
            expected_commission = (
                (leg.expected_entry_price + expected_exit_price)
                * leg.quantity
                * self.commission_rate
            )
            leg.expected_pnl = (
                expected_exit_price - leg.expected_entry_price
            ) * leg.quantity * multiplier - expected_commission
            leg.expected_exit_price = expected_exit_price

    def _create_position_from_signal(
        self,
        signal: Signal,
        execution_result: ExecutionResult,
    ) -> Position:
        if not execution_result.success:
            raise ValueError(
                "Cannot create position from failed execution: "
                f"{execution_result.error}"
            )

        # Convert orders to position legs
        legs = []
        for leg, order in zip(signal.legs, execution_result.orders):
            # expected_pnl starts at 0; it becomes a live projection
            # (current_price vs expected_entry_price) during periodic updates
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

    @abstractmethod
    async def create_position(
        self,
        signal: Signal,
        execution_result: ExecutionResult,
    ) -> Optional[Position]:
        pass

    async def get_positions(
        self,
        strategy_type: Optional[str] = None,
        status: Optional[str] = None,
        symbol: Optional[str] = None,
        lookback_days: Optional[int] = None,
    ) -> List[Position]:
        raise NotImplementedError

    async def get_all_active_positions(self) -> List[Position]:
        return await self.get_positions(status="OPEN")

    async def get_all_closed_positions(
        self, lookback_days: Optional[int] = None
    ) -> List[Position]:
        return await self.get_positions(status="CLOSED", lookback_days=lookback_days)

    async def get_active_positions(
        self,
        strategy_type: Optional[str] = None,
        symbol: Optional[str] = None,
        lookback_days: Optional[int] = None,
    ) -> List[Position]:
        return await self.get_positions(
            strategy_type=strategy_type,
            status="OPEN",
            symbol=symbol,
            lookback_days=lookback_days,
        )

    async def get_strategies(self) -> List[str]:
        raise NotImplementedError

    async def get_traded_symbols(self) -> List[str]:
        raise NotImplementedError

    async def get_active_symbols(self) -> List[str]:
        """Retrieve unique symbols from all OPEN position legs.

        Returns:
            List of unique symbol strings with active positions.
        """
        positions = await self.get_all_active_positions()
        symbols = set()
        for pos in positions:
            for leg in pos.legs:
                symbols.add(leg.symbol)
        return list(symbols)

    @abstractmethod
    async def close_position(
        self,
        position_id: str,
        exit_prices: Optional[Dict[str, float]] = None,
        expected_exit_prices: Optional[Dict[str, float]] = None,
        status: str = "CLOSED",
        reason: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> Optional[Position]:
        pass

    @abstractmethod
    async def get_position_summary(self, position_id: Optional[str] = None) -> Dict:
        pass

    @abstractmethod
    async def has_active_position(self, strategy_id: str) -> bool:
        pass

    async def has_active_positions(self) -> bool:
        positions = await self.get_all_active_positions()
        return len(positions) > 0

    async def update_active_positions_by_symbol(
        self,
        symbol: str,
        current_price: float,
    ) -> None:
        positions = await self.get_positions(symbol=symbol, status="OPEN")
        for position in positions:
            current_prices: dict[str, float] = {}
            if position.status == "OPEN":
                for leg in position.legs:
                    if leg.symbol == symbol and leg.status == "OPEN":
                        current_prices[leg.id] = current_price

            await self.update_position_pnl(
                position,
                current_prices=current_prices,
            )

    async def get_position_by_id(self, position_id: str) -> Optional[Position]:
        raise NotImplementedError

    async def update_position_pnl(
        self,
        position: str | Position,
        current_prices: Dict[str, float],
        exit_prices: Dict[str, float] = {},
        expected_exit_prices: Dict[str, float] = {},
    ) -> Optional[Position]:
        resolved = (
            await self.get_position_by_id(position)
            if isinstance(position, str)
            else position
        )
        if resolved is None:
            return None
        position = resolved
        for leg in position.legs:
            price = current_prices.get(leg.id)
            if price is None:
                continue
            self._calculate_leg_pnl(
                leg,
                current_price=price,
                exit_price=exit_prices.get(leg.id),
                expected_exit_price=expected_exit_prices.get(leg.id),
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
