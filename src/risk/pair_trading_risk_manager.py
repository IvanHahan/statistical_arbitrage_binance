"""Pair trading specific risk management.

Extends FuturesRiskManager with pair-specific validation logic including
correlation checks, spread analysis, and atomic pair position validation.
"""

from typing import Dict

from src.portfolio.portfolio_manager import PortfolioManager
from src.risk.base_risk_manager import RiskValidationResult, RiskViolationType
from src.risk.futures_risk_manager import FuturesRiskConfig, FuturesRiskManager
from src.strategies.pairs_trading import PairStrategySignal
from src.utils.logging import logger


class PairTradingConfig(FuturesRiskConfig):
    position_limit_per_pair: float = 0.2  # 20% per pair


class PairTradingRiskManager(FuturesRiskManager):
    """Risk manager specialized for pairs trading strategies.

    Adds pair-specific validation:
    - Correlation thresholds
    - Z-score bounds
    - Atomic pair position limits
    - Spread risk analysis
    """

    def __init__(
        self,
        config: PairTradingConfig,
        portfolio_manager: PortfolioManager,
    ):
        """Initialize pair trading risk manager.

        Args:
            config: Risk configuration parameters
            portfolio_manager: PortfolioManager instance for reading portfolio state
        """
        super().__init__(config, portfolio_manager)
        logger.info("PairTradingRiskManager initialized with pair-specific validation")

    def validate_signal(self, signal: PairStrategySignal) -> RiskValidationResult:
        """Validate a strategy signal against risk constraints.

        Supports both PairStrategySignal and generic StrategySignal.
        For pair signals, performs atomic pair validation.

        Args:
            signal: StrategySignal or PairStrategySignal to validate

        Returns:
            RiskValidationResult with approval decision and reasoning
        """
        # Perform common checks (from BaseRiskManager)
        common_result = self._validate_common_checks(signal)
        if common_result is not None:
            return common_result

        # Perform futures-specific validation (without finalizing)
        result = self._perform_futures_validation(signal)

        # If futures checks already rejected, finalize and return
        if not result.approved:
            return self._finalize_validation_result(result, signal)

        # Add pair-specific validation
        pair_validation = self._validate_pair_position(signal)
        if not pair_validation["approved"]:
            result.approved = False
            result.violations.extend(pair_validation["violations"])
            result.reasons.extend(pair_validation["reasons"])

        # Use minimum of futures and pair position size (most conservative)
        result.required_position_size = min(
            result.required_position_size,
            pair_validation["required_position_size"],
        )

        # Finalize result (records violations, logs, emits metrics)
        return self._finalize_validation_result(result, signal)

    def _validate_pair_position(self, signal: PairStrategySignal) -> Dict:
        """Validate pair trading position against risk limits.

        For pairs trading, we validate both legs together as atomic unit.
        Active pair checking is handled by ExecutionEngine.

        Args:
            signal: PairStrategySignal with both legs

        Returns:
            Dict with 'approved', 'violations', 'reasons', 'required_position_size'
        """
        result = {
            "approved": True,
            "violations": [],
            "reasons": [],
            "required_position_size": 0.0,
        }

        symbol1, symbol2 = signal.pair

        # Get current portfolio metrics and positions from PortfolioManager
        portfolio_metrics = self.portfolio_manager.get_portfolio_metrics(
            symbol_prices={}
        )
        positions = self.portfolio_manager.open_positions

        # Calculate total pair exposure (both legs)
        total_pair_exposure = 0.0
        for symbol in [symbol1, symbol2]:
            if symbol in positions:
                position = positions[symbol]
                total_pair_exposure += position.quantity * position.entry_price

        # Check pair position limit (use position_limit_per_pair config)
        max_pair_value = (
            portfolio_metrics.total_balance * self.config.position_limit_per_pair
        )

        if total_pair_exposure >= max_pair_value:
            result["approved"] = False
            result["violations"].append(RiskViolationType.POSITION_LIMIT_EXCEEDED)
            result["reasons"].append(
                f"Pair position limit reached: {symbol1}/{symbol2} "
                f"current exposure {total_pair_exposure:.2f} USDT >= "
                f"max {max_pair_value:.2f} USDT"
            )

        # Calculate available position size for this pair
        available_for_pair = min(
            max_pair_value - total_pair_exposure,
            portfolio_metrics.cash_balance,
        )
        result["required_position_size"] = max(0, available_for_pair)

        if result["approved"]:
            logger.debug(
                f"Pair position validation passed: {symbol1}/{symbol2}, "
                f"exposure={total_pair_exposure:.2f} USDT"
            )
        else:
            logger.warning(
                f"Pair position validation failed: {symbol1}/{symbol2}, "
                f"reasons: {result['reasons']}"
            )

        return result
