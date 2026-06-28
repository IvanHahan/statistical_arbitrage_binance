"""Integration tests for BinanceClient circuit-breaker behaviour.

The circuit-breaker logic touches the real ``BinanceClient`` retry
machinery (``_request`` + ``_get_client``). Even though each test
patches the network boundary, the test as a whole is integration-class
because:

- ``BinanceClient`` is constructed in testnet mode (the test runner
  is ``app-testnet`` per ADR-011). If any future change drops the
  patch on ``_get_client``, the test hits the real testnet, not
  localhost.
- The behaviour under test (retry policy, breaker state) is identical
  between mock-network and real-network — so categorising these as
  integration is the conservative choice that matches the project's
  convention for ``test_binance_client_errors.py`` (which exercises
  the same client against the real testnet).

Covers the low-level ``_request`` retry logic and ensures that
client-side error codes (-4028, -4046, etc.) fail fast without
tripping the circuit breaker.
"""

from unittest.mock import AsyncMock, patch

import pytest

from src.infra.exchange.binance_client import (
    BinanceClient,
    BinanceClientError,
    BinanceRestClientConfig,
)
from src.infra.exchange.utils import CircuitBreakerConfig, RateLimitConfig, RetryConfig
from tests.integration.conftest import TESTNET_API_KEY, TESTNET_API_SECRET

pytestmark = pytest.mark.integration


@pytest.fixture
def client():
    config = BinanceRestClientConfig(
        api_key=TESTNET_API_KEY or "k",
        api_secret=TESTNET_API_SECRET or "s",
        mode="testnet",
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
                -4021,
                "futures_order_book: APIError(code=-4021): "
                "1 is not valid depth limit.",
            ),
            (
                -4028,
                "futures_change_leverage: APIError(code=-4028): "
                "No need to change leverage.",
            ),
            (
                -4046,
                "futures_change_margin_type: APIError(code=-4046): "
                "No need to change margin type.",
            ),
        ],
    )
    async def test_no_need_to_change_errors_fail_fast(
        self, client, error_code, error_msg
    ):
        """-4021, -4028 and -4046 are client-side parameter errors: retrying pointless.

         Regression: -4028 and -4046 were missing from ``_NON_RETRYABLE_CLIENT_CODES``,
        so ``_request`` retried them 3× and recorded 3 circuit-breaker
        failures per call.  A two-leg pair trade therefore tripped the
        breaker after the first signal, blocking all subsequent orders.

        T-039g: -4021 (invalid depth limit) is the same class of error.
        It was hit on every dry-run fill because the engine called
        ``fetch_order_book(limit=1)`` against ``/fapi/v1/depth`` (valid
        limit set is ``{5, 10, 20, 50, 100, 500, 1000}``).  Three retries
        per leg × two legs per signal poisoned the circuit breaker in
        under a second; the next ``/stats`` click on Telegram then hit
        the open breaker and surfaced a raw exception to the operator.
        The dry-run path now uses ``fetch_book_ticker`` (no limit), and
        -4021 short-circuits here regardless of which path triggers it.
        """
        from unittest.mock import MagicMock

        from binance.exceptions import BinanceAPIException

        response = MagicMock()
        response.text = error_msg
        exc = BinanceAPIException(
            response=response,
            status_code=400,
            text=error_msg,
        )
        # python-binance sets .code from the parsed JSON error; our text is
        # not JSON so we patch it manually.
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
        from unittest.mock import MagicMock

        from binance.exceptions import BinanceAPIException

        response = MagicMock()
        response.text = "Internal server error"
        exc = BinanceAPIException(
            response=response,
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


class TestOrderNotFoundRetryBehaviour:
    """-2013 is now retryable to tolerate transient order-query delays."""

    @pytest.mark.asyncio
    async def test_2013_on_fetch_order_is_retried(self, client):
        """A transient -2013 on futures_get_order should retry and succeed."""
        from unittest.mock import MagicMock

        from binance.exceptions import BinanceAPIException

        response = MagicMock()
        response.text = "futures_get_order: APIError(code=-2013): Order does not exist."
        exc_2013 = BinanceAPIException(
            response=response,
            status_code=400,
            text="futures_get_order: APIError(code=-2013): Order does not exist.",
        )
        exc_2013.code = -2013

        success_response = {
            "orderId": 12345,
            "status": "FILLED",
            "executedQty": "1.0",
            "avgPrice": "50000.0",
            "side": "BUY",
            "type": "MARKET",
            "clientOrderId": "abc",
        }

        with patch.object(client, "_get_client") as mock_get_client:
            mock_get_client.return_value.dummy = AsyncMock(
                side_effect=[exc_2013, success_response]
            )

            result = await client._request(
                "futures_get_order",
                lambda: mock_get_client.return_value.dummy(),
                weight=1,
            )

        assert result["order_id"] == 12345
        assert mock_get_client.return_value.dummy.call_count == 2
        # Circuit breaker should not be open; the transient error is recoverable
        assert client.circuit_breaker.state == "closed"
