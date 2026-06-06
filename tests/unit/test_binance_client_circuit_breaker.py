"""Unit tests for BinanceClient circuit-breaker behaviour.

Covers the low-level ``_request`` retry logic and ensures that
client-side error codes (-4028, -4046, etc.) fail fast without
tripping the circuit breaker.
"""

import pytest
from unittest.mock import AsyncMock, patch

from src.infra.exchange.binance_client import (
    BinanceClient,
    BinanceClientError,
    BinanceRestClientConfig,
)
from src.infra.exchange.utils import CircuitBreakerConfig, RateLimitConfig, RetryConfig


@pytest.fixture
def client():
    config = BinanceRestClientConfig(
        testnet_api_key="k",
        testnet_api_secret="s",
        testnet=True,
        rate_limit_config=RateLimitConfig(limit_per_minute=1200),
        retry_config=RetryConfig(max_retries=3),
        circuit_breaker_config=CircuitBreakerConfig(failure_threshold=5),
    )
    return BinanceClient(config)


class TestNonRetryableCodesFailFast:
    """Client-side errors must not retry and must not trip the circuit breaker."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error_code,error_msg",
        [
            (
                -4028,
                "futures_change_leverage: APIError(code=-4028): No need to change leverage.",
            ),
            (
                -4046,
                "futures_change_margin_type: APIError(code=-4046): No need to change margin type.",
            ),
        ],
    )
    async def test_no_need_to_change_errors_fail_fast(
        self, client, error_code, error_msg
    ):
        """-4028 and -4046 are idempotent-state errors: retrying is pointless.

        Regression: these were missing from ``_NON_RETRYABLE_CLIENT_CODES``,
        so ``_request`` retried them 3× and recorded 3 circuit-breaker
        failures per call.  A two-leg pair trade therefore tripped the
        breaker after the first signal, blocking all subsequent orders.
        """
        from binance.exceptions import BinanceAPIException

        exc = BinanceAPIException(
            response=None,  # type: ignore[arg-type]
            status_code=400,
            text=error_msg,
        )
        # python-binance sets .code from the parsed JSON error
        exc.code = error_code

        with patch.object(client, "_get_client") as mock_get_client:
            mock_get_client.return_value.dummy = AsyncMock(side_effect=exc)

            with pytest.raises(BinanceClientError):
                await client._request(
                    "dummy_endpoint",
                    lambda: mock_get_client.return_value.dummy(),
                    weight=1,
                )

        assert client.circuit_breaker.state == "closed"
        assert client.circuit_breaker.failure_count == 0

    @pytest.mark.asyncio
    async def test_retryable_error_increments_failure_count(self, client):
        """A genuine retryable error (e.g. timeout) should record failures."""
        from binance.exceptions import BinanceAPIException

        exc = BinanceAPIException(
            response=None,  # type: ignore[arg-type]
            status_code=500,
            text="Internal server error",
        )
        exc.code = -1000

        with patch.object(client, "_get_client") as mock_get_client:
            mock_get_client.return_value.dummy = AsyncMock(side_effect=exc)

            with pytest.raises(BinanceClientError):
                await client._request(
                    "dummy_endpoint",
                    lambda: mock_get_client.return_value.dummy(),
                    weight=1,
                )

        # Should have recorded failures (one per retry attempt)
        assert client.circuit_breaker.failure_count > 0
