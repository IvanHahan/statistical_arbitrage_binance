"""Position manager as a long-lived :class:`Service`."""

from __future__ import annotations

import json
from typing import Dict, List, Optional, cast

from loguru import logger
from pydantic import BaseModel

from src.data_operations.positions import PositionCRUD
from src.domain import ExecutionResult, Position, PositionLeg, Signal
from src.infra.db import DatabasePool
from src.infra.redis_client import RedisClient
from src.services.postgres_service import PostgresService
from src.services.redis_service import RedisService
from src.services.registry import get_service_registry
from src.services.service import Service

SERVICE_ID = "position_manager"


class PositionManagerConfig(BaseModel):
    """Configuration for :class:`PositionManagerService`."""

    commission_rate: float = 0.0005


class PositionManagerService(Service):
    """Hybrid position storage backed by Postgres + Redis.

    PnL updates go to Redis for fast, frequent updates.
    Position creation and closing persist to the database.
    When retrieving positions, live PnL from Redis is merged with DB data.
    """

    POSITION_PNL_PREFIX = "position:pnl:"
    LEG_PNL_PREFIX = "position:leg:pnl:"

    def __init__(
        self,
        config: PositionManagerConfig,
        postgres_service: PostgresService,
        redis_service: RedisService | None,
    ) -> None:
        Service.__init__(self, service_id=SERVICE_ID, name="Position Manager")
        self.depends_on(postgres_service)
        if redis_service is not None:
            self.depends_on(redis_service)
        self.commission_rate = config.commission_rate
        self._postgres_service = postgres_service
        self._redis_service = redis_service
        self.position_crud = PositionCRUD(postgres_service.pool)
        self.redis = redis_service.client if redis_service is not None else None
        self.pnl_ttl = 86400
        self._positions_cache: Dict[str, Position] = {}

    @classmethod
    def from_pools(
        cls,
        config: PositionManagerConfig,
        db_pool: DatabasePool,
        redis_client: RedisClient | None = None,
    ) -> PositionManagerService:
        """Build a manager from raw pools (tests and offline scripts)."""
        postgres = PostgresService(db_pool)
        redis_service = (
            RedisService(redis_client) if redis_client is not None else None
        )
        return cls(config, postgres, redis_service)

    @property
    def postgres_service(self) -> PostgresService:
        return self._postgres_service

    @property
    def redis_service(self) -> RedisService | None:
        return self._redis_service

    async def on_start(self) -> None:
        if self._redis_service is not None:
            self._redis_service.require_client()
        self._mark_running()

    async def on_stop(self) -> None:
        self._positions_cache.clear()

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

        legs = []
        for leg, order in zip(signal.legs, execution_result.orders):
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

    def _position_pnl_key(self, position_id: str) -> str:
        return f"{self.POSITION_PNL_PREFIX}{position_id}"

    def _leg_pnl_key(self, leg_id: str) -> str:
        return f"{self.LEG_PNL_PREFIX}{leg_id}"

    async def _store_pnl_in_redis(self, position: Position) -> None:
        if not self.redis or not self.redis.is_connected:
            logger.warning("Redis not connected, PnL not stored in live layer")
            return

        try:
            position_pnl_data = {
                "total_unrealized_pnl": position.total_unrealized_pnl,
                "total_expected_pnl": position.total_expected_pnl,
            }
            await self.redis.set(
                self._position_pnl_key(position.id),
                json.dumps(position_pnl_data),
                ex=self.pnl_ttl,
            )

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
        except Exception as e:
            logger.error(f"Failed to store PnL in Redis: {e}")

    async def _load_pnl_from_redis(self, position: Position) -> Position:
        if not self.redis or not self.redis.is_connected:
            return position

        try:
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
        if not self.redis or not self.redis.is_connected or not self.redis.client:
            return

        try:
            await self.redis.client.delete(self._position_pnl_key(position.id))
            for leg in position.legs:
                await self.redis.client.delete(self._leg_pnl_key(leg.id))
        except Exception as e:
            logger.error(f"Failed to cleanup Redis PnL: {e}")

    async def create_position(
        self,
        signal: Signal,
        execution_result: ExecutionResult,
    ) -> Optional[Position]:
        position = self._create_position_from_signal(signal, execution_result)

        corrupt_legs = [leg.symbol for leg in position.legs if leg.entry_price == 0]
        if corrupt_legs:
            logger.error(
                f"Refusing to persist position {position.id}: legs with "
                f"entry_price=0: {corrupt_legs}."
            )
            return None

        for leg in position.legs:
            self._calculate_leg_pnl(leg, current_price=leg.entry_price)

        position.total_unrealized_pnl = sum(leg.unrealized_pnl for leg in position.legs)
        position.total_expected_pnl = sum(leg.expected_pnl for leg in position.legs)

        position = await self.position_crud.create(
            position_id=position.id,
            strategy_type=position.strategy_type,
            legs=position.legs,
            metadata=position.metadata,
        )

        self._positions_cache[position.id] = position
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
        return await self.sync_pnls(positions)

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
        return await self.position_crud.get_strategies()

    async def get_traded_symbols(self) -> List[str]:
        return await self.position_crud.get_traded_symbols()

    async def get_active_symbols(self) -> List[str]:
        return await self.position_crud.get_active_symbols()

    async def sync_pnls(self, positions: List[Position]) -> List[Position]:
        synced_positions = []
        for position in positions:
            synced_positions.append(await self._load_pnl_from_redis(position))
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
            position.total_unrealized_pnl = sum(
                leg.unrealized_pnl for leg in position.legs
            )
            position.total_realized_pnl = sum(leg.realized_pnl for leg in position.legs)
            position.total_expected_pnl = sum(leg.expected_pnl for leg in position.legs)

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
        await self.position_crud.update_pnl(position_id, leg_updates)

        close_metadata: dict = {"reason": reason or "N/A"}
        if metadata:
            close_metadata.update(metadata)

        position = await self.position_crud.close_position(
            position_id=position_id,
            exit_prices=exit_prices,
            expected_exit_prices=expected_exit_prices,
            status=status,
            metadata=close_metadata,
        )

        if position:
            await self._cleanup_redis_pnl(position)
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

    async def has_active_positions(self) -> bool:
        return len(await self.get_all_active_positions()) > 0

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

    async def update_position_pnl(
        self,
        position: str | Position,
        current_prices: Dict[str, float],
        exit_prices: Dict[str, float] | None = None,
        expected_exit_prices: Dict[str, float] | None = None,
    ) -> Optional[Position]:
        exit_prices = exit_prices or {}
        expected_exit_prices = expected_exit_prices or {}
        resolved = (
            await self.get_position_by_id(position)
            if isinstance(position, str)
            else position
        )
        if resolved is None:
            return None
        position_obj = resolved
        for leg in position_obj.legs:
            price = current_prices.get(leg.id)
            if price is None:
                continue
            self._calculate_leg_pnl(
                leg,
                current_price=price,
                exit_price=exit_prices.get(leg.id),
                expected_exit_price=expected_exit_prices.get(leg.id),
            )
        position_obj.total_unrealized_pnl = sum(
            leg.unrealized_pnl for leg in position_obj.legs
        )
        position_obj.total_expected_pnl = sum(
            leg.expected_pnl for leg in position_obj.legs
        )
        await self._persist_position_update(position_obj)
        return position_obj

    async def _persist_position_update(self, position: Position) -> None:
        if position.status != "OPEN":
            logger.warning(
                f"Attempted to update PnL for non-OPEN position {position.id} "
                f"(status={position.status}). Rejecting to prevent PnL corruption."
            )
            return

        self._positions_cache[position.id] = position
        await self._store_pnl_in_redis(position)
        logger.debug(
            f"Updated PnL in Redis for position {position.id}: "
            f"unrealized={position.total_unrealized_pnl:.4f}, "
            f"expected={position.total_expected_pnl:.4f}"
        )


def get_position_manager() -> Optional[PositionManagerService]:
    """Return the registered position manager service, if any."""
    registry = get_service_registry()
    if registry is None or SERVICE_ID not in registry:
        return None
    return cast(PositionManagerService, registry.get(SERVICE_ID))


__all__ = [
    "SERVICE_ID",
    "PositionManagerConfig",
    "PositionManagerService",
    "get_position_manager",
]
