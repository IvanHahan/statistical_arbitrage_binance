"""DEPRECATED — moved to :mod:`src.position_monitor`."""

from src.position_monitor import (
    PositionMonitorConfig,
    PositionMonitorService,
)

RiskManagerConfig = PositionMonitorConfig
RiskManagerService = PositionMonitorService
RiskManager = PositionMonitorService

__all__ = [
    "RiskManager",
    "RiskManagerConfig",
    "RiskManagerService",
    "PositionMonitorConfig",
    "PositionMonitorService",
]
