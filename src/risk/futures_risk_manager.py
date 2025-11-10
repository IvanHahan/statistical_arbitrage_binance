"""Base risk management system for trading operations.

Provides core risk management functionality that can be extended
for specific trading strategies (pairs trading, momentum, etc.).

Design principles (per design.md §2.1):
- Fail Safe: All trading halts immediately if risk manager unavailable
- Defense in Depth: Multiple layers (position limit + daily VaR + circuit breaker)
- Configuration Over Code: All thresholds in config files, not hardcoded
"""

from abc import abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional, Tuple

from src.monitoring.metrics import (
    risk_circuit_breaker_trips,
    risk_daily_loss_percent,
    risk_portfolio_exposure,
    risk_var_95,
)
from src.risk.base_risk_manager import BaseRiskManager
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
    position_limit_per_pair: float = 0.2  # 20% per pair
    emergency_stop_threshold: int = 5  # Circuit breaker opens after 5 violations
    recovery_timeout_seconds: int = 300  # 5 minute recovery window
    min_signal_confidence: float = 0.5  # Reject signals below 50% confidence
    execution_position_size_usd: float = 100.0  # Injected from ExecutionConfig
    # Futures-specific
    max_leverage: float = 20.0  # Hard limit (Binance maximum)
    conservative_leverage_limit: float = 5.0  # Conservative limit for pairs trading
    min_liquidation_distance: float = 0.5  # 50% distance to liquidation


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


