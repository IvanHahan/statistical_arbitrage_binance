"""Tests for logging configuration."""

from src.utils.logging import StructuredLogger, get_logger, log_info


class TestStructuredLogger:
    """Test structured logging functionality."""

    def test_logger_initialization(self):
        """Test logger initializes with session ID."""
        logger = StructuredLogger("test-session")
        assert logger.session_id == "test-session"

    def test_logger_auto_session_id(self):
        """Test logger generates session ID automatically."""
        logger = StructuredLogger()
        assert logger.session_id is not None
        assert len(logger.session_id) > 0

    def test_trading_decision_log(self):
        """Test trading decision logging - verify it doesn't crash."""
        logger = StructuredLogger("test-session")

        # Verify the method executes without error
        logger.trading_decision(
            symbol="BTCUSDT",
            action="BUY",
            reason="Z-score threshold reached",
            quantity=0.1,
            price=50000.0,
        )
        # If we get here without exception, the test passes

    def test_risk_action_log(self):
        """Test risk management logging - verify it doesn't crash."""
        logger = StructuredLogger("test-session")

        logger.risk_action(
            action="STOP_LOSS_TRIGGERED",
            details={"symbol": "ETHUSDT", "loss_amount": -500.0, "threshold": -1000.0},
        )
        # If we get here without exception, the test passes

    def test_api_call_log(self):
        """Test API call logging - verify it doesn't crash."""
        logger = StructuredLogger("test-session")

        logger.api_call(
            endpoint="/api/v3/order",
            method="POST",
            request_id="req-123",
            status_code=200,
        )
        # If we get here without exception, the test passes


class TestGlobalLogger:
    """Test global logger functions."""

    def test_get_logger_singleton(self):
        """Test global logger returns same instance."""
        logger1 = get_logger()
        logger2 = get_logger()
        assert logger1 is logger2

    def test_get_logger_with_session_id(self):
        """Test global logger with new session ID."""
        logger1 = get_logger("session-1")
        logger2 = get_logger("session-2")
        assert logger1 is not logger2
        assert logger1.session_id == "session-1"
        assert logger2.session_id == "session-2"

    def test_convenience_functions(self):
        """Test convenience logging functions - verify they don't crash."""
        log_info("Test message", event_type="test", data=123)
        # If we get here without exception, the test passes
