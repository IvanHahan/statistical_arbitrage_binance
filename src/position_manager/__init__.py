"""Position managers for tracking and managing trading positions.

This module provides position managers for different storage modes:
- InMemoryPositionManager: For backtesting and simulations
- PersistentPositionManager: For production with database storage

Example usage:
    # For backtesting (in-memory)
    from src.position_manager import InMemoryPositionManager
    pm = InMemoryPositionManager(commission_rate=0.0002)

    # For production (persistent with database)
    from src.position_manager import PersistentPositionManager
    pm = PersistentPositionManager(db_pool=pool, commission_rate=0.0002)

    # Using factory (respects config)
    from src.position_manager import create_position_manager
    from src.utils.config import PositionManagerConfig
    config = PositionManagerConfig(mode='in_memory')
    pm = create_position_manager(config, db_pool=pool)
"""

from typing import TYPE_CHECKING, Optional

from src.infra.db import get_db_pool
from src.position_manager.base import BasePositionManager
from src.position_manager.in_memory import InMemoryPositionManager
from src.position_manager.persistent import PersistentPositionManager

if TYPE_CHECKING:
    from src.infra.db import DatabasePool
    from src.utils.config import PositionManagerConfig


def create_position_manager(
    config: "PositionManagerConfig",
    db_pool: Optional["DatabasePool"] = None,
) -> BasePositionManager:
    """Factory function to create a position manager based on configuration.

    Args:
        config: PositionManagerConfig with mode field
        db_pool: DatabasePool instance (required for 'persistent' mode, ignored for 'in_memory')

    Returns:
        BasePositionManager: Either InMemoryPositionManager or PersistentPositionManager
                           based on config.mode

    Raises:
        ValueError: If 'persistent' mode is requested but db_pool is None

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
    else:
        raise ValueError(
            f"Invalid position_manager mode: {config.mode}. "
            f"Must be 'in_memory' or 'persistent'"
        )


_position_manager: BasePositionManager = None


def init_position_manager(
    config: PositionManagerConfig = PositionManagerConfig(),
    db_pool: Optional["DatabasePool"] = None,
) -> None:
    """Initialize the global position manager instance.

    Args:
        config: PositionManagerConfig with mode field
    """
    global _position_manager
    db_pool = db_pool or get_db_pool()
    assert (
        db_pool is not None
    ), "Database pool must be initialized before creating a persistent position manager"
    _position_manager = create_position_manager(config, db_pool=db_pool)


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
    "PositionManager",
    "create_position_manager",
]