class FuturesRiskManager(BaseRiskManager):
    """Abstract base class for risk management.

    Subclasses implement strategy-specific validation logic
    while inheriting common risk controls (circuit breaker, VaR, etc.).
    """

    def __init__(self, config: RiskConfig, initial_balance: float = 10000.0):
        """Initialize risk manager.

        Args:
            config: Risk configuration parameters
            initial_balance: Starting portfolio balance in USDT
        """
        self.config = config
        self.portfolio = PortfolioMetrics(
            total_value=initial_balance,
            cash_balance=initial_balance,
        )
        self.positions: Dict[str, Position] = {}

        # Circuit breaker state
        self.circuit_breaker_state = CircuitBreakerState.CLOSED
        self.violation_count = 0
        self.last_violation_time: Optional[datetime] = None

        logger.info(
            f"Initialized {self.__class__.__name__} with balance={initial_balance} USDT, "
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
        pass

    def _validate_common_checks(
        self, signal: StrategySignal, leverage: float = 1.0
    ) -> Optional[RiskValidationResult]:
        """Perform common risk checks applicable to all strategies.

        Returns None if all checks pass, otherwise returns rejection result.

        Args:
            signal: Signal to validate
            leverage: Leverage multiplier

        Returns:
            RiskValidationResult if validation fails, None if passes
        """
        result = RiskValidationResult(approved=True)

        # Check 0: Portfolio value sanity check
        if self.portfolio.total_value <= 0:
            result.approved = False
            result.violations.append(RiskViolationType.INSUFFICIENT_BALANCE)
            result.reasons.append(
                f"Invalid portfolio value: {self.portfolio.total_value:.2f} USDT"
            )
            return result

        # Check 1: Circuit breaker state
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
            self._record_violation()
            return result

        # Check 3: Leverage validation
        approved, rejection_reason = self.validate_leverage(
            leverage, str(signal.symbol if hasattr(signal, "symbol") else signal.pair)
        )
        if not approved:
            result.approved = False
            result.violations.append(RiskViolationType.POSITION_LIMIT_EXCEEDED)
            result.reasons.append(rejection_reason)
            self._record_violation()
            return result

        # Check 4: Daily VaR limit (leverage-adjusted)
        effective_var_limit = self.config.daily_var_limit
        if leverage > 1.0:
            effective_var_limit = self.config.daily_var_limit / (leverage**0.5)

        var_utilization = abs(self.portfolio.daily_loss) / self.portfolio.total_value
        if var_utilization >= effective_var_limit:
            result.approved = False
            result.violations.append(RiskViolationType.DAILY_VAR_LIMIT_EXCEEDED)
            result.reasons.append(
                f"Daily loss {var_utilization:.2%} exceeds leverage-adjusted VaR limit "
                f"{effective_var_limit:.2%} (leverage={leverage:.1f}x)"
            )
            self._record_violation()
            return result

        # All common checks passed
        return None

    def validate_leverage(
        self, leverage: float, symbol: str = ""
    ) -> Tuple[bool, Optional[str]]:
        """Validate leverage ratio against risk limits.

        Args:
            leverage: Requested leverage ratio (1.0 = no leverage, 5.0 = 5x)
            symbol: Optional symbol for logging context

        Returns:
            Tuple of (approved: bool, rejection_reason: Optional[str])
        """
        if leverage < 1.0:
            return False, f"Invalid leverage {leverage:.2f}x: must be >= 1.0"

        if leverage > self.config.max_leverage:
            return False, (
                f"Leverage {leverage:.2f}x exceeds hard limit "
                f"{self.config.max_leverage:.2f}x"
            )

        if leverage > self.config.conservative_leverage_limit:
            logger.warning(
                f"Leverage {leverage:.2f}x exceeds conservative limit "
                f"{self.config.conservative_leverage_limit:.2f}x for {symbol}. "
                f"Proceeding with elevated risk."
            )

        logger.debug(
            f"Leverage validation passed: {leverage:.2f}x for {symbol} "
            f"(limit: {self.config.conservative_leverage_limit:.2f}x)"
        )
        return True, None

    def calculate_liquidation_price(
        self,
        entry_price: float,
        leverage: float,
        side: str,
        margin_mode: str = "ISOLATED",
    ) -> float:
        """Calculate liquidation price for a futures position.

        Args:
            entry_price: Position entry price
            leverage: Leverage ratio used
            side: 'BUY' (long) or 'SELL' (short)
            margin_mode: 'ISOLATED' or 'CROSSED'

        Returns:
            Estimated liquidation price
        """
        if margin_mode == "CROSSED":
            logger.warning(
                "Liquidation price calculation for CROSSED margin is approximate"
            )

        liquidation_distance = 1.0 / leverage

        if side.upper() == "BUY":
            liquidation_price = entry_price * (1 - liquidation_distance)
        else:
            liquidation_price = entry_price * (1 + liquidation_distance)

        logger.debug(
            f"Liquidation price calculated: entry={entry_price:.2f}, "
            f"leverage={leverage:.2f}x, side={side} -> "
            f"liquidation={liquidation_price:.2f}"
        )

        return liquidation_price

    def check_liquidation_risk(
        self,
        entry_price: float,
        current_price: float,
        leverage: float,
        side: str,
        margin_mode: str = "ISOLATED",
    ) -> Tuple[bool, float, Optional[str]]:
        """Check if position is at risk of liquidation.

        Args:
            entry_price: Position entry price
            current_price: Current market price
            leverage: Leverage ratio used
            side: 'BUY' or 'SELL'
            margin_mode: 'ISOLATED' or 'CROSSED'

        Returns:
            Tuple of (approved, distance_pct, rejection_reason)
        """
        liquidation_price = self.calculate_liquidation_price(
            entry_price, leverage, side, margin_mode
        )

        if side.upper() == "BUY":
            distance = (current_price - liquidation_price) / entry_price
        else:
            distance = (liquidation_price - current_price) / entry_price

        if distance < self.config.min_liquidation_distance:
            return (
                False,
                distance,
                (
                    f"Liquidation risk too high: {distance:.2%} distance to liquidation "
                    f"(minimum: {self.config.min_liquidation_distance:.2%})"
                ),
            )

        return True, distance, None

    def record_trade(
        self,
        symbol: str,
        entry_price: float,
        quantity: float,
        stop_loss_price: float,
    ) -> None:
        """Record an executed trade for position tracking.

        Args:
            symbol: Trading pair symbol
            entry_price: Execution price
            quantity: Position size
            stop_loss_price: Stop loss level
        """
        base = symbol.replace("USDT", "").replace("BUSD", "")
        quote = "USDT" if "USDT" in symbol else "BUSD"

        self.positions[symbol] = Position(
            pair=(base, quote),
            entry_price=entry_price,
            quantity=quantity,
            entry_time=datetime.utcnow(),
            stop_loss_price=stop_loss_price,
        )
        logger.info(
            f"Position recorded: {symbol} @ {entry_price} x {quantity}, "
            f"stop loss @ {stop_loss_price}"
        )

    def close_position(self, symbol: str, exit_price: float) -> Optional[float]:
        """Close a position and calculate P&L.

        Args:
            symbol: Symbol to close
            exit_price: Exit price

        Returns:
            Realized P&L if position existed, None otherwise
        """
        if symbol not in self.positions:
            logger.warning(f"Attempted to close non-existent position: {symbol}")
            return None

        position = self.positions[symbol]
        pnl = (exit_price - position.entry_price) * position.quantity

        # Update portfolio metrics
        self.portfolio.realized_pnl += pnl
        self.portfolio.daily_loss = min(0, self.portfolio.realized_pnl)

        del self.positions[symbol]
        logger.info(f"Position closed: {symbol} @ {exit_price}, PNL={pnl:.2f} USDT")

        return pnl

    def update_portfolio(
        self, total_value: float, cash_balance: float, current_prices: Dict[str, float]
    ) -> PortfolioMetrics:
        """Update portfolio metrics with current market state.

        Args:
            total_value: Current total portfolio value
            cash_balance: Available cash
            current_prices: Dict of symbol -> current price

        Returns:
            Updated portfolio metrics
        """
        self.portfolio.total_value = total_value
        self.portfolio.cash_balance = cash_balance
        self.portfolio.timestamp = datetime.utcnow()

        # Calculate total exposure and unrealized PnL
        total_exposure = 0.0
        unrealized_pnl = 0.0

        for symbol, position in self.positions.items():
            if symbol in current_prices:
                current_price = current_prices[symbol]
                position_value = position.quantity * current_price
                total_exposure += position_value

                # Calculate unrealized PnL
                pnl = (current_price - position.entry_price) * position.quantity
                unrealized_pnl += pnl

        self.portfolio.total_exposure = total_exposure
        self.portfolio.unrealized_pnl = unrealized_pnl

        # Emit Prometheus metrics
        try:
            if self.portfolio.total_value > 0:
                daily_loss_pct = (
                    abs(self.portfolio.daily_loss) / self.portfolio.total_value * 100
                )
                risk_daily_loss_percent.set(daily_loss_pct)
                exposure_pct = (
                    self.portfolio.total_exposure / self.portfolio.total_value * 100
                )
                risk_portfolio_exposure.set(exposure_pct)
                risk_var_95.set(daily_loss_pct * 1.645)
        except Exception as e:
            logger.warning(f"Failed to emit portfolio metrics: {e}")

        return self.portfolio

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
            Dict with circuit breaker state, portfolio metrics, positions
        """
        return {
            "circuit_breaker_state": self.circuit_breaker_state.value,
            "violation_count": self.violation_count,
            "portfolio_value": self.portfolio.total_value,
            "cash_balance": self.portfolio.cash_balance,
            "total_exposure": self.portfolio.total_exposure,
            "unrealized_pnl": self.portfolio.unrealized_pnl,
            "realized_pnl": self.portfolio.realized_pnl,
            "daily_loss": self.portfolio.daily_loss,
            "open_positions": len(self.positions),
            "last_update": self.portfolio.timestamp.isoformat(),
        }
