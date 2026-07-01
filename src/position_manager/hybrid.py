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
        if not self.redis or not self.redis.is_connected:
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
                    "current_price": leg.current_price,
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
        if not self.redis or not self.redis.is_connected:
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
                    leg.current_price = leg_pnl.get("current_price", leg.current_price)

        except Exception as e:
            logger.error(f"Failed to load PnL from Redis: {e}")

        return position

    async def _cleanup_redis_pnl(self, position: Position) -> None:
        """Remove PnL data from Redis when position is closed.

        Args:
            position: Position being closed
        """
        if not self.redis or not self.redis.is_connected or not self.redis.client:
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
    ) -> Optional[Position]:
        position = self._create_position_from_signal(signal, execution_result)

        # Defensive guard: refuse to persist a position with any leg having
        # entry_price=0. Such legs produce nonsense PnL ((0 - 0) = 0 commission,
        # (0 - 0) = 0 price diff) and cannot be reconciled downstream. This
        # should not happen if _execute_leg's positionRisk recovery worked.
        # See T-032. We mark the execution as failed and let the caller
        # (TradeManager.sync_position) handle the failure path.
        corrupt_legs = [leg.symbol for leg in position.legs if leg.entry_price == 0]
        if corrupt_legs:
            logger.error(
                f"Refusing to persist position {position.id}: legs with "
                f"entry_price=0: {corrupt_legs}. Execution result will be "
                f"reported as failed; manual review required."
            )
            return None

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

    async def get_positions(
        self,
        strategy_type: Optional[str] = None,
        status: Optional[str] = None,
        symbol: Optional[str] = None,
        lookback_days: Optional[int] = None,
    ) -> List[Position]:
        positions = await self.position_crud.get_positions(
            strategy_type=strategy_type,
            status=status,
            symbol=symbol,
            lookback_days=lookback_days,
        )
        positions = await self.sync_pnls(positions)
        return positions

    async def get_strategies(self) -> List[str]:
        strategies = await self.position_crud.get_strategies()
        return strategies

    async def get_traded_symbols(self) -> List[str]:
        symbols = await self.position_crud.get_traded_symbols()
        return symbols

    async def get_active_symbols(self) -> List[str]:
        symbols = await self.position_crud.get_active_symbols()
        return symbols

    async def sync_pnls(self, positions: List[Position]) -> List[Position]:
        """Utility to sync a list of positions with Redis PnL data."""
        synced_positions = []
        for position in positions:
            synced_position = await self._load_pnl_from_redis(position)
            synced_positions.append(synced_position)
        return synced_positions

    async def close_position(
        self,
        position_id: str,
        exit_prices: Optional[Dict[str, float]] = None,
        expected_exit_prices: Optional[Dict[str, float]] = None,
        status: str = "CLOSED",
        reason: Optional[str] = None,
        metadata: Optional[dict] = None,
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
            (
                leg.id,
                leg.unrealized_pnl,
                leg.realized_pnl,
                leg.expected_pnl,
                leg.current_price,
            )
            for leg in position.legs
        ]

        # Persist calculated PnL to database
        await self.position_crud.update_pnl(position_id, leg_updates)

        # Build final metadata: reason plus any extra keys (e.g. partial_close)
        close_metadata: dict = {"reason": reason or "N/A"}
        if metadata:
            close_metadata.update(metadata)

        # Now close the position in database
        position = await self.position_crud.close_position(
            position_id=position_id,
            exit_prices=exit_prices,
            expected_exit_prices=expected_exit_prices,
            status=status,
            metadata=close_metadata,
        )

        if position:
            # Clean up Redis PnL data
            await self._cleanup_redis_pnl(position)

            # Remove from cache
            self._positions_cache.pop(position_id, None)

            logger.info(
                f"Closed position {position_id} with realized PnL: "
                f"{position.total_realized_pnl:.4f}, "
                f"expected PnL: {position.total_expected_pnl:.4f}. "
                f"Reason: {position.metadata.get('reason', 'N/A')} "
                "(PnL persisted to DB)"
            )

        return position

    async def get_position_by_id(self, position_id: str) -> Optional[Position]:
        if position_id in self._positions_cache:
            cached = self._positions_cache[position_id]
            return await self._load_pnl_from_redis(cached)

        # Load from database
        db_position = await self.position_crud.get_by_id(position_id)
        if db_position and db_position.status == "OPEN":
            db_position = await self._load_pnl_from_redis(db_position)
            self._positions_cache[position_id] = db_position

        return db_position

    async def get_position_summary(self, position_id: Optional[str] = None) -> Dict:
        return await self.position_crud.get_position_summary(position_id)

    async def has_active_position(self, strategy_id: str) -> bool:
        positions = await self.get_positions(strategy_type=strategy_id, status="OPEN")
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
