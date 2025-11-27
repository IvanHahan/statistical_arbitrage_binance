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

from src.risk_manager.manager import RiskManager, RiskManagerConfig

__all__ = [
    "RiskManager",
    "RiskManagerConfig",
]

_risk_manager: RiskManager = None


def init_risk_manager(config: RiskManagerConfig) -> None:
    global _risk_manager
    _risk_manager = RiskManager(config=config)


def get_risk_manager() -> RiskManager:
    return _risk_manager
