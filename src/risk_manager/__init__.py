"""Risk management module for stop-loss and position risk monitoring.

This module provides risk managers that monitor open positions and emit
FORCE_CLOSE signals when risk thresholds are breached:

- RiskManager: Core risk manager with stop-loss monitoring

Example usage:
    from src.risk_manager import RiskManager, RiskManagerConfig

    config = RiskManagerConfig(
        stop_loss_pct=5.0,  # 5% stop loss
        trailing_stop_pct=2.0,  # 2% trailing stop
    )

    risk_manager = RiskManager(
        config=config,
        position_manager=pm,
        consumer=RedisStreamConsumer(redis),
        publisher=RedisPublisher(redis),
    )

    # Start listening for market data and monitoring positions
    risk_manager.start_listening()
"""

from typing import Optional

from src.position_manager import BasePositionManager, get_position_manager
from src.risk_manager.manager import RiskManager, RiskManagerConfig
from src.streams.consumer import BaseConsumer
from src.streams.publisher import BasePublisher

__all__ = [
    "RiskManager",
    "RiskManagerConfig",
]

_risk_manager: Optional[RiskManager] = None


def init_risk_manager(
    config: RiskManagerConfig = RiskManagerConfig(),
    position_manager: Optional["BasePositionManager"] = None,
    consumer: Optional["BaseConsumer"] = None,
    publisher: Optional["BasePublisher"] = None,
) -> None:
    global _risk_manager
    position_manager = position_manager or get_position_manager()
    assert position_manager is not None, "Position manager must be initialized"
    assert consumer is not None, "Consumer must be provided"
    assert publisher is not None, "Publisher must be provided"
    _risk_manager = RiskManager(
        config=config,
        position_manager=position_manager,
        consumer=consumer,
        publisher=publisher,
    )


def get_risk_manager() -> Optional[RiskManager]:
    return _risk_manager
