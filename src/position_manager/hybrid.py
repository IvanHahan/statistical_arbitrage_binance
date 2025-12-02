"""Hybrid position manager with Redis for live PnL and database for persistence.

Architecture Overview
=====================

The HybridPositionManager implements a two-layer architecture for position management:

1. **Live Layer (Redis)**:
   - Stores frequently-updated unrealized PnL values
   - Fast reads/writes without database I/O
   - Automatic TTL expiration (24h by default)
   - Used for: real-time position monitoring, risk checks

2. **Persistent Layer (PostgreSQL)**:
   - Stores position lifecycle events (creation, closure)
   - Stores finalized PnL when positions close
   - Source of truth for historical data and audit trail
   - Used for: position creation, closing, historical queries

Data Flow
=========

**Position Creation:**
  Signal → ExecutionResult → create_position()
  ├─ Create position record in PostgreSQL
  └─ Initialize PnL in Redis

**PnL Updates (from RiskManager):**
  TickData → RiskManager.on_tick()
  ├─ Call: position_manager.update_active_positions_by_symbol()
  ├─ Get positions: fetch from DB + merge Redis PnL (latest values)
  ├─ Calculate new PnL: update_position_pnl()
  └─ Persist: store ONLY in Redis (_persist_position_update)
     ✗ NOT written to database (avoids write storms)

**Position Closure:**
  FORCE_CLOSE Signal → TradeManager.execute()
  ├─ Execute exit orders
  ├─ Update final PnL: update_position_pnl() → Redis
  ├─ Close in DB: position_manager.close_position()
  │  ├─ Write final realized_pnl to PostgreSQL
  │  ├─ Update position.status = "CLOSED"
  │  └─ Clean up Redis PnL data
  └─ Audit trail complete in PostgreSQL

**Position Retrieval (for monitoring):**
  Risk checks / Validators
  ├─ get_active_positions() or get_position_by_id()
  ├─ Fetch from PostgreSQL (master copy)
  ├─ Merge with Redis (live PnL values)
  └─ Return combined view to caller

Benefits
========

✓ No database write storms: PnL updates bypass DB, only Redis writes
✓ Real-time accuracy: Latest PnL always available from Redis
✓ Persistent audit trail: All critical events logged in PostgreSQL
✓ High availability: Redis failure doesn't block position tracking (DB fallback)
✓ Cost efficient: Massive reduction in database I/O operations

Trade-offs
==========

- Redis downtime: PnL updates won't persist, but DB remains accurate
- Memory overhead: PnL stored in both layers during position lifecycle
- Data consistency: Brief lag if querying after Redis restart (uses DB values)
"""

import json
from typing import Dict, List, Optional

from loguru import logger

from src.data_operations.positions import PositionCRUD
from src.domain import ExecutionResult, Position, Signal
from src.infra.db import DatabasePool
from src.infra.redis_client import RedisClient
from src.position_manager.base import BasePositionManager


