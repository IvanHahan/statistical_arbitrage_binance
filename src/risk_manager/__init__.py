"""Risk management — re-exports from :mod:`src.services.risk_manager_service`."""

from src.services.risk_manager_service import (
    RiskManagerConfig,
    RiskManagerService,
)

# Backward-compatible alias for callers that still import ``RiskManager``.
RiskManager = RiskManagerService

__all__ = [
    "RiskManager",
    "RiskManagerConfig",
    "RiskManagerService",
]
