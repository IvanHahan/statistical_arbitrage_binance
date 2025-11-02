"""Tests for logging configuration."""

from unittest.mock import patch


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

    @patch("sys.stdout")
    def test_trading_decision_log(self, mock_stdout):
        """Test trading decision logging."""
        logger = StructuredLogger("test-session")

        logger.trading_decision(
            symbol="BTCUSDT",
            action="BUY",
            reason="Z-score threshold reached",
            quantity=0.1,
            price=50000.0,
        )

        # Verify log was written (mock_stdout.write would be called)
        assert mock_stdout.write.called

    @patch("sys.stdout")
    def test_risk_action_log(self, mock_stdout):
        """Test risk management logging."""
        logger = StructuredLogger("test-session")

        logger.risk_action(
            action="STOP_LOSS_TRIGGERED",
            details={"symbol": "ETHUSDT", "loss_amount": -500.0, "threshold": -1000.0},
        )

        assert mock_stdout.write.called

    @patch("sys.stdout")
    def test_api_call_log(self, mock_stdout):
        """Test API call logging."""
        logger = StructuredLogger("test-session")

        logger.api_call(
            endpoint="/api/v3/order",
            method="POST",
            request_id="req-123",
            status_code=200,
        )

        assert mock_stdout.write.called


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

    @patch("sys.stdout")
    def test_convenience_functions(self, mock_stdout):
        """Test convenience logging functions."""
        log_info("Test message", event_type="test", data=123)
        assert mock_stdout.write.called
