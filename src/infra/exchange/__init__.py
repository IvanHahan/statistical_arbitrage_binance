from .binance_client import BinanceClient, BinanceClientConfig, BinanceClientError
from .binance_ws_client_off import BinanceWebSocketClient as BinanceWebSocketClientOff
from .binance_ws_client_unoff import (
    BinanceWebSocketClient as BinanceWebSocketClientUnoff,
)
from .utils import (
    APIResponse,
    CircuitBreaker,
    CircuitBreakerConfig,
    RateLimitConfig,
    RateLimiter,
    RetryConfig,
)

__all__ = [
    "BinanceClient",
    "APIResponse",
    "CircuitBreaker",
    "CircuitBreakerConfig",
    "RateLimitConfig",
    "RateLimiter",
    "RetryConfig",
    "BinanceClientError",
    "BinanceWebSocketClientOff",
    "BinanceWebSocketClientUnoff",
    "BinanceClientConfig",
]


_binance_rest_client: BinanceClient = None


def get_binance_rest_client() -> BinanceClient:
    """Get the global Binance REST client instance.

    Returns:
        BinanceClient: The initialized Binance REST client
    """
    return _binance_rest_client


def init_binance_rest_client(
    config: BinanceClientConfig = BinanceClientConfig(),
) -> None:
    """Initialize the global Binance REST client instance.

    Args:
        config: BinanceClientConfig with API credentials and settings
    """
    global _binance_rest_client
    _binance_rest_client = BinanceClient(config=config)


_binance_ws_client: BinanceWebSocketClientUnoff = None


def get_binance_ws_client() -> BinanceWebSocketClientUnoff:
    """Get the global Binance WebSocket client instance.

    Returns:
        BinanceWebSocketClientUnoff: The initialized Binance WebSocket client
    """
    return _binance_ws_client


def init_binance_ws_client(
    config: BinanceClientConfig = BinanceClientConfig(),
) -> None:
    """Initialize the global Binance WebSocket client instance.

    Args:
        config: BinanceClientConfig with API credentials and settings
    """
    global _binance_ws_client
    _binance_ws_client = BinanceWebSocketClientUnoff(config=config)