class HybridPositionManager(BasePositionManager):
    """Hybrid position manager with Redis live layer and DB persistent layer.

    PnL updates go to Redis for fast, frequent updates.
    Position creation and closing persist to the database.
    When retrieving positions, live PnL from Redis is merged with DB data.
    """

    # Redis key prefixes
    POSITION_PNL_PREFIX = "position:pnl:"
    LEG_PNL_PREFIX = "position:leg:pnl:"
    ACTIVE_POSITIONS_SET = "positions:active"

    def __init__(
        self,
        db_pool: DatabasePool,
        redis_client: RedisClient,
        commission_rate: float = 0.0002,
        pnl_ttl_seconds: int = 86400,  # 24 hours TTL for PnL data
    ):
        """Initialize hybrid position manager.

        Args:
            db_pool: Database pool for persistent storage
            redis_client: Redis client for live PnL storage
            commission_rate: Trading commission rate
            pnl_ttl_seconds: TTL for PnL data in Redis (default 24h)
        """
        super().__init__(commission_rate)
        self.position_crud = PositionCRUD(db_pool)
        self.redis = redis_client
        self.pnl_ttl = pnl_ttl_seconds

        # In-memory cache for active positions (refreshed from DB)
        self._positions_cache: Dict[str, Position] = {}

    def _position_pnl_key(self, position_id: str) -> str:
        """Get Redis key for position-level PnL."""
        return f"{self.POSITION_PNL_PREFIX}{position_id}"

    def _leg_pnl_key(self, leg_id: str) -> str:
        """Get Redis key for leg-level PnL."""
        return f"{self.LEG_PNL_PREFIX}{leg_id}"

    async def _store_pnl_in_redis(self, position: Position) -> None:
        """Store position and leg PnL values in Redis.

        Args:
            position: Position with updated PnL values
        """
        if not self.redis.is_connected:
            logger.warning("Redis not connected, PnL not stored in live layer")
            return

        try:
            # Store position-level PnL
            position_pnl_data = {
                "total_unrealized_pnl": position.total_unrealized_pnl,
                "total_expected_pnl": position.total_expected_pnl,
            }
            await self.redis.set(
                self._position_pnl_key(position.id),
                json.dumps(position_pnl_data),
                ex=self.pnl_ttl,
            )

            # Store leg-level PnL
            for leg in position.legs:
                leg_pnl_data = {
                    "unrealized_pnl": leg.unrealized_pnl,
                    "expected_pnl": leg.expected_pnl,
                }
                await self.redis.set(
                    self._leg_pnl_key(leg.id),
                    json.dumps(leg_pnl_data),
                    ex=self.pnl_ttl,
                )

            logger.debug(f"Stored PnL in Redis for position {position.id}")

        except Exception as e:
            logger.error(f"Failed to store PnL in Redis: {e}")

    async def _load_pnl_from_redis(self, position: Position) -> Position:
        """Load live PnL values from Redis and merge with position.

        Args:
            position: Position to update with Redis PnL data

        Returns:
            Position with merged PnL values from Redis
        """
        if not self.redis.is_connected:
            return position

        try:
            # Load position-level PnL
            position_pnl_json = await self.redis.get(
                self._position_pnl_key(position.id)
            )

            if position_pnl_json:
                position_pnl = json.loads(position_pnl_json)
                position.total_unrealized_pnl = position_pnl.get(
                    "total_unrealized_pnl", position.total_unrealized_pnl
                )
                position.total_expected_pnl = position_pnl.get(
                    "total_expected_pnl", position.total_expected_pnl
                )

            # Load leg-level PnL
            for leg in position.legs:
                leg_pnl_json = await self.redis.get(self._leg_pnl_key(leg.id))
                if leg_pnl_json:
                    leg_pnl = json.loads(leg_pnl_json)
                    leg.unrealized_pnl = leg_pnl.get(
                        "unrealized_pnl", leg.unrealized_pnl
                    )
                    leg.expected_pnl = leg_pnl.get("expected_pnl", leg.expected_pnl)

        except Exception as e:
            logger.error(f"Failed to load PnL from Redis: {e}")

        return position

    async def _cleanup_redis_pnl(self, position: Position) -> None:
        """Remove PnL data from Redis when position is closed.

        Args:
            position: Position being closed
        """
        if not self.redis.is_connected or not self.redis.client:
            return

        try:
            # Delete position-level PnL
            await self.redis.client.delete(self._position_pnl_key(position.id))

            # Delete leg-level PnL
            for leg in position.legs:
                await self.redis.client.delete(self._leg_pnl_key(leg.id))

            logger.debug(f"Cleaned up Redis PnL data for position {position.id}")

        except Exception as e:
            logger.error(f"Failed to cleanup Redis PnL: {e}")

    async def create_position(
        self,
        signal: Signal,
        execution_result: ExecutionResult,
    ) -> Position:
        position = self._create_position_from_signal(signal, execution_result)

        # Calculate initial PnL (entry slippage) using entry prices as current prices
        for leg in position.legs:
            self._calculate_leg_pnl(leg, current_price=leg.entry_price)

        # Update position-level totals
        position.total_unrealized_pnl = sum(leg.unrealized_pnl for leg in position.legs)
        position.total_expected_pnl = sum(leg.expected_pnl for leg in position.legs)

        # Persist to database
        position = await self.position_crud.create(
            position_id=position.id,
            strategy_type=position.strategy_type,
            legs=position.legs,
            metadata=position.metadata,
        )

        # Cache the position
        self._positions_cache[position.id] = position

        # Initialize PnL in Redis
        await self._store_pnl_in_redis(position)

        logger.info(
            f"Created position {position.id} for strategy {signal.strategy} "
            f"with {len(position.legs)} legs (persisted to DB, PnL cached in Redis)"
        )

        return position

    async def get_active_positions(self, strategy_type: str) -> List[Position]:
        return await self.get_active_positions_with_strategy(
            strategy_type=strategy_type
        )

    async def get_all_active_positions(self) -> List[Position]:

        positions = await self.position_crud.get_positions_with_status(status="OPEN")
        positions = await self.sync_pnls(positions)
        return positions

    async def get_all_closed_positions(self) -> List[Position]:

        positions = await self.position_crud.get_positions_with_status(status="CLOSED")
        positions = await self.sync_pnls(positions)
        return positions

    async def get_active_positions_with_symbol(self, symbol: str) -> List[Position]:
        all_positions = await self.position_crud.get_by_symbol(
            symbol=symbol,
            status="OPEN",
        )
        positions = await self.sync_pnls(all_positions)
        return positions

    async def get_closed_positions_with_symbol(self, symbol: str) -> List[Position]:
        all_positions = await self.position_crud.get_by_symbol(
            symbol=symbol,
            status="CLOSED",
        )
        positions = await self.sync_pnls(all_positions)
        return positions

    async def get_active_positions_with_strategy(
        self, strategy_type: str
    ) -> List[Position]:
        all_positions = await self.position_crud.get_by_strategy(
            strategy_type=strategy_type,
            status="OPEN",
        )
        positions = await self.sync_pnls(all_positions)
        return positions

    async def get_strategies(self) -> List[str]:
        strategies = await self.position_crud.get_strategies()
        return strategies

    async def get_traded_symbols(self) -> List[str]:
        symbols = await self.position_crud.get_traded_symbols()
        return symbols

    async def get_closed_positions_with_strategy(
        self, strategy_type: str
    ) -> List[Position]:
        all_positions = await self.position_crud.get_by_strategy(
            strategy_type=strategy_type,
            status="CLOSED",
        )
        positions = await self.sync_pnls(all_positions)
        return positions

    async def sync_pnls(self, positions: List[Position]) -> List[Position]:
        """Utility to sync a list of positions with Redis PnL data."""
        synced_positions = []
        for position in positions:
            synced_position = await self._load_pnl_from_redis(position)
            synced_positions.append(synced_position)
        return synced_positions

    async def get_all_closed_positions(self) -> List[Position]:

        positions = await self.position_crud.get_closed_positions()

        # Merge with live PnL from Redis
        for i, position in enumerate(positions):
            positions[i] = await self._load_pnl_from_redis(position)
            self._positions_cache[position.id] = positions[i]

        logger.debug(f"Retrieved {len(positions)} total closed positions")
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

    async def get_closed_positions(self, strategy_type=None):
        return await self.get_positions(strategy_type=strategy_type, status="CLOSED")

    async def get_all_closed_positions(self):
        return await self.get_positions(status="CLOSED")

    async def close_position(
        self,
        position_id: str,
        exit_prices: Optional[Dict[str, float]] = None,
        expected_exit_prices: Optional[Dict[str, float]] = None,
        status: str = "CLOSED",
        reason: Optional[str] = None,
    ) -> Optional[Position]:
        position = await self.position_crud.get_by_id(position_id)
        if not position:
            logger.warning(f"Position {position_id} not found for closing")
            return None

        # Calculate final PnL for each leg using the base class method
        if exit_prices:
            for leg in position.legs:
                exit_price = exit_prices.get(leg.id)
                expected_exit_price = (
                    expected_exit_prices.get(leg.id) if expected_exit_prices else None
                )
                if exit_price is not None:
                    self._calculate_leg_pnl(
                        leg,
                        current_price=exit_price,
                        exit_price=exit_price,
                        expected_exit_price=expected_exit_price,
                    )
            # Update position-level totals
            position.total_unrealized_pnl = sum(
                leg.unrealized_pnl for leg in position.legs
            )
            position.total_realized_pnl = sum(leg.realized_pnl for leg in position.legs)
            position.total_expected_pnl = sum(leg.expected_pnl for leg in position.legs)

        # Prepare leg updates for database persistence
        leg_updates = [
            (leg.id, leg.unrealized_pnl, leg.realized_pnl, leg.expected_pnl)
            for leg in position.legs
        ]

        # Persist calculated PnL to database
        await self.position_crud.update_pnl(position_id, leg_updates)

        # Now close the position in database
        position = await self.position_crud.close_position(
            position_id=position_id,
            exit_prices=exit_prices,
            expected_exit_prices=expected_exit_prices,
            status=status,
            metadata={"reason": reason or "N/A"},
        )

        if position:
            # Clean up Redis PnL data
            await self._cleanup_redis_pnl(position)

            # Remove from cache
            self._positions_cache.pop(position_id, None)

            logger.info(
                f"Closed position {position_id} with realized PnL: {position.total_realized_pnl:.4f}, "
                f"expected PnL: {position.total_expected_pnl:.4f}. "
                f"Reason: {position.metadata.get('reason', 'N/A')} (PnL persisted to DB)"
            )

        return position

    async def get_position_by_id(self, position_id: str) -> Optional[Position]:
        if position_id in self._positions_cache:
            position = self._positions_cache[position_id]
            return await self._load_pnl_from_redis(position)

        # Load from database
        position = await self.position_crud.get_by_id(position_id)
        if position and position.status == "OPEN":
            position = await self._load_pnl_from_redis(position)
            self._positions_cache[position_id] = position

        return position

    async def get_position_summary(self, position_id: Optional[str] = None) -> Dict:
        return await self.position_crud.get_position_summary(position_id)

    async def has_active_position(self, strategy_id: str) -> bool:
        positions = await self.get_active_positions(strategy_id)
        return len(positions) > 0

    async def _persist_position_update(self, position: Position) -> None:
        if position.status != "OPEN":
            logger.warning(
                f"Attempted to update PnL for non-OPEN position {position.id} "
                f"(status={position.status}). Rejecting to prevent PnL corruption."
            )
            return

        # Update in-memory cache
        self._positions_cache[position.id] = position

        # Store in Redis (not database!)
        await self._store_pnl_in_redis(position)

        logger.debug(
            f"Updated PnL in Redis for position {position.id}: "
            f"unrealized={position.total_unrealized_pnl:.4f}, "
            f"expected={position.total_expected_pnl:.4f}"
        )
