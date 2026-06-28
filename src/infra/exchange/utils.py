import asyncio
import time
from datetime import datetime
from typing import Any, Dict, Optional

from loguru import logger
from pydantic import BaseModel, Field

# Import metrics
from src.monitoring.metrics import binance_circuit_breaker_state


class RateLimitConfig(BaseModel):
    """Configuration for rate limiting."""

    limit_per_minute: int = Field(
        default=2400,
        description="API weight limit per minute (Binance Futures default)",
    )
    window_size_seconds: int = Field(
        default=60, description="Time window for rate limiting"
    )
    retry_after_ms: int = Field(
        default=100, description="Milliseconds to wait before retry when rate limited"
    )


class RetryConfig(BaseModel):
    """Configuration for retry logic."""

    max_retries: int = Field(default=3, description="Maximum number of retries")
    base_backoff_ms: int = Field(
        default=100, description="Base backoff in milliseconds for exponential backoff"
    )
    max_backoff_ms: int = Field(
        default=5000, description="Maximum backoff in milliseconds"
    )

    def get_backoff_ms(self, attempt: int) -> int:
        """Calculate backoff time for exponential backoff with jitter."""
        backoff = self.base_backoff_ms * (2**attempt)
        # Cap at max_backoff and add jitter (±10%)
        backoff = min(backoff, self.max_backoff_ms)
        import random

        jitter = backoff * random.uniform(-0.1, 0.1)
        return int(backoff + jitter)


class CircuitBreakerConfig(BaseModel):
    """Configuration for circuit breaker pattern."""

    failure_threshold: int = Field(
        default=5, description="Number of failures before circuit opens"
    )
    recovery_timeout_seconds: int = Field(
        default=60, description="Seconds before attempting to close circuit"
    )
    success_threshold: int = Field(
        default=3, description="Successes needed to close circuit after half-open"
    )


class APIRequest(BaseModel):
    """Metadata for an API request."""

    method: str
    params: Dict[str, Any]
    timestamp: datetime = Field(default_factory=datetime.utcnow)


class APIResponse(BaseModel):
    """Standardized API response format."""

    success: bool
    data: Optional[Any] = None  # Can be dict, list, or other types
    error: Optional[Dict[str, Any]] = None
    latency_ms: float
    timestamp: datetime = Field(default_factory=datetime.utcnow)


class RateLimiter:
    """Token bucket rate limiter with async support."""

    def __init__(self, config: RateLimitConfig):
        """Initialize rate limiter.

        Args:
            config: RateLimitConfig with rate limit settings
        """
        self.config = config
        self.tokens = float(config.limit_per_minute)
        self.max_tokens = float(config.limit_per_minute)
        self.last_refill = time.time()
        self._lock = asyncio.Lock()

    def _refill_tokens(self) -> None:
        """Refill tokens based on time passed (not async)."""
        now = time.time()
        time_passed = now - self.last_refill

        # Refill tokens based on time passed
        refill_rate = self.max_tokens / self.config.window_size_seconds
        tokens_to_add = time_passed * refill_rate
        self.tokens = min(self.max_tokens, self.tokens + tokens_to_add)
        self.last_refill = now

    def try_acquire(self, tokens: int = 1) -> bool:
        """Try to acquire tokens from the bucket (synchronous check).

        Args:
            tokens: Number of tokens to acquire (default 1)

        Returns:
            True if tokens acquired, False if rate limited
        """
        self._refill_tokens()

        if self.tokens >= tokens:
            self.tokens -= tokens
            return True
        return False

    async def acquire(self, tokens: int = 1) -> float:
        """Wait until tokens are available (async).

        Args:
            tokens: Number of tokens to acquire (default 1)

        Returns:
            Time waited in milliseconds
        """
        async with self._lock:
            start = time.time()
            while not self.try_acquire(tokens):
                wait_time = self.config.retry_after_ms / 1000.0
                await asyncio.sleep(wait_time)
            return (time.time() - start) * 1000

    def get_current_rate(self) -> float:
        """Get current rate percentage (0-100).

        Returns:
            Current token count as percentage of max
        """
        self._refill_tokens()
        return (self.tokens / self.max_tokens) * 100


class CircuitBreaker:
    """Circuit breaker for handling repeated failures."""

    def __init__(self, config: CircuitBreakerConfig):
        """Initialize circuit breaker.

        Args:
            config: CircuitBreakerConfig with circuit breaker settings
        """
        self.config = config
        self.failure_count = 0
        self.success_count = 0
        self.state = "closed"  # closed, open, half-open
        self.last_failure_time: Optional[float] = None

    def record_success(self) -> None:
        """Record a successful operation."""
        self.failure_count = 0

        if self.state == "half-open":
            self.success_count += 1
            if self.success_count >= self.config.success_threshold:
                self.state = "closed"
                logger.info("Circuit breaker closed after successful recovery")
                # Emit metric: 0 = CLOSED
                try:
                    binance_circuit_breaker_state.set(0)
                except Exception as e:
                    logger.warning(f"Failed to update circuit breaker metric: {e}")

    def record_failure(self) -> None:
        """Record a failed operation."""
        self.failure_count += 1
        self.last_failure_time = time.time()

        if self.failure_count >= self.config.failure_threshold:
            self.state = "open"
            logger.warning(
                f"Circuit breaker opened after {self.failure_count} failures"
            )
            # Emit metric: 1 = OPEN
            try:
                binance_circuit_breaker_state.set(1)
            except Exception as e:
                logger.warning(f"Failed to update circuit breaker metric: {e}")

    def allow_request(self) -> bool:
        """Check if request should be allowed.

        Returns:
            True if request allowed, False if circuit is open
        """
        if self.state == "closed":
            return True

        if self.state == "open":
            now = time.time()
            if (
                self.last_failure_time is not None
                and now - self.last_failure_time
                >= self.config.recovery_timeout_seconds
            ):
                self.state = "half-open"
                self.success_count = 0
                logger.info("Circuit breaker half-open, attempting recovery")
                # Emit metric: 2 = HALF_OPEN
                try:
                    binance_circuit_breaker_state.set(2)
                except Exception as e:
                    logger.warning(f"Failed to update circuit breaker metric: {e}")
                return True
            return False

        if self.state == "half-open":
            return True

        return False
