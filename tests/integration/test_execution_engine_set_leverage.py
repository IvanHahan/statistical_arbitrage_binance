"""Integration tests for ExecutionEngine set_leverage idempotency (T-014).

T-014: ``set_leverage`` must swallow the Binance ``-4028`` "no need to
change leverage" error so re-applying the same leverage is a no-op.
Mirrors the existing swallow in ``set_margin_type``.

These tests instantiate a real ``BinanceClient`` with ``testnet=True``.
Even though each test patches ``_request`` to simulate the error, the
tests are integration-class: ``testnet=True`` is the runtime mode flag
for the real testnet endpoint, and any future change that drops the
patch will hit the live testnet. Categorising as integration matches
the project's convention for ``test_binance_client_errors.py`` and
``test_binance_client_circuit_breaker.py``.
"""

import pytest
from unittest.mock import AsyncMock

from src.infra.exchange.binance_client import (
    BinanceClient,
    BinanceClientError,
    BinanceRestClientConfig,
)


pytestmark = pytest.mark.integration


class TestSetLeverageIdempotency:
    """T-014: set_leverage must swallow the Binance -4028 "no need to
    change leverage" error so re-applying the same leverage is a no-op.
    Mirrors the existing swallow in set_margin_type.
    """

    @pytest.mark.asyncio
    async def test_set_leverage_swallows_4028_no_need_to_change(self):
        """A -4028 error is silently treated as success."""
        from tests.integration.conftest import (
            TESTNET_API_KEY,
            TESTNET_API_SECRET,
        )

        config = BinanceRestClientConfig(
            api_key=TESTNET_API_KEY or "k",
            api_secret=TESTNET_API_SECRET or "s",
            mode="testnet",
            testnet=True,
        )
        binance = BinanceClient(config)
        # Replace the underlying _request with one that raises -4028.
        binance._request = AsyncMock(
            side_effect=BinanceClientError("futures_change_leverage: -4028 ")
        )

        result = await binance.set_leverage("BTCUSDT", 3)

        assert result.leverage == 3
        assert result.symbol == "BTCUSDT"

    @pytest.mark.asyncio
    async def test_set_leverage_swallows_no_need_to_change_message(self):
        """A 'No need to change leverage' message is also treated as OK."""
        from tests.integration.conftest import (
            TESTNET_API_KEY,
            TESTNET_API_SECRET,
        )

        config = BinanceRestClientConfig(
            api_key=TESTNET_API_KEY or "k",
            api_secret=TESTNET_API_SECRET or "s",
            mode="testnet",
            testnet=True,
        )
        binance = BinanceClient(config)
        binance._request = AsyncMock(
            side_effect=BinanceClientError(
                "futures_change_leverage: No need to change leverage"
            )
        )

        result = await binance.set_leverage("BTCUSDT", 3)

        assert result.leverage == 3

    @pytest.mark.asyncio
    async def test_set_leverage_reraises_other_errors(self):
        """Other errors (e.g. -2019) must propagate to the caller."""
        from tests.integration.conftest import (
            TESTNET_API_KEY,
            TESTNET_API_SECRET,
        )

        config = BinanceRestClientConfig(
            api_key=TESTNET_API_KEY or "k",
            api_secret=TESTNET_API_SECRET or "s",
            mode="testnet",
            testnet=True,
        )
        binance = BinanceClient(config)
        binance._request = AsyncMock(
            side_effect=BinanceClientError(
                "futures_change_leverage: -2019 Margin is insufficient."
            )
        )

        with pytest.raises(BinanceClientError, match="-2019"):
            await binance.set_leverage("BTCUSDT", 3)
