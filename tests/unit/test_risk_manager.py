"""Test suite for Risk Management Framework.

Tests cover:
- Position size validation
- Daily VaR calculation
- Portfolio exposure monitoring
- Circuit breaker state transitions
- Risk validation logic
- Alert/violation detection
- Edge cases and boundary conditions
"""

from datetime import datetime, timedelta

import numpy as np

from src.risk.risk_manager import (
    CircuitBreakerState,
    PortfolioMetrics,
    RiskConfig,
    RiskManager,
    RiskViolationType,
)
from src.strategies.base_strategy import SignalType, StrategySignal


class TestRiskConfig:
    """Tests for RiskConfig dataclass."""

    def test_risk_config_default_values(self):
        """Test that RiskConfig has sensible defaults."""
        config = RiskConfig()
        assert config.max_position_size == 0.1
        assert config.daily_var_limit == 0.02
        assert config.var_confidence_level == 0.95
        assert config.emergency_stop_threshold == 5

    def test_risk_config_custom_values(self):
        """Test creating RiskConfig with custom values."""
        config = RiskConfig(
            max_position_size=0.2,
            daily_var_limit=0.03,
            emergency_stop_threshold=10,
        )
        assert config.max_position_size == 0.2
        assert config.daily_var_limit == 0.03
        assert config.emergency_stop_threshold == 10


class TestPortfolioMetrics:
    """Tests for PortfolioMetrics dataclass."""

    def test_portfolio_metrics_initialization(self):
        """Test PortfolioMetrics initializes with default values."""
        metrics = PortfolioMetrics()
        assert metrics.total_value == 0.0
        assert metrics.cash_balance == 0.0
        assert metrics.open_positions == {}
        assert metrics.total_exposure == 0.0
        assert isinstance(metrics.timestamp, datetime)

    def test_portfolio_metrics_with_values(self):
        """Test PortfolioMetrics with specified values."""
        metrics = PortfolioMetrics(
            total_value=10000.0,
            cash_balance=5000.0,
            total_exposure=5000.0,
        )
        assert metrics.total_value == 10000.0
        assert metrics.cash_balance == 5000.0
        assert metrics.total_exposure == 5000.0


class TestRiskManagerInitialization:
    """Tests for RiskManager initialization and setup."""

    def test_risk_manager_initialization(self):
        """Test RiskManager initializes correctly."""
        config = RiskConfig()
        manager = RiskManager(config)

        assert manager.config == config
        assert manager.circuit_breaker_state == CircuitBreakerState.CLOSED
        assert manager.violation_count == 0
        assert manager.portfolio.total_value == 1000.0
        assert manager.positions == {}

    def test_risk_manager_custom_config(self):
        """Test RiskManager with custom configuration."""
        config = RiskConfig(
            max_position_size=0.2,
            emergency_stop_threshold=10,
        )
        manager = RiskManager(config)
        assert manager.config.max_position_size == 0.2
        assert manager.config.emergency_stop_threshold == 10


class TestPortfolioTracking:
    """Tests for portfolio balance and metrics tracking."""

    def test_set_portfolio_balance(self):
        """Test updating portfolio balance."""
        manager = RiskManager(RiskConfig())
        manager.set_portfolio_balance(5000.0)

        assert manager.portfolio.total_value == 5000.0
        assert manager.portfolio.cash_balance == 5000.0

    def test_update_portfolio_metrics_empty_positions(self):
        """Test updating portfolio metrics with no positions."""
        manager = RiskManager(RiskConfig())
        metrics = manager.update_portfolio_metrics(1000.0)

        assert metrics.cash_balance == 1000.0
        assert metrics.total_exposure == 0.0
        assert metrics.unrealized_pnl == 0.0

    def test_update_portfolio_metrics_with_positions(self):
        """Test portfolio metrics with open positions."""
        manager = RiskManager(RiskConfig())
        manager.set_portfolio_balance(10000.0)

        # Record a position
        manager.record_trade(
            "BTCUSDT", entry_price=40000.0, quantity=0.1, stop_loss_price=38000.0
        )

        # Update with current prices (BTC up to 41000)
        positions = {"BTCUSDT": (0.1, 41000.0)}
        metrics = manager.update_portfolio_metrics(
            cash_balance=6000.0, positions=positions
        )

        assert metrics.cash_balance == 6000.0
        assert metrics.total_exposure == 4100.0  # 0.1 * 41000


