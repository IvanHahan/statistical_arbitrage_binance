"""CRUD operations for Position and PositionLeg objects.

Provides async database operations for managing trading positions and their legs.
"""

import json
from datetime import datetime, timezone
from typing import List, Optional

from loguru import logger

from src.domain import Position, PositionLeg
from src.infra.db import DatabasePool


class PositionCRUD:
    """CRUD operations for Position objects."""

    def __init__(self, db_pool: DatabasePool):
        """Initialize with database pool.

        Args:
            db_pool: DatabasePool instance for database operations
        """
        self.db_pool = db_pool

    async def create(
        self,
        position_id: str,
        strategy_type: str,
        legs: List[PositionLeg],
        metadata: Optional[dict] = None,
    ) -> Position:
        """Create a new position with legs.

        Args:
            strategy_type: Type of strategy (e.g., 'PAIR_ARBITRAGE')
            legs: List of position legs to create
            metadata: Additional metadata for the position

        Returns:
            Created Position object

        Raises:
            asyncpg.PostgresError: If database operation fails
        """
        entry_time = datetime.now(timezone.utc)
        metadata = metadata or {}

        # Calculate initial PnL values
        total_unrealized_pnl = sum(leg.unrealized_pnl for leg in legs)
        total_expected_pnl = sum(leg.expected_pnl for leg in legs)

        async with self.db_pool.acquire() as conn:
            async with conn.transaction():
                # Insert position
                await conn.execute(
                    """
                    INSERT INTO positions (
                        position_id, strategy_type, entry_time,
                        status, total_realized_pnl, total_unrealized_pnl, total_expected_pnl, metadata
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                    """,
                    position_id,
                    strategy_type,
                    entry_time,
                    "OPEN",
                    0.0,
                    total_unrealized_pnl,
                    total_expected_pnl,
                    json.dumps(metadata),
                )

                # Insert position legs
                for leg in legs:
                    await conn.execute(
                        """
                        INSERT INTO position_legs (
                            leg_id, position_id, symbol, side, entry_price, expected_entry_price,
                            quantity, exit_price, realized_pnl, unrealized_pnl, expected_pnl
                        )
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                        """,
                        leg.id,
                        position_id,
                        leg.symbol,
                        leg.side,
                        leg.entry_price,
                        leg.expected_entry_price,
                        leg.quantity,
                        leg.exit_price,
                        leg.realized_pnl,
                        leg.unrealized_pnl,
                        leg.expected_pnl,
                    )
                    # Update leg with generated ID
                    leg.position_id = position_id

        logger.info(
            f"Created position {position_id} for strategy {strategy_type} with {len(legs)} legs"
        )

        return Position(
            id=position_id,
            strategy_type=strategy_type,
            legs=legs,
            entry_time=entry_time,
            close_time=None,
            status="OPEN",
            total_realized_pnl=0.0,
            total_unrealized_pnl=total_unrealized_pnl,
            total_expected_pnl=total_expected_pnl,
            metadata=metadata,
        )

    async def get_by_id(self, position_id: str) -> Optional[Position]:
        """Retrieve a position by ID with all legs.

        Args:
            position_id: Unique identifier of the position

        Returns:
            Position object if found, None otherwise
        """
        async with self.db_pool.acquire() as conn:
            # Fetch position
            row = await conn.fetchrow(
                """
                SELECT position_id, strategy_type, entry_time,
                       close_time, status, total_realized_pnl, total_unrealized_pnl, total_expected_pnl,
                       metadata
                FROM positions
                WHERE position_id = $1
                """,
                position_id,
            )

            if not row:
                return None

            # Fetch position legs
            leg_rows = await conn.fetch(
                """
                SELECT leg_id, position_id, symbol, side, entry_price,
                       quantity, exit_price, realized_pnl, unrealized_pnl,
                       expected_pnl, expected_exit_price, expected_entry_price
                FROM position_legs
                WHERE position_id = $1
                ORDER BY leg_id
                """,
                position_id,
            )

            legs = [
                PositionLeg(
                    id=leg_row["leg_id"],
                    position_id=leg_row["position_id"],
                    symbol=leg_row["symbol"],
                    side=leg_row["side"],
                    entry_price=leg_row["entry_price"],
                    quantity=leg_row["quantity"],
                    exit_price=leg_row["exit_price"],
                    realized_pnl=leg_row["realized_pnl"],
                    unrealized_pnl=leg_row["unrealized_pnl"],
                    expected_pnl=leg_row["expected_pnl"],
                    expected_exit_price=leg_row["expected_exit_price"],
                    expected_entry_price=leg_row["expected_entry_price"],
                )
                for leg_row in leg_rows
            ]

            return Position(
                id=row["position_id"],
                strategy_type=row["strategy_type"],
                legs=legs,
                entry_time=row["entry_time"],
                close_time=row["close_time"],
                status=row["status"],
                total_realized_pnl=row["total_realized_pnl"],
                total_unrealized_pnl=row["total_unrealized_pnl"],
                total_expected_pnl=row["total_expected_pnl"],
                metadata=(
                    json.loads(row["metadata"])
                    if isinstance(row["metadata"], str)
                    else row["metadata"]
                ),
            )

    async def get_strategies(self) -> List[str]:
        """Retrieve all unique strategy types from positions.

        Returns:
            List of unique strategy type strings
        """
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT DISTINCT strategy_type
                FROM positions
                """
            )

            return [row["strategy_type"] for row in rows]

    async def get_traded_symbols(self) -> List[str]:
        """Retrieve all unique trading symbols from position legs.

        Returns:
            List of unique trading symbol strings
        """
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT DISTINCT symbol
                FROM position_legs
                """
            )

            return [row["symbol"] for row in rows]

    async def get_by_symbol(
        self, symbol: str, status: Optional[str] = None
    ) -> List[Position]:
        """Retrieve all positions containing a specific symbol, optionally filtered by status.

        Args:
            symbol: Trading symbol to filter positions
            status: Optional status filter ('OPEN', 'CLOSED', 'FAILED')

        Returns:
            List of Position objects containing the symbol
        """
        async with self.db_pool.acquire() as conn:
            # Fetch position IDs containing the symbol
            position_id_rows = await conn.fetch(
                """
                SELECT DISTINCT position_id
                FROM position_legs
                WHERE symbol = $1
                """,
                symbol,
            )

            positions = []
            for row in position_id_rows:
                position = await self.get_by_id(row["position_id"])
                if position and (status is None or position.status == status):
                    positions.append(position)

            return positions

    async def get_by_strategy(
        self, strategy_type: str, status: Optional[str] = None
    ) -> List[Position]:
        """Retrieve all positions for a strategy.

        Args:
            status: Optional status filter ('OPEN', 'CLOSED', 'FAILED')

        Returns:
            List of Position objects
        """
        query = """
            SELECT position_id, strategy_type, entry_time,
                   close_time, status, total_realized_pnl, total_unrealized_pnl, total_expected_pnl,
                   metadata
            FROM positions
            WHERE strategy_type = $1
        """
        params = [strategy_type]

        if status:
            query += " AND status = $2"
            params.append(status)

        query += " ORDER BY entry_time DESC"

        async with self.db_pool.acquire() as conn:
            try:
                rows = await conn.fetch(query, *params)
            except Exception as e:
                logger.error(
                    f"Error fetching positions for strategy {strategy_type}: {e}"
                )
                raise

            positions = []
            for row in rows:
                # Fetch legs for each position
                leg_rows = await conn.fetch(
                    """
                    SELECT leg_id, position_id, symbol, side, entry_price,
                           quantity, exit_price, realized_pnl, unrealized_pnl, 
                           expected_pnl, expected_exit_price, expected_entry_price
                    FROM position_legs
                    WHERE position_id = $1
                    ORDER BY leg_id
                    """,
                    row["position_id"],
                )

                legs = [
                    PositionLeg(
                        id=leg_row["leg_id"],
                        position_id=leg_row["position_id"],
                        symbol=leg_row["symbol"],
                        side=leg_row["side"],
                        entry_price=leg_row["entry_price"],
                        quantity=leg_row["quantity"],
                        exit_price=leg_row["exit_price"],
                        realized_pnl=leg_row["realized_pnl"],
                        unrealized_pnl=leg_row["unrealized_pnl"],
                        expected_pnl=leg_row["expected_pnl"],
                        expected_exit_price=leg_row["expected_exit_price"],
                        expected_entry_price=leg_row["expected_entry_price"],
                    )
                    for leg_row in leg_rows
                ]

                positions.append(
                    Position(
                        id=row["position_id"],
                        strategy_type=row["strategy_type"],
                        legs=legs,
                        entry_time=row["entry_time"],
                        close_time=row["close_time"],
                        status=row["status"],
                        total_realized_pnl=row["total_realized_pnl"],
                        total_unrealized_pnl=row["total_unrealized_pnl"],
                        total_expected_pnl=row["total_expected_pnl"],
                        metadata=(
                            json.loads(row["metadata"])
                            if isinstance(row["metadata"], str)
                            else row["metadata"]
                        ),
                    )
                )

            return positions

    async def get_positions_with_status(self, status: str) -> List[Position]:
        """Retrieve all open positions across all strategies.

        Returns:
            List of open Position objects
        """
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT position_id, strategy_type, entry_time,
                       close_time, status, total_realized_pnl, total_unrealized_pnl,
                       total_expected_pnl,
                       metadata
                FROM positions
                WHERE status = $1
                ORDER BY entry_time DESC
                """,
                status,
            )

            positions = []
            for row in rows:
                # Fetch legs for each position
                leg_rows = await conn.fetch(
                    """
                    SELECT leg_id, position_id, symbol, side, entry_price,
                           quantity, exit_price, realized_pnl, unrealized_pnl,
                            expected_pnl, expected_exit_price, expected_entry_price
                    FROM position_legs
                    WHERE position_id = $1
                    ORDER BY leg_id
                    """,
                    row["position_id"],
                )

                legs = [
                    PositionLeg(
                        id=leg_row["leg_id"],
                        position_id=leg_row["position_id"],
                        symbol=leg_row["symbol"],
                        side=leg_row["side"],
                        entry_price=leg_row["entry_price"],
                        quantity=leg_row["quantity"],
                        exit_price=leg_row["exit_price"],
                        realized_pnl=leg_row["realized_pnl"],
                        unrealized_pnl=leg_row["unrealized_pnl"],
                        expected_pnl=leg_row["expected_pnl"],
                        expected_exit_price=leg_row["expected_exit_price"],
                        expected_entry_price=leg_row["expected_entry_price"],
                    )
                    for leg_row in leg_rows
                ]

                positions.append(
                    Position(
                        id=row["position_id"],
                        strategy_type=row["strategy_type"],
                        legs=legs,
                        entry_time=row["entry_time"],
                        close_time=row["close_time"],
                        status=row["status"],
                        total_realized_pnl=row["total_realized_pnl"],
                        total_unrealized_pnl=row["total_unrealized_pnl"],
                        total_expected_pnl=row["total_expected_pnl"],
                        metadata=(
                            json.loads(row["metadata"])
                            if isinstance(row["metadata"], str)
                            else row["metadata"]
                        ),
                    )
                )

            return positions

    async def update_pnl(
        self,
        position_id: str,
        leg_updates: Optional[List[tuple[str, float, float, float]]] = None,
    ) -> Optional[Position]:
        """Update PnL for a position and its legs.

        Args:
            position_id: Unique identifier of the position
            leg_updates: List of tuples (leg_id, unrealized_pnl, realized_pnl, expected_pnl)

        Returns:
            Updated Position object if found, None otherwise
        """
        async with self.db_pool.acquire() as conn:
            async with conn.transaction():
                # Update legs if provided
                if leg_updates:
                    for (
                        leg_id,
                        unrealized_pnl,
                        realized_pnl,
                        expected_pnl,
                    ) in leg_updates:
                        await conn.execute(
                            """
                            UPDATE position_legs
                            SET unrealized_pnl = $1, realized_pnl = $2, expected_pnl = $3
                            WHERE leg_id = $4 AND position_id = $5
                            """,
                            unrealized_pnl,
                            realized_pnl,
                            expected_pnl,
                            leg_id,
                            position_id,
                        )

                # Recalculate total PnL from legs
                pnl_row = await conn.fetchrow(
                    """
                    SELECT
                        COALESCE(SUM(unrealized_pnl), 0) as total_unrealized,
                        COALESCE(SUM(realized_pnl), 0) as total_realized,
                        COALESCE(SUM(expected_pnl), 0) as total_expected
                    FROM position_legs
                    WHERE position_id = $1
                    """,
                    position_id,
                )

                # Update position totals
                await conn.execute(
                    """
                    UPDATE positions
                    SET total_unrealized_pnl = $1, total_realized_pnl = $2, total_expected_pnl = $3
                    WHERE position_id = $4
                    """,
                    pnl_row["total_unrealized"],
                    pnl_row["total_realized"],
                    pnl_row["total_expected"],
                    position_id,
                )

        return await self.get_by_id(position_id)

    async def close_position(
        self,
        position_id: str,
        exit_prices: Optional[dict[str, float]] = None,
        expected_exit_prices: Optional[dict[str, float]] = None,
        status: str = "CLOSED",
        metadata: Optional[dict] = None,
    ) -> Optional[Position]:
        """Close a position and update final PnL.

        Args:
            position_id: Unique identifier of the position
            exit_prices: Optional dict mapping leg_id to exit_price
            expected_exit_prices: Optional dict mapping leg_id to expected_exit_price
            status: Final status ('CLOSED' or 'FAILED')
            metadata: Optional metadata to merge with existing position metadata

        Returns:
            Updated Position object if found, None otherwise
        """
        close_time = datetime.now(timezone.utc)

        async with self.db_pool.acquire() as conn:
            async with conn.transaction():
                # Fetch current metadata if we need to merge
                if metadata:
                    current_row = await conn.fetchrow(
                        "SELECT metadata FROM positions WHERE position_id = $1",
                        position_id,
                    )
                    if current_row:
                        current_metadata = (
                            json.loads(current_row["metadata"])
                            if isinstance(current_row["metadata"], str)
                            else current_row["metadata"]
                        ) or {}
                        current_metadata.update(metadata)
                        metadata = current_metadata

                if exit_prices:
                    for leg_id, exit_price in exit_prices.items():
                        await conn.execute(
                            """
                            UPDATE position_legs
                            SET exit_price = $1
                            WHERE leg_id = $2 AND position_id = $3
                            """,
                            exit_price,
                            leg_id,
                            position_id,
                        )

                if expected_exit_prices:
                    for leg_id, expected_exit_price in expected_exit_prices.items():
                        await conn.execute(
                            """
                            UPDATE position_legs
                            SET expected_exit_price = $1
                            WHERE leg_id = $2 AND position_id = $3
                            """,
                            expected_exit_price,
                            leg_id,
                            position_id,
                        )

                # Update position status and close time
                await conn.execute(
                    """
                    UPDATE positions
                    SET status = $1,
                        close_time = $2,
                        total_unrealized_pnl = 0,
                        metadata = $3
                    WHERE position_id = $4
                    """,
                    status,
                    close_time,
                    json.dumps(metadata) if metadata else None,
                    position_id,
                )

        logger.info(f"Closed position {position_id} with status {status}")
        return await self.get_by_id(position_id)

    async def delete(self, position_id: str) -> bool:
        """Delete a position and all its legs.

        Args:
            position_id: Unique identifier of the position

        Returns:
            True if deleted, False if not found
        """
        async with self.db_pool.acquire() as conn:
            async with conn.transaction():
                # Delete legs first (foreign key constraint)
                await conn.execute(
                    """
                    DELETE FROM position_legs
                    WHERE position_id = $1
                    """,
                    position_id,
                )

                # Delete position
                result = await conn.execute(
                    """
                    DELETE FROM positions
                    WHERE position_id = $1
                    """,
                    position_id,
                )

                # Check if any rows were deleted
                deleted = result.split()[-1] != "0"

        if deleted:
            logger.info(f"Deleted position {position_id}")
        else:
            logger.warning(f"Position {position_id} not found for deletion")

        return deleted

    async def get_position_summary(self, position_id: Optional[str] = None) -> dict:
        """Get summary statistics for positions.

        Args:
            position_id: Optional filter by position
        Returns:
            Dictionary with position statistics
        """
        query = """
            SELECT
                COUNT(*) as total_positions,
                COUNT(*) FILTER (WHERE status = 'OPEN') as open_positions,
                COUNT(*) FILTER (WHERE status = 'CLOSED') as closed_positions,
                COUNT(*) FILTER (WHERE status = 'FAILED') as failed_positions,
                COALESCE(SUM(total_realized_pnl), 0) as total_realized_pnl,
                COALESCE(SUM(total_unrealized_pnl), 0) as total_unrealized_pnl,
                COALESCE(AVG(total_realized_pnl) FILTER (WHERE status = 'CLOSED'), 0) as avg_realized_pnl
            FROM positions
        """
        params = []

        if position_id:
            query += " WHERE position_id = $1"
            params.append(position_id)

        async with self.db_pool.acquire() as conn:
            row = await conn.fetchrow(query, *params)

            return {
                "total_positions": row["total_positions"],
                "open_positions": row["open_positions"],
                "closed_positions": row["closed_positions"],
                "failed_positions": row["failed_positions"],
                "total_realized_pnl": float(row["total_realized_pnl"]),
                "total_unrealized_pnl": float(row["total_unrealized_pnl"]),
                "avg_realized_pnl": float(row["avg_realized_pnl"]),
            }
