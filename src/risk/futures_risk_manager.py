"""Futures risk management system for trading operations.

Extends BaseRiskManager with futures-specific risk controls.

Design principles (per design.md §2.1):
- Fail Safe: All trading halts immediately if risk manager unavailable
- Defense in Depth: Multiple layers (position limit + daily VaR + circuit breaker)
- Configuration Over Code: All thresholds in config files, not hardcoded

Refactored: Delegates portfolio tracking to PortfolioManager.
"""

from typing import Dict

from src.portfolio.portfolio_manager import PortfolioManager
from src.risk.base_risk_manager import (
    BaseRiskManager,
    RiskConfig,
    RiskValidationResult,
    RiskViolationType,
    StrategySignal,
)
from src.utils.logging import logger


class FuturesStrategySignal(StrategySignal):
    """Futures-specific strategy signal.

    Extends base StrategySignal with futures-specific metadata.
    """

    leverage: float = 1.0  # Leverage multiplier for the position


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

        # Perform futures-specific validation (without finalizing)
        result = self._perform_futures_validation(signal)

        # Finalize result (records violations, logs, emits metrics)
        return self._finalize_validation_result(result, signal)

    def _perform_futures_validation(
        self, signal: FuturesStrategySignal
    ) -> RiskValidationResult:
        """Perform futures-specific validation checks.

        Separated from validate_signal() to allow subclasses to add checks
        before finalization.

        Args:
            signal: Signal to validate

        Returns:
            Validation result (not finalized)
        """
        # Create result for strategy-specific checks
        result = RiskValidationResult(approved=True)

        # Get current portfolio metrics from PortfolioManager
        portfolio_metrics = self.portfolio_manager.get_portfolio_metrics(
            symbol_prices={}
        )

        # Generic single-symbol validation
        single_validation = self._validate_single_position(signal)
        if not single_validation["approved"]:
            result.approved = False
            result.violations.extend(single_validation["violations"])
            result.reasons.extend(single_validation["reasons"])
        result.required_position_size = single_validation["required_position_size"]

        # Check portfolio exposure limit (leverage-adjusted)
        leverage_adjusted_exposure = portfolio_metrics.total_exposure * signal.leverage
        max_allowed_exposure = (
            portfolio_metrics.total_balance * self.config.max_portfolio_exposure
        )

        if leverage_adjusted_exposure >= max_allowed_exposure:
            result.approved = False
            result.violations.append(RiskViolationType.PORTFOLIO_EXPOSURE_EXCEEDED)
            result.reasons.append(
                f"Leverage-adjusted exposure {leverage_adjusted_exposure / portfolio_metrics.total_balance:.2%} "
                f"exceeds max {self.config.max_portfolio_exposure:.2%} "
                f"(leverage={signal.leverage:.1f}x)"
            )

        # Check balance (accounting for leverage)
        required_collateral = self.config.execution_position_size_usd / signal.leverage
        if portfolio_metrics.cash_balance < required_collateral:
            result.approved = False
            result.violations.append(RiskViolationType.INSUFFICIENT_BALANCE)
            result.reasons.append(
                f"Insufficient collateral: need {required_collateral:.2f} USDT "
                f"(position_size / leverage), have {portfolio_metrics.cash_balance:.2f} USDT"
            )

        # Populate result metrics
        result.available_capital = portfolio_metrics.cash_balance
        result.risk_score = self._calculate_risk_score(signal)

        return result

    def _validate_single_position(
        self,
        signal: FuturesStrategySignal,
    ) -> Dict:
        """Validate single symbol position (for non-pair strategies).

        Args:
            signal: StrategySignal for single symbol
            leverage: Leverage multiplier

        Returns:
            Dict with 'approved', 'violations', 'reasons', 'required_position_size'
        """
        result = {
            "approved": True,
            "violations": [],
            "reasons": [],
            "required_position_size": 0.0,
        }

        # Get symbol from signal
        symbol = signal.symbol if hasattr(signal, "symbol") else str(signal.pair)

        # Get current portfolio metrics and positions from PortfolioManager
        portfolio_metrics = self.portfolio_manager.get_portfolio_metrics(
            symbol_prices={}
        )
        positions = self.portfolio_manager.open_positions

        # Get current exposure for this symbol
        current_exposure = 0.0
        if symbol in positions:
            position = positions[symbol]
            current_exposure = position.quantity * position.entry_price

        # Check position limit
        max_position_value = (
            portfolio_metrics.total_balance * self.config.max_position_size
        )

        if current_exposure >= max_position_value:
            result["approved"] = False
            result["violations"].append(RiskViolationType.POSITION_LIMIT_EXCEEDED)
            result["reasons"].append(
                f"Position size limit reached: {symbol} "
                f"current {current_exposure:.2f} USDT >= "
                f"max {max_position_value:.2f} USDT"
            )

        # Calculate available size
        result["required_position_size"] = max(
            0,
            min(
                max_position_value - current_exposure,
                portfolio_metrics.cash_balance,
            ),
        )

        return result

    def _calculate_risk_score(self, signal: FuturesStrategySignal) -> float:
        """Calculate overall risk score for a signal.

        Combines multiple risk factors into single score 0-1:
        - Portfolio exposure (30%)
        - Signal confidence (25%)
        - Correlation (25% for pair signals)
        - Leverage (20%)

        Args:
            signal: Signal to score
            leverage: Leverage multiplier

        Returns:
            Risk score from 0 (lowest risk) to 1 (highest risk)
        """
        # Get current portfolio metrics from PortfolioManager
        portfolio_metrics = self.portfolio_manager.get_portfolio_metrics(
            symbol_prices={}
        )

        # Factor 1: Portfolio exposure (30% weight)
        exposure_ratio = (
            portfolio_metrics.total_exposure / portfolio_metrics.total_balance
            if portfolio_metrics.total_balance > 0
            else 0
        )
        exposure_score = min(1.0, exposure_ratio / self.config.max_portfolio_exposure)

        # Factor 2: Signal confidence (25% weight) - inverse (low confidence = high risk)
        confidence_score = 1.0 - signal.confidence

        # Factor 3: Correlation/spread risk (25% weight) - pair-specific
        correlation_score = 0.0

        # Factor 4: Leverage risk (20% weight)
        leverage_score = min(
            1.0,
            (signal.leverage - 1.0) / (self.config.conservative_leverage_limit - 1.0),
        )

        # Weighted average
        risk_score = (
            exposure_score * 0.30
            + confidence_score * 0.25
            + correlation_score * 0.25
            + leverage_score * 0.20
        )

        return min(1.0, risk_score)
