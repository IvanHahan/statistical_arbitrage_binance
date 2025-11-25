"""Position managers for tracking and managing trading positions.

This module provides position managers for different storage modes:
- InMemoryPositionManager: For backtesting and simulations
- PersistentPositionManager: For production with database storage

Example usage:
    # For backtesting
    from src.position_manager import InMemoryPositionManager
    pm = InMemoryPositionManager(commission_rate=0.0002)

    # For production
    from src.position_manager import PersistentPositionManager
    pm = PersistentPositionManager(db_pool=pool, commission_rate=0.0002)
"""

from src.position_manager.base import BasePositionManager
from src.position_manager.in_memory import InMemoryPositionManager
from src.position_manager.persistent import PersistentPositionManager

# Backward compatibility alias
PositionManager = PersistentPositionManager

__all__ = [
    "BasePositionManager",
    "InMemoryPositionManager",
    "PersistentPositionManager",
    "PositionManager",
]
