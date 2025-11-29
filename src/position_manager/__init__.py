"""Position managers for tracking and managing trading positions.

This module provides position managers for different storage modes:
- InMemoryPositionManager: For backtesting and simulations
- PersistentPositionManager: For production with database storage (writes PnL to DB)
- HybridPositionManager: For production with Redis live layer + DB persistent layer

Example usage:
    # For backtesting (in-memory)
    from src.position_manager import InMemoryPositionManager
    pm = InMemoryPositionManager(commission_rate=0.0002)

    # For production (persistent with database)
    from src.position_manager import PersistentPositionManager
    pm = PersistentPositionManager(db_pool=pool, commission_rate=0.0002)

    # For production (hybrid: Redis for live PnL, DB for persistence)
    from src.position_manager import HybridPositionManager
    pm = HybridPositionManager(db_pool=pool, redis_client=redis, commission_rate=0.0002)

    # Using factory (respects config)
    from src.position_manager import create_position_manager
    from src.utils.config import PositionManagerConfig
    config = PositionManagerConfig(mode='hybrid')
    pm = create_position_manager(config, db_pool=pool, redis_client=redis)
"""

from typing import Optional

from src.infra.db import DatabasePool, get_db_pool
from src.infra.redis_client import RedisClient, get_redis_client
from src.position_manager.base import BasePositionManager
from src.position_manager.hybrid import HybridPositionManager
from src.position_manager.in_memory import InMemoryPositionManager
from src.position_manager.persistent import PersistentPositionManager

from .base import PositionManagerConfig


def create_position_manager(
    config: "PositionManagerConfig",
    db_pool: Optional["DatabasePool"] = None,
    redis_client: Optional["RedisClient"] = None,
) -> BasePositionManager:
    """Factory function to create a position manager based on configuration.

    Args:
        config: PositionManagerConfig with mode field
        db_pool: DatabasePool instance (required for 'persistent' and 'hybrid' modes)
        redis_client: RedisClient instance (required for 'hybrid' mode)

    Returns:
        BasePositionManager: Either InMemoryPositionManager, PersistentPositionManager,
                           or HybridPositionManager based on config.mode

    Raises:
        ValueError: If required dependencies are not provided for the selected mode

    Example:
        >>> from src.utils.config import PositionManagerConfig
        >>> config = PositionManagerConfig(mode='in_memory')
        >>> pm = create_position_manager(config)
        >>> isinstance(pm, InMemoryPositionManager)
        True
    """
    if config.mode == "in_memory":
        return InMemoryPositionManager(commission_rate=config.commission_rate)
    elif config.mode == "persistent":
        if db_pool is None:
            raise ValueError(
                "DatabasePool is required for 'persistent' position manager mode"
            )
        return PersistentPositionManager(
            db_pool=db_pool, commission_rate=config.commission_rate
        )
    elif config.mode == "hybrid":
        if db_pool is None:
            raise ValueError(
                "DatabasePool is required for 'hybrid' position manager mode"
            )
        if redis_client is None:
            raise ValueError(
                "RedisClient is required for 'hybrid' position manager mode"
            )
        return HybridPositionManager(
            db_pool=db_pool,
            redis_client=redis_client,
            commission_rate=config.commission_rate,
        )
    else:
        raise ValueError(
            f"Invalid position_manager mode: {config.mode}. "
            f"Must be 'in_memory', 'persistent', or 'hybrid'"
        )


_position_manager: BasePositionManager = None


def init_position_manager(
    config: PositionManagerConfig = PositionManagerConfig(),
    db_pool: Optional["DatabasePool"] = None,
    redis_client: Optional["RedisClient"] = None,
) -> None:
    """Initialize the global position manager instance.

    Args:
        config: PositionManagerConfig with mode field
        db_pool: DatabasePool instance (optional, will use global if not provided)
        redis_client: RedisClient instance (required for 'hybrid' mode)
    """
    global _position_manager
    db_pool = db_pool or get_db_pool()

    if config.mode in ("persistent", "hybrid"):
        assert (
            db_pool is not None
        ), "Database pool must be initialized before creating a persistent or hybrid position manager"

    if config.mode == "hybrid":
        redis_client = redis_client or get_redis_client()
        assert (
            redis_client is not None
        ), "Redis client must be initialized before creating a hybrid position manager"

    _position_manager = create_position_manager(
        config, db_pool=db_pool, redis_client=redis_client
    )
    return _position_manager


def get_position_manager() -> BasePositionManager:
    """Get the global position manager instance.

    Returns:
        BasePositionManager: The initialized position manager
    """
    return _position_manager


__all__ = [
    "BasePositionManager",
    "InMemoryPositionManager",
    "PersistentPositionManager",
    "HybridPositionManager",
    "PositionManagerConfig",
    "create_position_manager",
    "init_position_manager",
    "get_position_manager",
]
