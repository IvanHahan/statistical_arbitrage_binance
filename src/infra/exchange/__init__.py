from .binance_client import (
    BinanceClient,
    BinanceClientConfig,
    BinanceClientError,
    BinanceRestClientConfig,
)
from .binance_ws_client_off import BinanceWebSocketClient as BinanceWebSocketClientOff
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
    "BinanceClientConfig",
    "BinanceRestClientConfig",
]


_binance_rest_client: BinanceClient = None


def get_binance_rest_client() -> BinanceClient:
    """Get the global Binance REST client instance."""
    return _binance_rest_client


def init_binance_rest_client(
    config: BinanceClientConfig = BinanceClientConfig(),
) -> None:
    """Initialize the global Binance REST client instance."""
    global _binance_rest_client
    _binance_rest_client = BinanceClient(config=config)


_binance_ws_client: BinanceWebSocketClientOff = None


def get_binance_ws_client() -> BinanceWebSocketClientOff:
    """Get the global Binance WebSocket client instance."""
    return _binance_ws_client


def init_binance_ws_client(
    config: BinanceClientConfig = BinanceClientConfig(),
) -> None:
    """Initialize the global Binance WebSocket client instance."""
    global _binance_ws_client
    _binance_ws_client = BinanceWebSocketClientOff(config=config)
