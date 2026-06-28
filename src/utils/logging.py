"""Logging configuration for AI Screen Naming system.

Provides centralized control over log levels, formats, and output destinations
using loguru for flexible, structured logging.
"""

import sys
from datetime import datetime
from enum import IntEnum
from pathlib import Path
from typing import Any, Optional, cast

from loguru import logger


class LogLevel(IntEnum):
    """Log level enumeration mapping to loguru levels."""

    CRITICAL = 50
    ERROR = 40
    WARNING = 30
    INFO = 20
    DEBUG = 10
    TRACE = 5


def configure_logging(
    verbosity: str = "INFO",
    debug: bool = False,
    log_dir: str | None = None,
    format_string: Optional[str] = None,
) -> None:
    """Configure loguru logging with flexible verbosity and output options.

    Args:
        verbosity: Log level as string. Valid values:
            "TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL".
            Defaults to "INFO".
        debug: Enable debug mode (adds extra context, longer format).
        log_dir: Optional directory path to write logs to file. If
            provided, logs are written to
            'app_{YYYY-MM-DD_HH-MM-SS}.log' in this directory.
        format_string: Custom format string. If None, uses sensible default.

    Raises:
        ValueError: If verbosity is not a valid log level or log_dir is invalid.

    Example:
        >>> configure_logging(verbosity="DEBUG", debug=True, log_dir="/var/logs")
        # Sets DEBUG level with extra context and file output to /var/logs/app.log
    """
    # Validate verbosity
    valid_levels = {"TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
    if verbosity.upper() not in valid_levels:
        raise ValueError(
            f"Invalid verbosity level: {verbosity}. Must be one of {valid_levels}"
        )

    # Remove default handler
    logger.remove()

    # Determine log level
    log_level = verbosity.upper()

    # Configure console output
    logger.add(
        sys.stderr,
        level=log_level,
        colorize=True,
        backtrace=debug,
        diagnose=debug,
    )

    # Configure file output if specified
    if log_dir:
        log_dir_path = Path(log_dir)
        log_dir_path.mkdir(parents=True, exist_ok=True)

        # Generate timestamped log filename (e.g., app_2025-11-04_14-30-45.log)
        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        log_file = log_dir_path / f"app_{timestamp}.log"

        logger.add(
            log_file,
            level="TRACE",  # File always captures all levels
            colorize=False,
            backtrace=debug,
            diagnose=debug,
            rotation="500 MB",  # Rotate files at 500MB
            retention="7 days",  # Keep logs for 7 days
        )
        logger.debug(f"File logging enabled: {log_file}")

    # Log startup info
    logger.debug(
        f"Logging configured: level={log_level}, debug={debug}, " f"log_dir={log_dir}"
    )


def get_log_level() -> str:
    """Get the current log level name.

    Returns:
        Current log level as a string (e.g., 'INFO', 'DEBUG').
    """
    # Try to get the level from the current handler
    # loguru stores handlers as a dict-like structure
    try:
        core = cast(Any, logger)._core
        handlers = core.handlers
        if handlers:
            # Get first handler's record (handlers is dict-like with handler_id as key)
            for handler_id, handler_record in handlers.items():
                if handler_record:
                    return str(handler_record.levelname)
    except (AttributeError, KeyError, StopIteration):
        pass
    return "UNKNOWN"


configure_logging()
