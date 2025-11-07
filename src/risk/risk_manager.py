"""Risk management system for trading operations.

Enforces portfolio limits, validates trading decisions, and manages
risk controls including position sizing, VaR limits, and circuit breakers.

Design principles (per design.md §2.1):
- Fail Safe: All trading halts immediately if risk manager unavailable
- Defense in Depth: Multiple layers (position limit + daily VaR + circuit breaker)
- Configuration Over Code: All thresholds in config files, not hardcoded
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional, Tuple

import numpy as np

from src.monitoring.metrics import (
    risk_circuit_breaker_trips,
    risk_daily_loss_percent,
    risk_portfolio_exposure,
    risk_signal_rejections,
    risk_var_95,
)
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


@dataclass
class RiskConfig:
    """Risk management configuration.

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
    """

    max_position_size: float = 0.1  # 10% of portfolio per position
    max_portfolio_exposure: float = 0.5  # 50% total exposure
    daily_var_limit: float = 0.02  # 2% daily loss limit
    var_confidence_level: float = 0.95  # 95% confidence level
    position_limit_per_pair: float = 0.2  # 20% per pair
    emergency_stop_threshold: int = 5  # Circuit breaker opens after 5 violations
    recovery_timeout_seconds: int = 300  # 5 minute recovery window
    min_signal_confidence: float = 0.5  # Reject signals below 50% confidence
    execution_position_size_usd: float = 100.0  # Injected from ExecutionConfig


@dataclass
class Position:
    """Represents an open trading position.

    Attributes:
        pair: Trading pair (base, quote)
        entry_price: Price at which position was opened
        quantity: Number of units held
        entry_time: When position was opened
        stop_loss_price: Stop loss level
    """

    pair: Tuple[str, str]
    entry_price: float
    quantity: float
    entry_time: datetime
    stop_loss_price: float


@dataclass
class PortfolioMetrics:
    """Real-time portfolio performance metrics.

    Attributes:
        total_value: Current portfolio value in USDT
        cash_balance: Available cash balance
        open_positions: Dict of symbol -> Position
        total_exposure: Sum of all position values
        unrealized_pnl: Unrealized profit/loss
        realized_pnl: Realized profit/loss (daily)
        daily_loss: Loss accumulated today
        var_daily: Calculated daily VaR (95% confidence)
        timestamp: Last update time
    """

    total_value: float = 0.0
    cash_balance: float = 0.0
    open_positions: Dict[str, Position] = field(default_factory=dict)
    total_exposure: float = 0.0
    unrealized_pnl: float = 0.0
    realized_pnl: float = 0.0
    daily_loss: float = 0.0
    var_daily: float = 0.0
    timestamp: datetime = field(default_factory=datetime.utcnow)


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


class RiskManager:
    """Manages all trading risk controls and portfolio limits.

    Responsibilities per design.md §3.2:
    - ✅ Validate proposed trades against risk limits
    - ✅ Calculate portfolio exposure and VaR
    - ✅ Implement circuit breakers and emergency stops
    - ✅ Monitor real-time portfolio metrics
    - ❌ NOT: Generate trading signals
    - ❌ NOT: Execute orders directly

    Uses Defense in Depth (design.md §2.1):
    1. Individual trade stop-loss
    2. Position-level limits
    3. Daily VaR limit
    4. Emergency circuit breaker
    """

    def __init__(self, config: RiskConfig):
        """Initialize risk manager with configuration.

        Args:
            config: RiskConfig with all limit thresholds
        """
        self.config = config
        self.portfolio = PortfolioMetrics()
        self.portfolio.total_value = 1000.0  # Default starting capital
        self.portfolio.cash_balance = 1000.0

        # Circuit breaker state machine
        self.circuit_breaker_state = CircuitBreakerState.CLOSED
        self.violation_count = 0
        self.last_violation_time: Optional[datetime] = None

        # Risk history for VaR calculation (last 30 days of daily returns)
        self.daily_returns: List[float] = []
        self.max_history_size = 30

        # Position tracking
        self.positions: Dict[str, Position] = {}

        logger.info(
            f"RiskManager initialized with max_position_size={config.max_position_size}, "
            f"daily_var_limit={config.daily_var_limit}"
        )

    def set_portfolio_balance(self, balance: float) -> None:
        """Set current portfolio balance.

        Args:
            balance: Current portfolio total value in USDT
        """
        self.portfolio.total_value = balance
        self.portfolio.cash_balance = balance - self.portfolio.total_exposure
        self.portfolio.timestamp = datetime.utcnow()
        logger.debug(f"Portfolio balance updated: {balance} USDT")

    def update_portfolio_metrics(
        self,
        cash_balance: float,
        positions: Dict[str, Tuple[float, float]] = None,
    ) -> PortfolioMetrics:
        """Update portfolio metrics with current state.

        Args:
            cash_balance: Current cash available
            positions: Dict of symbol -> (quantity, current_price)

        Returns:
            Updated PortfolioMetrics
        """
        self.portfolio.cash_balance = cash_balance

        # Calculate total exposure and unrealized P&L
        total_exposure = 0.0
        unrealized_pnl = 0.0

        if positions:
            for symbol, (quantity, current_price) in positions.items():
                if symbol in self.positions:
                    position = self.positions[symbol]
                    position_value = quantity * current_price
                    total_exposure += position_value
                    unrealized_pnl += position_value - (
                        position.quantity * position.entry_price
                    )

        self.portfolio.total_exposure = total_exposure
        self.portfolio.unrealized_pnl = unrealized_pnl
        self.portfolio.total_value = cash_balance + total_exposure
        self.portfolio.timestamp = datetime.utcnow()

        # Emit Prometheus metrics
        try:
            if self.portfolio.total_value > 0:
                daily_loss_pct = (
                    self.portfolio.daily_loss / self.portfolio.total_value * 100
                )
                risk_daily_loss_percent.set(daily_loss_pct)
                exposure_pct = (
                    self.portfolio.total_exposure / self.portfolio.total_value * 100
                )
                risk_portfolio_exposure.set(exposure_pct)
                # VaR is estimated from daily loss
                risk_var_95.set(daily_loss_pct * 1.645)  # 95% confidence approximation
        except Exception as e:
            logger.warning(f"Failed to emit portfolio metrics: {e}")

        return self.portfolio

    def validate_signal(self, signal: StrategySignal) -> RiskValidationResult:
        """Validate a strategy signal against all risk constraints.

        This is the main gatekeeper function that prevents risky trades.
        Uses Defense in Depth: checks signal confidence, position limits,
        portfolio exposure, VaR, and circuit breaker state.

        For pair signals (PAIR_ENTRY/PAIR_EXIT), validates both legs together
        as a single atomic unit.

        Args:
            signal: StrategySignal to validate

        Returns:
            RiskValidationResult with approval decision and reasoning
        """
        result = RiskValidationResult(approved=True)

        # Check 0: Portfolio value sanity check (handle edge cases)
        if self.portfolio.total_value <= 0:
            result.approved = False
            result.violations.append(RiskViolationType.INSUFFICIENT_BALANCE)
            result.reasons.append(
                f"Invalid portfolio value: {self.portfolio.total_value:.2f} USDT"
            )
            return result

        # Check 1: Circuit breaker state (fail-safe principle)
        if self.circuit_breaker_state == CircuitBreakerState.OPEN:
            result.approved = False
            result.violations.append(RiskViolationType.PRICE_IMPACT_EXCESSIVE)
            result.reasons.append(
                f"Circuit breaker OPEN: {self.violation_count} violations detected. "
                f"Recovery attempted after {self.config.recovery_timeout_seconds}s"
            )
            return result

        # Check 2: Signal confidence threshold
        if signal.confidence < self.config.min_signal_confidence:
            result.approved = False
            result.violations.append(RiskViolationType.CORRELATION_TOO_LOW)
            result.reasons.append(
                f"Signal confidence {signal.confidence:.2f} below "
                f"minimum {self.config.min_signal_confidence}"
            )
            # Record violation for circuit breaker tracking
            self._record_violation()
            return result

        # Check 3: Daily VaR limit
        var_utilization = self.portfolio.daily_loss / self.portfolio.total_value
        if var_utilization >= self.config.daily_var_limit:
            result.approved = False
            result.violations.append(RiskViolationType.DAILY_VAR_LIMIT_EXCEEDED)
            result.reasons.append(
                f"Daily loss {var_utilization:.2%} exceeds VaR limit "
                f"{self.config.daily_var_limit:.2%}"
            )

        # Check 4: Position size calculation and limits
        # For pair signals, validate both legs together
        if signal.is_pair_signal():
            pair_validation = self._validate_pair_position(signal)
            if not pair_validation["approved"]:
                result.approved = False
                result.violations.extend(pair_validation["violations"])
                result.reasons.extend(pair_validation["reasons"])
            result.required_position_size = pair_validation["required_position_size"]
        else:
            # Legacy single-leg validation
            # For pairs like ("BTCUSDT", "ETHUSDT"), we track positions by first symbol
            # Get the primary symbol from the pair tuple
            primary_symbol = (
                signal.pair[0]
                if isinstance(signal.pair, (tuple, list))
                else signal.pair
            )

            # Get current exposure for this symbol
            if primary_symbol in self.positions:
                position = self.positions[primary_symbol]
                current_pair_exposure = position.quantity * position.entry_price
            else:
                current_pair_exposure = 0.0

            max_position_value = (
                self.portfolio.total_value * self.config.max_position_size
            )
            # Reject if position already at or exceeding limit
            if (
                current_pair_exposure >= max_position_value
                and current_pair_exposure > 0
            ):
                result.approved = False
                result.violations.append(RiskViolationType.POSITION_LIMIT_EXCEEDED)
                result.reasons.append(
                    f"Position size limit reached: current {current_pair_exposure:.2f} USDT "
                    f">= max {max_position_value:.2f} USDT"
                )

            # Populate result metrics
            result.required_position_size = min(
                max_position_value - current_pair_exposure,
                self.portfolio.cash_balance,
            )

        # Check 5: Portfolio exposure limit
        if (
            self.portfolio.total_exposure
            >= self.portfolio.total_value * self.config.max_portfolio_exposure
        ):
            result.approved = False
            result.violations.append(RiskViolationType.PORTFOLIO_EXPOSURE_EXCEEDED)
            result.reasons.append(
                f"Portfolio exposure {self.portfolio.total_exposure / self.portfolio.total_value:.2%} "
                f"exceeds max {self.config.max_portfolio_exposure:.2%}"
            )

        # Check 6: Insufficient balance
        if self.portfolio.cash_balance <= 0:
            result.approved = False
            result.violations.append(RiskViolationType.INSUFFICIENT_BALANCE)
            result.reasons.append(
                f"Insufficient balance: {self.portfolio.cash_balance:.2f} USDT available"
            )

        # Populate remaining result metrics
        result.available_capital = self.portfolio.cash_balance
        result.risk_score = self._calculate_risk_score(signal)

        # Record violation if any detected
        if result.violations:
            self._record_violation()
            for reason in result.reasons:
                logger.warning(f"Risk validation failed: {reason}")
                # Emit rejection metric
                try:
                    violation_type = (
                        result.violations[0].value if result.violations else "UNKNOWN"
                    )
                    risk_signal_rejections.labels(reason=violation_type).inc()
                except Exception as e:
                    logger.warning(f"Failed to record signal rejection metric: {e}")

        if result.approved:
            logger.info(
                f"Signal approved: {signal.signal.value} {signal.pair} "
                f"(confidence={signal.confidence:.2%}, risk_score={result.risk_score:.2f})"
            )

        return result

    def _calculate_risk_score(self, signal: StrategySignal) -> float:
        """Calculate overall risk score for a signal.

        Composite metric combining:
        - Portfolio exposure utilization (higher = more risk)
        - Signal confidence (lower = more risk)
        - Correlation strength (lower = more risk)

        Args:
            signal: StrategySignal to score

        Returns:
            Risk score 0-1 (1 = highest risk)
        """
        exposure_ratio = self.portfolio.total_exposure / self.portfolio.total_value
        exposure_risk = min(exposure_ratio / self.config.max_portfolio_exposure, 1.0)

        confidence_risk = 1.0 - signal.confidence
        correlation_risk = 1.0 - signal.correlation

        # Weighted combination: 40% exposure, 30% confidence, 30% correlation
        risk_score = (
            0.4 * exposure_risk + 0.3 * confidence_risk + 0.3 * correlation_risk
        )

        return min(max(risk_score, 0.0), 1.0)

    def _validate_pair_position(self, signal: StrategySignal) -> Dict:
        """Validate pair trade position limits (both legs together).

        For pair trades, we need to validate:
        1. Combined USD exposure of both legs doesn't exceed limits
        2. No active pair already exists for these symbols
        3. Sufficient balance for both legs

        Args:
            signal: StrategySignal with is_pair_signal() == True

        Returns:
            Dict with keys: approved (bool), violations (list), reasons (list), required_position_size (float)
        """
        from src.data.operations import ActivePairsCRUD

        result = {
            "approved": True,
            "violations": [],
            "reasons": [],
            "required_position_size": 0.0,
        }

        if not signal.is_pair_signal():
            result["reasons"].append("Not a pair signal")
            return result

        # Extract symbols from pair
        symbol1, symbol2 = signal.pair

        # Check 1: No active pair exists (for PAIR_ENTRY only)
        if signal.signal.value == "PAIR_ENTRY":
            try:
                # Note: This is a sync call in async context - ideally should be async
                # For now, we'll check without blocking
                # In production, RiskManager.validate_signal should be async
                import asyncio

                try:
                    loop = asyncio.get_event_loop()
                    if loop.is_running():
                        # Can't await in sync context, log warning
                        logger.warning(
                            "Cannot check active pairs in sync context - skipping validation"
                        )
                    else:
                        has_active = loop.run_until_complete(
                            ActivePairsCRUD.check_active_pair_exists(symbol1, symbol2)
                        )
                        if has_active:
                            result["approved"] = False
                            result["violations"].append(
                                RiskViolationType.POSITION_LIMIT_EXCEEDED
                            )
                            result["reasons"].append(
                                f"Active pair already exists for {symbol1}/{symbol2}"
                            )
                except RuntimeError:
                    # No event loop, skip check with warning
                    logger.warning(
                        "No event loop available - skipping active pair check"
                    )
            except Exception as e:
                logger.error(f"Error checking active pairs: {e}")

        # Check 2: Calculate combined exposure for both legs
        # Use position size from ExecutionConfig (single source of truth)
        # ExecutionEngine now splits position_size_usd between legs (position_size_usd / 2 per leg)
        # So total pair exposure = execution_position_size_usd (not doubled)
        total_pair_exposure = self.config.execution_position_size_usd

        # Validate against position limits
        max_position_value = self.portfolio.total_value * self.config.max_position_size
        if total_pair_exposure > max_position_value:
            result["approved"] = False
            result["violations"].append(RiskViolationType.POSITION_LIMIT_EXCEEDED)
            result["reasons"].append(
                f"Pair exposure {total_pair_exposure:.2f} USDT exceeds "
                f"max position limit {max_position_value:.2f} USDT"
            )

        # Check 3: Sufficient balance for both legs
        if total_pair_exposure > self.portfolio.cash_balance:
            result["approved"] = False
            result["violations"].append(RiskViolationType.INSUFFICIENT_BALANCE)
            result["reasons"].append(
                f"Insufficient balance for pair: need {total_pair_exposure:.2f} USDT, "
                f"have {self.portfolio.cash_balance:.2f} USDT"
            )

        result["required_position_size"] = total_pair_exposure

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

    def _record_violation(self) -> None:
        """Record a risk violation for circuit breaker logic.

        Tracks consecutive violations and may trigger circuit breaker OPEN state.
        """
        self.violation_count += 1
        self.last_violation_time = datetime.utcnow()

        if self.violation_count >= self.config.emergency_stop_threshold:
            self._open_circuit_breaker()
        else:
            logger.warning(
                f"Risk violation recorded ({self.violation_count}/"
                f"{self.config.emergency_stop_threshold} to circuit breaker trigger)"
            )

    def _open_circuit_breaker(self) -> None:
        """Open circuit breaker, halting all trading immediately.

        Per design.md §2.1 (Fail Safe): If too many risk violations,
        stop trading completely to prevent catastrophic loss.
        """
        self.circuit_breaker_state = CircuitBreakerState.OPEN
        logger.error(
            f"🚨 CIRCUIT BREAKER OPENED: {self.violation_count} risk violations detected. "
            f"Trading halted. Recovery window: {self.config.recovery_timeout_seconds}s"
        )
        # Emit circuit breaker trip metric
        try:
            risk_circuit_breaker_trips.inc()
        except Exception as e:
            logger.warning(f"Failed to record circuit breaker trip metric: {e}")

    def attempt_circuit_breaker_recovery(self) -> bool:
        """Attempt to recover circuit breaker after timeout.

        Transitions to HALF_OPEN state for recovery testing.
        Returns True if recovery succeeded, False if still in OPEN state.
        """
        if self.circuit_breaker_state != CircuitBreakerState.OPEN:
            return True

        if self.last_violation_time is None:
            return False

        time_since_violation = datetime.utcnow() - self.last_violation_time
        if time_since_violation.total_seconds() >= self.config.recovery_timeout_seconds:
            self.circuit_breaker_state = CircuitBreakerState.HALF_OPEN
            self.violation_count = 0
            logger.info(
                f"Circuit breaker entering HALF_OPEN state. Testing recovery..."
            )
            return True

        return False

    def confirm_circuit_breaker_recovery(self) -> None:
        """Confirm successful recovery and close circuit breaker.

        Called after successful trades while in HALF_OPEN state.
        """
        if self.circuit_breaker_state == CircuitBreakerState.HALF_OPEN:
            self.circuit_breaker_state = CircuitBreakerState.CLOSED
            self.violation_count = 0
            logger.info("✅ Circuit breaker CLOSED. Normal operation resumed.")

    def record_trade(
        self,
        symbol: str,
        entry_price: float,
        quantity: float,
        stop_loss_price: float,
    ) -> None:
        """Record an executed trade for position tracking.

        Args:
            symbol: Trading pair symbol (e.g., "BTCUSDT")
            entry_price: Execution price
            quantity: Position size
            stop_loss_price: Stop loss level
        """
        pair = tuple(symbol.split("USDT") if "USDT" in symbol else (symbol, "USDT"))
        self.positions[symbol] = Position(
            pair=pair,
            entry_price=entry_price,
            quantity=quantity,
            entry_time=datetime.utcnow(),
            stop_loss_price=stop_loss_price,
        )
        logger.info(
            f"Position recorded: {symbol} @ {entry_price} x {quantity}, "
            f"stop loss @ {stop_loss_price}"
        )

    def close_position(self, symbol: str) -> None:
        """Close a position, removing it from tracking.

        Args:
            symbol: Trading pair symbol to close
        """
        if symbol in self.positions:
            del self.positions[symbol]
            logger.info(f"Position closed: {symbol}")

    def update_daily_returns(self, daily_return: float) -> None:
        """Record daily return for VaR calculation.

        Args:
            daily_return: Daily P&L as fraction of portfolio
        """
        self.daily_returns.append(daily_return)
        if len(self.daily_returns) > self.max_history_size:
            self.daily_returns.pop(0)

        self.portfolio.daily_loss += daily_return * self.portfolio.total_value

    def calculate_var(self) -> float:
        """Calculate Value at Risk (VaR) at configured confidence level.

        Uses historical daily returns to compute VaR via percentile method.
        Returns 95th percentile of losses (negative returns).

        Returns:
            VaR as fraction of portfolio (e.g., 0.02 = 2% daily loss)
        """
        if len(self.daily_returns) < 5:
            # Insufficient history, use conservative estimate
            return self.config.daily_var_limit

        returns = np.array(self.daily_returns)
        percentile = (1 - self.config.var_confidence_level) * 100
        var = np.percentile(returns, percentile)

        # VaR should be positive (represents potential loss)
        self.portfolio.var_daily = abs(var)
        return self.portfolio.var_daily

    def get_metrics(self) -> Dict:
        """Get current risk metrics for monitoring and alerts.

        Returns:
            Dict with circuit breaker state, position count, VaR, exposure
        """
        return {
            "circuit_breaker_state": self.circuit_breaker_state.value,
            "violation_count": self.violation_count,
            "open_positions": len(self.positions),
            "total_exposure": self.portfolio.total_exposure,
            "total_value": self.portfolio.total_value,
            "cash_balance": self.portfolio.cash_balance,
            "daily_loss": self.portfolio.daily_loss,
            "var_daily": self.calculate_var(),
            "var_daily_pct": f"{self.portfolio.var_daily:.2%}",
            "exposure_ratio": f"{self.portfolio.total_exposure / self.portfolio.total_value:.2%}",
            "timestamp": self.portfolio.timestamp.isoformat(),
        }

    def reset_daily_metrics(self) -> None:
        """Reset daily metrics at start of new trading day.

        Called by monitoring system at daily boundaries.
        """
        self.portfolio.daily_loss = 0.0
        logger.info("Daily metrics reset for new trading day")
