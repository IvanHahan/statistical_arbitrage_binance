"""Persistent position manager with database storage."""

from typing import Dict, List, Optional

from loguru import logger

from src.data_operations.positions import PositionCRUD
from src.domain import ExecutionResult, Position, PositionLeg, Signal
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
        super().__init__(commission_rate)
        self.position_crud = PositionCRUD(db_pool)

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

        return position

    async def get_active_positions(self, strategy_type: str) -> List[Position]:
        positions = await self.position_crud.get_by_strategy(
            strategy_type=strategy_type,
            status="OPEN",
        )

        logger.debug(
            f"Retrieved {len(positions)} active positions for strategy {strategy_type} (refreshed from DB)"
        )
        return positions

    async def get_all_active_positions(self) -> List[Position]:
        positions = await self.position_crud.get_open_positions()

        # Replace the internal cache atomically
        self._all_positions_cache = positions

        logger.debug(
            f"Retrieved {len(positions)} total active positions and refreshed cache"
        )
        return positions

    async def get_active_positions_with_symbol(self, symbol: str) -> List[Position]:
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
        await self.update_position_pnl(position_id, exit_prices or {})
        position = await self.position_crud.close_position(
            position_id=position_id,
            expected_exit_prices=expected_exit_prices,
            status=status,
            metadata={"reason": reason or "N/A"},
        )
        logger.info(
            f"Closed position {position_id} with profit: {position.total_realized_pnl} and expected profit: {position.total_expected_pnl}. Reason {position.metadata.get('reason', 'N/A') }"
        )

        return position

    async def update_position_pnl(
        self,
        position_id: str,
        current_prices: Dict[str, float],
    ) -> Optional[Position]:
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

    async def get_position_summary(self, position_id: Optional[str] = None) -> Dict:
        return await self.position_crud.get_position_summary(position_id)

    async def has_active_position(self, strategy_id: str) -> bool:
        positions = await self.get_active_positions(strategy_id)
        return len(positions) > 0

    async def _persist_position_update(self, position: Position) -> None:
        leg_updates = [
            (leg.id, leg.unrealized_pnl, leg.realized_pnl, leg.expected_pnl)
            for leg in position.legs
        ]
        await self.position_crud.update_pnl(
            position_id=position.id,
            leg_updates=leg_updates,
        )
