"""Pair trading specific risk management.

Extends BaseRiskManager with pair-specific validation logic including
correlation checks, spread analysis, and atomic pair position validation.
"""

from typing import Dict

from src.monitoring.metrics import risk_signal_rejections
from src.risk.base_risk_manager import (
    BaseRiskManager,
    RiskConfig,
    RiskValidationResult,
    RiskViolationType,
)
from src.strategies.base_strategy import PairStrategySignal, StrategySignal
from src.utils.logging import logger


class PairTradingRiskManager(BaseRiskManager):
    """Risk manager specialized for pairs trading strategies.

    Adds pair-specific validation:
    - Correlation thresholds
    - Z-score bounds
    - Atomic pair position limits
    - Spread risk analysis
    """

    def __init__(self, config: RiskConfig, initial_balance: float = 10000.0):
        """Initialize pair trading risk manager.

        Args:
            config: Risk configuration parameters
            initial_balance: Starting portfolio balance in USDT
        """
        super().__init__(config, initial_balance)
        logger.info("PairTradingRiskManager initialized with pair-specific validation")

    def validate_signal(self, signal: StrategySignal) -> RiskValidationResult:
        """Validate a strategy signal against risk constraints.

        Supports both PairStrategySignal and generic StrategySignal.
        For pair signals, performs atomic pair validation.

        Args:
            signal: StrategySignal or PairStrategySignal to validate

        Returns:
            RiskValidationResult with approval decision and reasoning
        """
        # Extract leverage from signal metadata
        leverage = 1.0
        if signal.metadata and "leverage" in signal.metadata:
            leverage = float(signal.metadata["leverage"])

        # Perform common checks
        common_result = self._validate_common_checks(signal, leverage)
        if common_result is not None:
            return common_result

        # Create result for strategy-specific checks
        result = RiskValidationResult(approved=True)

        # Strategy-specific validation based on signal type
        if isinstance(signal, PairStrategySignal):
            pair_validation = self._validate_pair_position(signal, leverage)
            if not pair_validation["approved"]:
                result.approved = False
                result.violations.extend(pair_validation["violations"])
                result.reasons.extend(pair_validation["reasons"])
            result.required_position_size = pair_validation["required_position_size"]
        else:
            # Generic single-symbol validation
            single_validation = self._validate_single_position(signal, leverage)
            if not single_validation["approved"]:
                result.approved = False
                result.violations.extend(single_validation["violations"])
                result.reasons.extend(single_validation["reasons"])
            result.required_position_size = single_validation["required_position_size"]

        # Check portfolio exposure limit (leverage-adjusted)
        leverage_adjusted_exposure = self.portfolio.total_exposure * leverage
        max_allowed_exposure = (
            self.portfolio.total_value * self.config.max_portfolio_exposure
        )

        if leverage_adjusted_exposure >= max_allowed_exposure:
            result.approved = False
            result.violations.append(RiskViolationType.PORTFOLIO_EXPOSURE_EXCEEDED)
            result.reasons.append(
                f"Leverage-adjusted exposure {leverage_adjusted_exposure / self.portfolio.total_value:.2%} "
                f"exceeds max {self.config.max_portfolio_exposure:.2%} "
                f"(leverage={leverage:.1f}x)"
            )

        # Check balance (accounting for leverage)
        required_collateral = self.config.execution_position_size_usd / leverage
        if self.portfolio.cash_balance < required_collateral:
            result.approved = False
            result.violations.append(RiskViolationType.INSUFFICIENT_BALANCE)
            result.reasons.append(
                f"Insufficient collateral: need {required_collateral:.2f} USDT "
                f"(position_size / leverage), have {self.portfolio.cash_balance:.2f} USDT"
            )

        # Populate result metrics
        result.available_capital = self.portfolio.cash_balance
        result.risk_score = self._calculate_risk_score(signal, leverage)

        # Record violations
        if result.violations:
            self._record_violation()
            for reason in result.reasons:
                logger.warning(f"Risk validation failed: {reason}")
                try:
                    violation_type = (
                        result.violations[0].value if result.violations else "UNKNOWN"
                    )
                    risk_signal_rejections.labels(reason=violation_type).inc()
                except Exception as e:
                    logger.warning(f"Failed to record signal rejection metric: {e}")

        if result.approved:
            logger.info(
                f"Signal approved: {signal.signal.value} "
                f"(confidence={signal.confidence:.2%}, leverage={leverage:.1f}x, "
                f"risk_score={result.risk_score:.2f})"
            )

        return result

    def _validate_pair_position(
        self, signal: PairStrategySignal, leverage: float
    ) -> Dict:
        """Validate pair trading position against risk limits.

        For pairs trading, we validate both legs together as atomic unit.
        Active pair checking is handled by ExecutionEngine.

        Args:
            signal: PairStrategySignal with both legs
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

        symbol1, symbol2 = signal.pair

        # Calculate total pair exposure (both legs)
        total_pair_exposure = 0.0
        for symbol in [symbol1, symbol2]:
            if symbol in self.positions:
                position = self.positions[symbol]
                total_pair_exposure += position.quantity * position.entry_price

        # Check pair position limit (use position_limit_per_pair config)
        max_pair_value = (
            self.portfolio.total_value * self.config.position_limit_per_pair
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
            self.portfolio.cash_balance,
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

    def _validate_single_position(
        self, signal: StrategySignal, leverage: float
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

        # Get current exposure
        current_exposure = 0.0
        if symbol in self.positions:
            position = self.positions[symbol]
            current_exposure = position.quantity * position.entry_price

        # Check position limit
        max_position_value = self.portfolio.total_value * self.config.max_position_size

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
            0, min(max_position_value - current_exposure, self.portfolio.cash_balance)
        )

        return result

    def _calculate_risk_score(self, signal: StrategySignal, leverage: float) -> float:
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
        # Factor 1: Portfolio exposure (30% weight)
        exposure_ratio = (
            self.portfolio.total_exposure / self.portfolio.total_value
            if self.portfolio.total_value > 0
            else 0
        )
        exposure_score = min(1.0, exposure_ratio / self.config.max_portfolio_exposure)

        # Factor 2: Signal confidence (25% weight) - inverse (low confidence = high risk)
        confidence_score = 1.0 - signal.confidence

        # Factor 3: Correlation/spread risk (25% weight) - pair-specific
        correlation_score = 0.0
        if isinstance(signal, PairStrategySignal):
            # For pairs: low correlation or extreme z-score = higher risk
            correlation_risk = max(0, 1.0 - (signal.correlation / 0.9))  # 0.9 = ideal
            zscore_risk = min(1.0, abs(signal.z_score) / 5.0)  # 5.0 = extreme
            correlation_score = (correlation_risk + zscore_risk) / 2

        # Factor 4: Leverage risk (20% weight)
        leverage_score = min(
            1.0, (leverage - 1.0) / (self.config.conservative_leverage_limit - 1.0)
        )

        # Weighted average
        risk_score = (
            exposure_score * 0.30
            + confidence_score * 0.25
            + correlation_score * 0.25
            + leverage_score * 0.20
        )

        return min(1.0, risk_score)