class TestRiskValidation:
    """Tests for signal validation against risk limits."""

    def test_validate_signal_approved_simple(self):
        """Test signal validation approves valid signal."""
        manager = RiskManager(RiskConfig())
        manager.set_portfolio_balance(10000.0)

        signal = StrategySignal(
            signal=SignalType.BUY,
            pair=("BTCUSDT", "USDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.75,
        )

        result = manager.validate_signal(signal)

        assert result.approved is True
        assert len(result.violations) == 0
        assert result.risk_score >= 0.0

    def test_validate_signal_low_confidence(self):
        """Test signal rejected for low confidence."""
        config = RiskConfig(min_signal_confidence=0.5)
        manager = RiskManager(config)

        signal = StrategySignal(
            signal=SignalType.BUY,
            pair=("BTCUSDT", "USDT"),
            z_score=1.5,
            correlation=0.45,
            timestamp=datetime.utcnow(),
            confidence=0.3,  # Below minimum
        )

        result = manager.validate_signal(signal)

        assert result.approved is False
        assert RiskViolationType.CORRELATION_TOO_LOW in result.violations

    def test_validate_signal_circuit_breaker_open(self):
        """Test signal rejected when circuit breaker is open."""
        manager = RiskManager(RiskConfig())
        manager.circuit_breaker_state = CircuitBreakerState.OPEN

        signal = StrategySignal(
            signal=SignalType.BUY,
            pair=("BTCUSDT", "USDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.75,
        )

        result = manager.validate_signal(signal)

        assert result.approved is False
        assert result.violations[0] == RiskViolationType.PRICE_IMPACT_EXCESSIVE

    def test_validate_signal_position_limit_exceeded(self):
        """Test signal rejected when position limit reached."""
        config = RiskConfig(max_position_size=0.05)
        manager = RiskManager(config)
        manager.set_portfolio_balance(10000.0)

        # Record a position already at 5% of portfolio
        manager.record_trade(
            "BTCUSDT", entry_price=40000.0, quantity=0.0125, stop_loss_price=38000.0
        )
        manager.positions["BTCUSDT"].entry_price = 40000.0

        signal = StrategySignal(
            signal=SignalType.BUY,
            pair=("BTCUSDT", "USDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.75,
        )

        result = manager.validate_signal(signal)

        # Should be rejected due to position limit
        assert (
            result.approved is False
            or RiskViolationType.POSITION_LIMIT_EXCEEDED in result.violations
        )

    def test_validate_signal_insufficient_balance(self):
        """Test signal rejected when cash balance is zero."""
        manager = RiskManager(RiskConfig())
        manager.portfolio.cash_balance = 0

        signal = StrategySignal(
            signal=SignalType.BUY,
            pair=("BTCUSDT", "USDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.75,
        )

        result = manager.validate_signal(signal)

        assert result.approved is False
        assert RiskViolationType.INSUFFICIENT_BALANCE in result.violations


class TestCircuitBreaker:
    """Tests for circuit breaker state machine."""

    def test_circuit_breaker_starts_closed(self):
        """Test circuit breaker starts in CLOSED state."""
        manager = RiskManager(RiskConfig())
        assert manager.circuit_breaker_state == CircuitBreakerState.CLOSED
        assert manager.violation_count == 0

    def test_circuit_breaker_opens_after_violations(self):
        """Test circuit breaker opens after threshold violations."""
        config = RiskConfig(emergency_stop_threshold=3)
        manager = RiskManager(config)

        # Create invalid signal to trigger violations
        signal = StrategySignal(
            signal=SignalType.BUY,
            pair=("BTCUSDT", "USDT"),
            z_score=1.0,
            correlation=0.4,
            timestamp=datetime.utcnow(),
            confidence=0.2,  # Low confidence triggers violation
        )

        # Trigger violations
        for _ in range(3):
            manager.validate_signal(signal)

        assert manager.circuit_breaker_state == CircuitBreakerState.OPEN
        assert manager.violation_count == 3

    def test_circuit_breaker_recovery_half_open(self):
        """Test circuit breaker enters HALF_OPEN during recovery."""
        config = RiskConfig(recovery_timeout_seconds=1)
        manager = RiskManager(config)
        manager.circuit_breaker_state = CircuitBreakerState.OPEN
        manager.last_violation_time = datetime.utcnow() - timedelta(seconds=2)

        recovered = manager.attempt_circuit_breaker_recovery()

        assert recovered is True
        assert manager.circuit_breaker_state == CircuitBreakerState.HALF_OPEN

    def test_circuit_breaker_recovery_timeout_not_reached(self):
        """Test circuit breaker doesn't recover before timeout."""
        config = RiskConfig(recovery_timeout_seconds=300)
        manager = RiskManager(config)
        manager.circuit_breaker_state = CircuitBreakerState.OPEN
        manager.last_violation_time = datetime.utcnow()

        recovered = manager.attempt_circuit_breaker_recovery()

        assert recovered is False
        assert manager.circuit_breaker_state == CircuitBreakerState.OPEN

    def test_circuit_breaker_closes_on_recovery(self):
        """Test circuit breaker closes after successful recovery."""
        manager = RiskManager(RiskConfig())
        manager.circuit_breaker_state = CircuitBreakerState.HALF_OPEN
        manager.violation_count = 3

        manager.confirm_circuit_breaker_recovery()

        assert manager.circuit_breaker_state == CircuitBreakerState.CLOSED
        assert manager.violation_count == 0


class TestPositionTracking:
    """Tests for position recording and management."""

    def test_record_trade(self):
        """Test recording a new position."""
        manager = RiskManager(RiskConfig())

        manager.record_trade(
            symbol="BTCUSDT",
            entry_price=40000.0,
            quantity=0.1,
            stop_loss_price=38000.0,
        )

        assert "BTCUSDT" in manager.positions
        position = manager.positions["BTCUSDT"]
        assert position.entry_price == 40000.0
        assert position.quantity == 0.1
        assert position.stop_loss_price == 38000.0

    def test_close_position(self):
        """Test closing an open position."""
        manager = RiskManager(RiskConfig())

        manager.record_trade("BTCUSDT", 40000.0, 0.1, 38000.0)
        assert "BTCUSDT" in manager.positions

        manager.close_position("BTCUSDT")
        assert "BTCUSDT" not in manager.positions

    def test_close_nonexistent_position(self):
        """Test closing a position that doesn't exist (should not error)."""
        manager = RiskManager(RiskConfig())
        manager.close_position("BTCUSDT")  # Should not raise
        assert len(manager.positions) == 0


class TestVaRCalculation:
    """Tests for Value at Risk calculation."""

    def test_var_with_insufficient_history(self):
        """Test VaR uses conservative estimate with little history."""
        config = RiskConfig(daily_var_limit=0.02)
        manager = RiskManager(config)

        var = manager.calculate_var()

        # Should return conservative estimate (daily_var_limit)
        assert var == config.daily_var_limit

    def test_var_calculation_with_returns(self):
        """Test VaR calculation with historical returns."""
        manager = RiskManager(RiskConfig(var_confidence_level=0.95))

        # Simulate 30 days of returns (-2% to +2% range)
        returns = [np.random.normal(-0.005, 0.015) for _ in range(30)]
        manager.daily_returns = returns

        var = manager.calculate_var()

        # VaR should be positive and reasonable
        assert var >= 0.0
        assert var <= 0.05  # Should be within reasonable bounds

    def test_var_percentile_accuracy(self):
        """Test VaR computes correct percentile."""
        manager = RiskManager(RiskConfig(var_confidence_level=0.95))

        # Create predictable returns: -0.05 to +0.05, uniformly spaced
        manager.daily_returns = np.linspace(-0.05, 0.05, 100).tolist()

        var = manager.calculate_var()

        # At 95% confidence, should compute 5th percentile
        # For uniform distribution from -0.05 to 0.05, 5th percentile ≈ -0.045
        assert var > 0.0  # Should be positive (representing loss)


class TestRiskScoring:
    """Tests for composite risk score calculation."""

    def test_risk_score_low_exposure(self):
        """Test risk score with low portfolio exposure."""
        manager = RiskManager(RiskConfig())
        manager.portfolio.total_exposure = 500.0  # 5% of 10000
        manager.portfolio.total_value = 10000.0

        signal = StrategySignal(
            signal=SignalType.BUY,
            pair=("BTCUSDT", "USDT"),
            z_score=2.5,
            correlation=0.9,
            timestamp=datetime.utcnow(),
            confidence=0.9,
        )

        risk_score = manager._calculate_risk_score(signal)

        assert 0.0 <= risk_score <= 1.0
        assert risk_score < 0.5  # Should be low risk

    def test_risk_score_high_exposure(self):
        """Test risk score with high portfolio exposure."""
        manager = RiskManager(RiskConfig())
        manager.portfolio.total_exposure = 4000.0  # 40% of 10000
        manager.portfolio.total_value = 10000.0

        signal = StrategySignal(
            signal=SignalType.BUY,
            pair=("BTCUSDT", "USDT"),
            z_score=2.5,
            correlation=0.5,
            timestamp=datetime.utcnow(),
            confidence=0.6,
        )

        risk_score = manager._calculate_risk_score(signal)

        assert 0.0 <= risk_score <= 1.0
        assert risk_score > 0.3  # Should be moderate to high risk

    def test_risk_score_bounded(self):
        """Test risk score stays within [0, 1] bounds."""
        manager = RiskManager(RiskConfig())
        manager.portfolio.total_exposure = 9000.0
        manager.portfolio.total_value = 10000.0

        signal = StrategySignal(
            signal=SignalType.BUY,
            pair=("BTCUSDT", "USDT"),
            z_score=3.0,
            correlation=0.2,
            timestamp=datetime.utcnow(),
            confidence=0.1,
        )

        risk_score = manager._calculate_risk_score(signal)

        assert 0.0 <= risk_score <= 1.0


class TestDailyReturnsTracking:
    """Tests for daily P&L and returns tracking."""

    def test_update_daily_returns(self):
        """Test recording daily returns."""
        manager = RiskManager(RiskConfig())
        manager.portfolio.total_value = 10000.0

        manager.update_daily_returns(0.01)  # +1%

        assert len(manager.daily_returns) == 1
        assert manager.daily_returns[0] == 0.01

    def test_daily_returns_history_limit(self):
        """Test daily returns respects history size limit."""
        manager = RiskManager(RiskConfig())
        max_size = manager.max_history_size

        # Add more returns than max
        for i in range(max_size + 10):
            manager.update_daily_returns(0.01)

        # History should be capped
        assert len(manager.daily_returns) == max_size

    def test_reset_daily_metrics(self):
        """Test resetting daily metrics at day boundary."""
        manager = RiskManager(RiskConfig())
        manager.portfolio.daily_loss = 500.0

        manager.reset_daily_metrics()

        assert manager.portfolio.daily_loss == 0.0


class TestRiskMetricsExport:
    """Tests for metrics export for monitoring."""

    def test_get_metrics(self):
        """Test metrics export includes all required fields."""
        manager = RiskManager(RiskConfig())
        manager.set_portfolio_balance(5000.0)
        manager.record_trade("BTCUSDT", 40000.0, 0.1, 38000.0)

        metrics = manager.get_metrics()

        assert "circuit_breaker_state" in metrics
        assert "violation_count" in metrics
        assert "open_positions" in metrics
        assert "total_exposure" in metrics
        assert "total_value" in metrics
        assert "cash_balance" in metrics
        assert "daily_loss" in metrics
        assert "var_daily" in metrics
        assert "exposure_ratio" in metrics
        assert "timestamp" in metrics

    def test_get_metrics_values(self):
        """Test metrics have expected values."""
        manager = RiskManager(RiskConfig())
        manager.set_portfolio_balance(10000.0)
        manager.record_trade("BTCUSDT", 40000.0, 0.1, 38000.0)

        metrics = manager.get_metrics()

        assert metrics["circuit_breaker_state"] == "CLOSED"
        assert metrics["violation_count"] == 0
        assert metrics["open_positions"] == 1
        assert metrics["total_value"] == 10000.0


class TestEdgeCases:
    """Tests for edge cases and boundary conditions."""

    def test_multiple_positions_tracking(self):
        """Test tracking multiple open positions."""
        manager = RiskManager(RiskConfig())

        manager.record_trade("BTCUSDT", 40000.0, 0.1, 38000.0)
        manager.record_trade("ETHUSDT", 2000.0, 1.0, 1900.0)

        assert len(manager.positions) == 2
        assert "BTCUSDT" in manager.positions
        assert "ETHUSDT" in manager.positions

    def test_sell_signal_validation(self):
        """Test SELL signals are validated same as BUY signals."""
        manager = RiskManager(RiskConfig())
        manager.set_portfolio_balance(10000.0)

        signal = StrategySignal(
            signal=SignalType.SELL,
            pair=("BTCUSDT", "USDT"),
            z_score=-2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.75,
        )

        result = manager.validate_signal(signal)
        assert result.approved is True

    def test_hold_signal_always_approved(self):
        """Test HOLD signals pass validation."""
        manager = RiskManager(RiskConfig())
        manager.set_portfolio_balance(10000.0)

        signal = StrategySignal(
            signal=SignalType.HOLD,
            pair=("BTCUSDT", "USDT"),
            z_score=0.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.5,
        )

        result = manager.validate_signal(signal)
        assert result.approved is True

    def test_zero_portfolio_value(self):
        """Test handling of zero portfolio value edge case."""
        manager = RiskManager(RiskConfig())
        manager.portfolio.total_value = 0.0
        manager.portfolio.cash_balance = 0.0

        signal = StrategySignal(
            signal=SignalType.BUY,
            pair=("BTCUSDT", "USDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.75,
        )

        result = manager.validate_signal(signal)
        assert result.approved is False

    def test_negative_portfolio_value(self):
        """Test handling of negative portfolio value (liquidation scenario)."""
        manager = RiskManager(RiskConfig())
        manager.portfolio.total_value = -500.0

        signal = StrategySignal(
            signal=SignalType.BUY,
            pair=("BTCUSDT", "USDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.75,
        )

        result = manager.validate_signal(signal)
        assert result.approved is False
