"""Base risk management system for trading operations.

Provides core risk management functionality that can be extended
for specific trading strategies (pairs trading, momentum, etc.).

Design principles (per design.md §2.1):
- Fail Safe: All trading halts immediately if risk manager unavailable
- Defense in Depth: Multiple layers (position limit + daily VaR + circuit breaker)
- Configuration Over Code: All thresholds in config files, not hardcoded

Refactored: RiskManager delegates portfolio tracking to PortfolioManager.
RiskManager is responsible ONLY for validation, circuit breaker, and risk checks.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional

from pydantic import BaseModel

from src.monitoring.metrics import (
    risk_circuit_breaker_trips,
    risk_daily_loss_percent,
    risk_portfolio_exposure,
    risk_var_95,
)
from src.portfolio.portfolio_manager import PortfolioManager
from src.strategies.base_strategy import StrategySignal
from src.utils.logging import logger


class CircuitBreakerState(Enum):
    """Circuit breaker operational states."""

    CLOSED = "CLOSED"  # Normal operation, allows trading
    OPEN = "OPEN"  # Trading halted, too many violations
    HALF_OPEN = "HALF_OPEN"  # Recovery mode, testing if conditions restored


class RiskViolationType(Enum):
    """Types of risk violations detected."""

    POSITION_LIMIT_EXCEEDED = "POSITION_LIMIT_EXCEEDED"
    DAILY_VAR_LIMIT_EXCEEDED = "DAILY_VAR_LIMIT_EXCEEDED"
    PORTFOLIO_EXPOSURE_EXCEEDED = "PORTFOLIO_EXPOSURE_EXCEEDED"
    INSUFFICIENT_BALANCE = "INSUFFICIENT_BALANCE"
    PRICE_IMPACT_EXCESSIVE = "PRICE_IMPACT_EXCESSIVE"
    CORRELATION_TOO_LOW = "CORRELATION_TOO_LOW"


class RiskConfig(BaseModel):
    """Base risk management configuration.

    Attributes:
        max_position_size: Max position size as fraction of portfolio (0.0-1.0)
        max_portfolio_exposure: Max total exposure as fraction of portfolio
        daily_var_limit: Daily VaR limit as fraction of portfolio
        var_confidence_level: Confidence level for VaR calculation (0.95 = 95%)
        position_limit_per_pair: Max exposure per trading pair
        emergency_stop_threshold: Circuit breaker threshold (consecutive violations)
        recovery_timeout_seconds: Time before circuit breaker recovery attempt
        min_signal_confidence: Minimum confidence to accept signal
        execution_position_size_usd: Position size from ExecutionConfig (injected, not user-set)
        max_leverage: Maximum allowed leverage (hard limit, default 20x per Binance)
        conservative_leverage_limit: Conservative leverage limit for strategies (default 5x)
        min_liquidation_distance: Minimum distance to liquidation price (% of entry price)
    """

    max_position_size: float = 0.1  # 10% of portfolio per position
    max_portfolio_exposure: float = 0.5  # 50% total exposure
    daily_var_limit: float = (
        0.02  # 2% daily loss limit (reduced from spot due to leverage)
    )
    var_confidence_level: float = 0.95  # 95% confidence level
    emergency_stop_threshold: int = 5  # Circuit breaker opens after 5 violations
    recovery_timeout_seconds: int = 300  # 5 minute recovery window
    min_signal_confidence: float = 0.5  # Reject signals below 50% confidence
    execution_position_size_usd: float = 100.0  # Injected from ExecutionConfig


@dataclass
class RiskValidationResult:
    """Result of risk validation for a proposed trade.

    Attributes:
        approved: Whether trade passed all risk checks
        violations: List of violation types detected
        required_position_size: Calculated position size for trade
        available_capital: Capital available for this trade
        risk_score: Overall risk score 0-1 (1 = highest risk)
        reasons: Human-readable explanation of decisions
    """

    approved: bool
    violations: List[RiskViolationType] = field(default_factory=list)
    required_position_size: float = 0.0
    available_capital: float = 0.0
    risk_score: float = 0.0
    reasons: List[str] = field(default_factory=list)


class BaseRiskManager(ABC):
    """Abstract base class for risk management.

    Subclasses implement strategy-specific validation logic
    while inheriting common risk controls (circuit breaker, VaR, etc.).

    Delegates portfolio tracking to PortfolioManager - RiskManager is
    read-only for portfolio state.
    """

    def __init__(
        self,
        config: RiskConfig,
        portfolio_manager: PortfolioManager,
    ):
        """Initialize risk manager.

        Args:
            config: Risk configuration parameters
            portfolio_manager: PortfolioManager instance for reading portfolio state
        """
        self.config = config
        self.portfolio_manager = portfolio_manager

        # Circuit breaker state
        self.circuit_breaker_state = CircuitBreakerState.CLOSED
        self.violation_count = 0
        self.last_violation_time: Optional[datetime] = None

        logger.info(
            f"Initialized {self.__class__.__name__} with "
            f"max_position_size={config.max_position_size:.2%}, "
            f"daily_var_limit={config.daily_var_limit:.2%}"
        )

    @abstractmethod
    def validate_signal(self, signal: StrategySignal) -> RiskValidationResult:
        """Validate a strategy signal against risk constraints.

        Subclasses must implement strategy-specific validation logic.

        Args:
            signal: StrategySignal to validate

        Returns:
            RiskValidationResult with approval decision and reasoning
        """
        common_result = self._validate_common_checks(signal)
        if common_result is not None:
            return common_result

    def _finalize_validation_result(
        self, result: RiskValidationResult, signal: StrategySignal
    ) -> RiskValidationResult:
        """Finalize validation result with violation recording and logging.

        Call this at the end of validate_signal() in all subclasses.

        Args:
            result: Validation result to finalize
            signal: Signal that was validated

        Returns:
            Same result (for convenience)
        """
        # Record violations for circuit breaker
        if result.violations:
            self._record_violation()
            for reason in result.reasons:
                logger.warning(f"Risk validation failed: {reason}")
                try:
                    from src.monitoring.metrics import risk_signal_rejections

                    violation_type = (
                        result.violations[0].value if result.violations else "UNKNOWN"
                    )
                    risk_signal_rejections.labels(reason=violation_type).inc()
                except Exception as e:
                    logger.warning(f"Failed to record signal rejection metric: {e}")

        # Log approval
        if result.approved:
            leverage = signal.leverage if hasattr(signal, "leverage") else 1.0
            logger.info(
                f"Signal approved: {signal.signal.value} "
                f"(confidence={signal.confidence:.2%}, leverage={leverage:.1f}x, "
                f"risk_score={result.risk_score:.2f})"
            )

        return result

    def _validate_common_checks(
        self, signal: StrategySignal
    ) -> Optional[RiskValidationResult]:
        """Perform common risk checks applicable to all strategies.

        Returns None if all checks pass, otherwise returns rejection result.

        Args:
            signal: Signal to validate

        Returns:
            RiskValidationResult if validation fails, None if passes
        """
        from src.strategies.base_strategy import SignalAction

        result = RiskValidationResult(approved=True)

        # Determine if this is an exit signal (reduce risk) vs entry signal (add risk)
        is_exit_signal = signal.action == SignalAction.EXIT

        # Get current portfolio metrics from PortfolioManager
        portfolio_metrics = self.portfolio_manager.get_portfolio_metrics(
            symbol_prices={}  # Will use latest cached prices
        )

        # Check 0: Portfolio value sanity check
        if portfolio_metrics.total_balance <= 0:
            result.approved = False
            result.violations.append(RiskViolationType.INSUFFICIENT_BALANCE)
            result.reasons.append(
                f"Invalid portfolio value: {portfolio_metrics.total_balance:.2f} USDT"
            )
            return result

        # Check 1: Circuit breaker state
        # CRITICAL: Allow exits even when circuit breaker is OPEN (to reduce risk)
        if (
            self.circuit_breaker_state == CircuitBreakerState.OPEN
            and not is_exit_signal
        ):
            result.approved = False
            result.violations.append(RiskViolationType.PRICE_IMPACT_EXCESSIVE)
            result.reasons.append(
                f"Circuit breaker OPEN: {self.violation_count} violations detected. "
                f"Recovery attempted after {self.config.recovery_timeout_seconds}s. "
                f"Only EXIT signals allowed."
            )
            return result

        # Check 2: Signal confidence threshold
        # CRITICAL: Skip confidence check for exits (emergency exits may have low confidence)
        if not is_exit_signal and signal.confidence < self.config.min_signal_confidence:
            result.approved = False
            result.violations.append(RiskViolationType.CORRELATION_TOO_LOW)
            result.reasons.append(
                f"Signal confidence {signal.confidence:.2f} below "
                f"minimum {self.config.min_signal_confidence}"
            )
            self._record_violation()
            return result

        return None

    def _record_violation(self) -> None:
        """Record a risk violation for circuit breaker tracking."""
        self.violation_count += 1
        self.last_violation_time = datetime.utcnow()

        logger.warning(
            f"Risk violation #{self.violation_count} recorded "
            f"(threshold: {self.config.emergency_stop_threshold})"
        )

        # Check if circuit breaker should trip
        if self.violation_count >= self.config.emergency_stop_threshold:
            self._trip_circuit_breaker()

    def _trip_circuit_breaker(self) -> None:
        """Trip the circuit breaker to halt trading."""
        if self.circuit_breaker_state != CircuitBreakerState.OPEN:
            self.circuit_breaker_state = CircuitBreakerState.OPEN
            logger.critical(
                f"CIRCUIT BREAKER TRIPPED: {self.violation_count} violations detected. "
                f"All trading halted. Will attempt recovery in "
                f"{self.config.recovery_timeout_seconds}s"
            )
            # Emit metric
            try:
                risk_circuit_breaker_trips.inc()
            except Exception as e:
                logger.warning(f"Failed to emit circuit breaker metric: {e}")

    def attempt_circuit_breaker_recovery(self) -> bool:
        """Attempt to recover from circuit breaker OPEN state.

        Returns:
            True if recovery successful, False otherwise
        """
        if self.circuit_breaker_state != CircuitBreakerState.OPEN:
            return True

        if self.last_violation_time is None:
            logger.error("Cannot recover: no violation timestamp")
            return False

        time_since_violation = (
            datetime.utcnow() - self.last_violation_time
        ).total_seconds()

        if time_since_violation < self.config.recovery_timeout_seconds:
            logger.info(
                f"Recovery attempt too early: {time_since_violation:.0f}s < "
                f"{self.config.recovery_timeout_seconds}s"
            )
            return False

        # Enter half-open state for testing
        self.circuit_breaker_state = CircuitBreakerState.HALF_OPEN
        logger.info("Circuit breaker entering HALF_OPEN state for testing")
        return False  # Not fully recovered yet

    def reset_circuit_breaker(self) -> None:
        """Manually reset circuit breaker (admin function)."""
        self.circuit_breaker_state = CircuitBreakerState.CLOSED
        self.violation_count = 0
        self.last_violation_time = None
        logger.info("Circuit breaker manually reset to CLOSED state")

    def get_status(self) -> Dict:
        """Get current risk manager status and metrics.

        Returns:
            Dict with circuit breaker state, portfolio metrics from PortfolioManager
        """
        # Get portfolio metrics from PortfolioManager
        portfolio_metrics = self.portfolio_manager.get_portfolio_metrics(
            symbol_prices={}
        )

        # Emit Prometheus metrics
        try:
            if portfolio_metrics.total_balance > 0:
                daily_loss_pct = (
                    abs(portfolio_metrics.daily_loss)
                    / portfolio_metrics.total_balance
                    * 100
                )
                risk_daily_loss_percent.set(daily_loss_pct)
                exposure_pct = (
                    portfolio_metrics.total_exposure
                    / portfolio_metrics.total_balance
                    * 100
                )
                risk_portfolio_exposure.set(exposure_pct)
                risk_var_95.set(daily_loss_pct * 1.645)
        except Exception as e:
            logger.warning(f"Failed to emit portfolio metrics: {e}")

        return {
            "circuit_breaker_state": self.circuit_breaker_state.value,
            "violation_count": self.violation_count,
            "portfolio_value": portfolio_metrics.total_balance,
            "cash_balance": portfolio_metrics.cash_balance,
            "total_exposure": portfolio_metrics.total_exposure,
            "unrealized_pnl": portfolio_metrics.unrealized_pnl,
            "realized_pnl": portfolio_metrics.realized_pnl,
            "daily_loss": portfolio_metrics.daily_loss,
            "open_positions": portfolio_metrics.num_open_positions,
            "last_update": portfolio_metrics.timestamp.isoformat(),
        }
