"""Custom exceptions for the trading system.

Defines specific exception types for different error conditions
in the statistical arbitrage trading system.
"""

from typing import Optional


class TradingSystemException(Exception):
    """Base exception for all trading system errors."""

    pass


class ConfigurationError(TradingSystemException):
    """Raised when configuration is invalid or missing."""

    pass


class DataError(TradingSystemException):
    """Base exception for data-related errors."""

    pass


class MarketDataError(DataError):
    """Raised when market data is invalid, missing, or corrupted."""

    pass


class DatabaseError(DataError):
    """Raised when database operations fail."""

    pass


class APIError(TradingSystemException):
    """Base exception for external API errors."""

    pass


class BinanceAPIError(APIError):
    """Raised when Binance API calls fail."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        response: Optional[dict] = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.response = response


class RateLimitError(BinanceAPIError):
    """Raised when API rate limits are exceeded."""

    pass


class TradingError(TradingSystemException):
    """Base exception for trading operation errors."""

    pass


class OrderError(TradingError):
    """Raised when order operations fail."""

    def __init__(
        self,
        message: str,
        order_id: Optional[str] = None,
        symbol: Optional[str] = None,
    ):
        super().__init__(message)
        self.order_id = order_id
        self.symbol = symbol


class InsufficientBalanceError(OrderError):
    """Raised when account balance is insufficient for order."""

    pass


class RiskManagementError(TradingError):
    """Raised when risk management rules are violated."""

    def __init__(
        self,
        message: str,
        risk_type: Optional[str] = None,
        current_value: Optional[float] = None,
        limit: Optional[float] = None,
    ):
        super().__init__(message)
        self.risk_type = risk_type
        self.current_value = current_value
        self.limit = limit


class StrategyError(TradingSystemException):
    """Base exception for strategy-related errors."""

    pass


class StrategyCalculationError(StrategyError):
    """Raised when strategy calculations fail."""

    pass


class StrategyConfigurationError(StrategyError):
    """Raised when strategy configuration is invalid."""

    pass


class MonitoringError(TradingSystemException):
    """Raised when monitoring or alerting systems fail."""

    pass


class BacktestError(TradingSystemException):
    """Raised when backtesting operations fail."""

    pass
