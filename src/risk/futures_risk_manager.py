"""Futures risk management system for trading operations.

Extends BaseRiskManager with futures-specific risk controls.

Design principles (per design.md §2.1):
- Fail Safe: All trading halts immediately if risk manager unavailable
- Defense in Depth: Multiple layers (position limit + daily VaR + circuit breaker)
- Configuration Over Code: All thresholds in config files, not hardcoded

Refactored: Delegates portfolio tracking to PortfolioManager.
"""

from src.portfolio.portfolio_manager import PortfolioManager
from src.risk.base_risk_manager import (
    BaseRiskManager,
    RiskConfig,
    RiskValidationResult,
    StrategySignal,
)
from src.utils.logging import logger


class FuturesStrategySignal(StrategySignal):
    """Futures-specific strategy signal.

    Extends base StrategySignal with futures-specific metadata.
    """

    pass
    # leverage: float = 1.0  # Leverage multiplier for the position


class FuturesRiskConfig(RiskConfig):
    """Futures-specific risk configuration.

    Extends base RiskConfig with futures-specific parameters.
    """

    max_leverage: float = 20.0  # Hard limit (Binance maximum)
    conservative_leverage_limit: float = 5.0  # Conservative limit for pairs trading
    min_liquidation_distance: float = 0.5  # 50% distance to liquidation


class FuturesRiskManager(BaseRiskManager):
    """Futures-specific risk manager.

    Inherits common risk controls from BaseRiskManager and adds
    futures-specific validations (if any in the future).
    """

    def __init__(
        self,
        config: FuturesRiskConfig,
        portfolio_manager: "PortfolioManager",
    ):
        """Initialize futures risk manager.

        Args:
            config: Risk configuration parameters
            portfolio_manager: PortfolioManager instance for reading portfolio state
        """
        super().__init__(config, portfolio_manager)
        logger.info("FuturesRiskManager initialized with futures-specific validation")

    def validate_signal(self, signal: FuturesStrategySignal) -> RiskValidationResult:
        """Validate a strategy signal against risk constraints.

        Supports both PairStrategySignal and generic StrategySignal.
        For pair signals, performs atomic pair validation.

        Args:
            signal: StrategySignal or PairStrategySignal to validate

        Returns:
            RiskValidationResult with approval decision and reasoning
        """
        # Perform common checks
        common_result = super().validate_signal(signal)
        if common_result is not None:
            return common_result

        # Finalize result (records violations, logs, emits metrics)
        return self._finalize_validation_result(common_result, signal)
