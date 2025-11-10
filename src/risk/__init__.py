"""Risk management system.

Position sizing, portfolio limits, and risk controls
for automated trading safety.
"""

from src.risk.base_risk_manager import (
    BaseRiskManager,
    CircuitBreakerState,
    PortfolioMetrics,
    Position,
    RiskConfig,
    RiskValidationResult,
    RiskViolationType,
)
from src.risk.pair_trading_risk_manager import PairTradingRiskManager

# Legacy import for backward compatibility
from src.risk.risk_manager import RiskManager

__all__ = [
    "BaseRiskManager",
    "PairTradingRiskManager",
    "RiskManager",  # Legacy
    "RiskConfig",
    "RiskValidationResult",
    "PortfolioMetrics",
    "Position",
    "CircuitBreakerState",
    "RiskViolationType",
]
