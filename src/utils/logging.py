"""Logging configuration for the trading system.

Implements structured JSON logging per design.md §2.3 with correlation IDs
and proper log levels for trading activities.
"""

import json
import sys
import uuid
from typing import Any, Dict, Optional

from loguru import logger


class StructuredLogger:
    """Structured JSON logger with correlation ID support."""

    def __init__(self, session_id: Optional[str] = None):
        """Initialize logger with optional session ID for correlation."""
        self.session_id = session_id or str(uuid.uuid4())
        self._setup_logger()

    def _setup_logger(self) -> None:
        """Configure loguru with structured JSON format."""
        # Remove default logger
        logger.remove()

        # Add structured JSON logger using a sink function
        # This gives us full control over the output
        logger.add(
            self._log_sink,
            level="DEBUG",
            enqueue=True,
            backtrace=True,
            diagnose=True,
        )

    def _log_sink(self, message: str) -> None:
        """Sink function to write formatted log records to stdout."""
        # Extract the record from loguru's message
        # Loguru passes a Message object with the record attribute
        record = message.record
        formatted = self._json_formatter(record)
        sys.stdout.write(formatted + "\n")

    def _json_formatter(self, record: Dict[str, Any]) -> str:
        """Format log record as structured JSON."""
        log_entry = {
            "timestamp": record["time"].isoformat(),
            "level": record["level"].name,
            "message": record["message"],
            "session_id": self.session_id,
            "module": record["name"],
            "function": record["function"],
            "line": record["line"],
        }

        # Add extra fields if present
        if record.get("extra"):
            log_entry.update(record["extra"])

        # Add exception info if present
        if record.get("exception"):
            log_entry["exception"] = {
                "type": record["exception"].type.__name__,
                "value": str(record["exception"].value),
                "traceback": record["exception"].traceback,
            }

        return json.dumps(log_entry)

    def trading_decision(self, symbol: str, action: str, reason: str, **kwargs) -> None:
        """Log trading decisions with structured data."""
        logger.bind(
            event_type="trading_decision",
            symbol=symbol,
            action=action,
            reason=reason,
            **kwargs,
        ).info(f"Trading decision: {action} {symbol} - {reason}")

    def risk_action(self, action: str, details: Dict[str, Any]) -> None:
        """Log risk management actions."""
        logger.bind(event_type="risk_management", action=action, **details).warning(
            f"Risk management: {action}"
        )

    def api_call(self, endpoint: str, method: str, request_id: str, **kwargs) -> None:
        """Log API calls with request correlation."""
        logger.bind(
            event_type="api_call",
            endpoint=endpoint,
            method=method,
            request_id=request_id,
            **kwargs,
        ).debug(f"API call: {method} {endpoint}")

    def strategy_signal(
        self, strategy: str, symbol: str, signal: str, **kwargs
    ) -> None:
        """Log strategy signals and calculations."""
        logger.bind(
            event_type="strategy_signal",
            strategy=strategy,
            symbol=symbol,
            signal=signal,
            **kwargs,
        ).info(f"Strategy signal: {strategy} generated {signal} for {symbol}")


# Global logger instance
_logger_instance: Optional[StructuredLogger] = None


def get_logger(session_id: Optional[str] = None) -> StructuredLogger:
    """Get or create the global logger instance."""
    global _logger_instance

    if _logger_instance is None or session_id is not None:
        _logger_instance = StructuredLogger(session_id)

    return _logger_instance


def set_log_level(level: str) -> None:
    """Set the logging level (DEBUG, INFO, WARNING, ERROR)."""
    logger.remove()
    logger.add(sys.stdout, level=level.upper())


# Convenience functions for common logging patterns
def log_error(message: str, **kwargs) -> None:
    """Log error messages."""
    logger.bind(**kwargs).error(message)


def log_warning(message: str, **kwargs) -> None:
    """Log warning messages."""
    logger.bind(**kwargs).warning(message)


def log_info(message: str, **kwargs) -> None:
    """Log info messages."""
    logger.bind(**kwargs).info(message)


def log_debug(message: str, **kwargs) -> None:
    """Log debug messages."""
    logger.bind(**kwargs).debug(message)
