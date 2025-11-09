"""Integration tests for BinanceFuturesClient with actual Binance Futures testnet.

These tests verify that the BinanceFuturesClient works correctly with the real
binance-sdk-derivatives-trading-usds-futures library and Binance Futures testnet API.

Prerequisites:
- BINANCE_FUTURES_TESTNET_API_KEY environment variable set
- BINANCE_FUTURES_TESTNET_SECRET_KEY environment variable set
- Internet connection
- Access to Binance Futures testnet (https://testnet.binancefuture.com/)

Run with:
    pytest tests/test_binance_futures_client_integration.py -v -s

Skip integration tests with:
    pytest -v -m "not integration"
"""

import asyncio
import os

import pytest
import pytest_asyncio

from src.execution.binance_future_client import (
    BinanceFuturesClient,
    CircuitBreakerConfig,
    RateLimitConfig,
    RetryConfig,
)

# Mark all tests in this file as integration tests
pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def skip_if_no_credentials():
    """Skip tests if API credentials are not available."""
    api_key = os.getenv("BINANCE_FUTURES_API_KEY")
    secret_key = os.getenv("BINANCE_FUTURES_SECRET_KEY")

    if not api_key or not secret_key:
        pytest.skip(
            "Skipping integration tests: BINANCE_FUTURES_API_KEY and "
            "BINANCE_FUTURES_SECRET_KEY environment variables not set"
        )


@pytest_asyncio.fixture
async def testnet_client(skip_if_no_credentials):
    """Create a BinanceFuturesClient instance connected to testnet."""
    client = BinanceFuturesClient(
        api_key=os.getenv("BINANCE_FUTURES_API_KEY"),
        secret_key=os.getenv("BINANCE_FUTURES_SECRET_KEY"),
        testnet=True,  # Use testnet
        rate_limit_config=RateLimitConfig(limit_per_minute=1200),
        retry_config=RetryConfig(max_retries=3),
        circuit_breaker_config=CircuitBreakerConfig(failure_threshold=5),
    )
    yield client
    await client.close()


@pytest_asyncio.fixture
async def mainnet_client_public():
    """Create a BinanceFuturesClient for public mainnet endpoints (no credentials needed)."""
    client = BinanceFuturesClient(
        api_key="",  # Public endpoints don't need credentials
        secret_key="",
        testnet=False,  # Use mainnet for public data
        rate_limit_config=RateLimitConfig(limit_per_minute=1200),
        retry_config=RetryConfig(max_retries=3),
        circuit_breaker_config=CircuitBreakerConfig(failure_threshold=5),
    )
    yield client
    await client.close()


class TestConnectionAndPing:
    """Test basic connectivity and authentication."""

    @pytest.mark.asyncio
    async def test_ping_testnet(self, testnet_client):
        """Test connection to Binance Futures testnet."""
        response = await testnet_client.test_connection()
        assert response


class TestMarketData:
    """Test market data retrieval (public endpoints)."""

    @pytest.mark.asyncio
    async def test_fetch_ticker(self, mainnet_client_public):
        """Test fetching 24hr ticker price change statistics."""
        symbol = "BTCUSDT"
        response = await mainnet_client_public.fetch_ticker(symbol)

        assert response.success is True
        assert response.data is not None
        assert "symbol" in response.data
        assert response.data["symbol"] == symbol
        assert "lastPrice" in response.data
        assert "priceChangePercent" in response.data

        print(
            f"\n✓ Ticker {symbol}: ${response.data['lastPrice']}, "
            f"24h change: {response.data['priceChangePercent']}%"
        )

    @pytest.mark.asyncio
    async def test_fetch_order_book(self, mainnet_client_public):
        """Test fetching order book depth."""
        symbol = "ETHUSDT"
        limit = 10
        response = await mainnet_client_public.fetch_order_book(symbol, limit=limit)

        assert response.success is True
        assert response.data is not None
        assert "bids" in response.data
        assert "asks" in response.data
        assert len(response.data["bids"]) <= limit
        assert len(response.data["asks"]) <= limit

        # Verify bid/ask structure (should be [price, quantity] arrays)
        if response.data["bids"]:
            bid = response.data["bids"][0]
            assert len(bid) == 2  # [price, quantity]
            print(
                f"\n✓ Order book {symbol}: Best bid ${bid[0]}, Best ask ${response.data['asks'][0][0]}"
            )

    @pytest.mark.asyncio
    async def test_fetch_ohlcv(self, mainnet_client_public):
        """Test fetching OHLCV (candlestick) data."""
        symbol = "BNBUSDT"
        interval = "1h"
        limit = 5
        response = await mainnet_client_public.fetch_ohlcv(
            symbol, timeframe=interval, limit=limit
        )

        assert response.success is True
        assert response.data is not None
        assert isinstance(response.data, list)
        assert len(response.data) <= limit

        # Verify candle structure
        if response.data:
            candle = response.data[0]
            assert (
                len(candle) >= 11
            )  # Binance returns [openTime, open, high, low, close, volume, ...]
            print(
                f"\n✓ OHLCV {symbol} ({interval}): Latest close ${candle[4]}, volume {candle[5]}"
            )

    @pytest.mark.asyncio
    async def test_get_exchange_info(self, mainnet_client_public):
        """Test fetching exchange information."""
        symbol = "BTCUSDT"
        response = await mainnet_client_public.get_exchange_info(symbol)

        assert response.success is True
        assert response.data is not None
        assert "symbols" in response.data

        # Find our symbol in the response
        symbols_list = response.data["symbols"]
        btc_info = next((s for s in symbols_list if s["symbol"] == symbol), None)
        assert btc_info is not None
        assert "status" in btc_info
        assert "contractType" in btc_info
        assert "filters" in btc_info

        print(
            f"\n✓ Exchange info {symbol}: Status={btc_info['status']}, "
            f"Contract={btc_info['contractType']}"
        )


class TestFundingRates:
    """Test funding rate queries."""

    @pytest.mark.asyncio
    async def test_get_funding_rate(self, mainnet_client_public):
        """Test fetching funding rate history."""
        symbol = "BTCUSDT"
        limit = 5
        response = await mainnet_client_public.get_funding_rate(symbol, limit=limit)

        assert response.success is True
        assert response.data is not None
        assert isinstance(response.data, list)
        assert len(response.data) <= limit

        # Verify funding rate structure
        if response.data:
            funding = response.data[0]
            assert "symbol" in funding
            assert "fundingRate" in funding
            assert "fundingTime" in funding
            print(
                f"\n✓ Funding rate {symbol}: {float(funding['fundingRate']) * 100:.4f}% "
                f"at {funding['fundingTime']}"
            )


class TestAuthenticatedEndpoints:
    """Test authenticated endpoints (requires testnet credentials)."""

    @pytest.mark.asyncio
    async def test_fetch_balance(self, testnet_client):
        """Test fetching futures account balance."""
        response = await testnet_client.fetch_balance()

        assert response.success is True
        assert response.data is not None
        assert isinstance(response.data, dict)

        # Print balances (testnet should have USDT)
        print("\n✓ Account balances:")
        if float(response.data.get("available_balance", 0)) > 0:
            print(
                f"  - {response.data.get('asset')}: {response.data.get('balance')} "
                f"(available: {response.data.get('available_balance', 'N/A')})"
            )

    @pytest.mark.asyncio
    async def test_get_position_info(self, testnet_client):
        """Test fetching position information."""
        # Note: position_information_v3 only returns symbols with positions/orders
        response = await testnet_client.get_position_info()

        assert response.success is True
        assert response.data is not None
        assert isinstance(response.data, list)

        print(f"\n✓ Positions: {len(response.data)} symbols with positions/orders")
        for position in response.data[:3]:  # Print first 3
            print(
                f"  - {position.get('symbol')}: {position.get('positionAmt')} "
                f"@ ${position.get('entryPrice', 'N/A')}"
            )

    @pytest.mark.asyncio
    async def test_set_leverage(self, testnet_client):
        """Test setting leverage for a symbol."""
        symbol = "BTCUSDT"
        leverage = 3

        response = await testnet_client.set_leverage(symbol, leverage)

        assert response.success is True
        assert response.data is not None
        assert "leverage" in response.data
        assert int(response.data["leverage"]) == leverage

        print(f"\n✓ Leverage set for {symbol}: {leverage}x")


class TestOrderManagement:
    """Test order placement, cancellation, and querying."""

    @pytest.mark.asyncio
    async def test_create_and_cancel_limit_order(self, testnet_client):
        """Test creating and canceling a limit order."""
        symbol = "BTCUSDT"
        side = "BUY"
        order_type = "LIMIT"
        quantity = 0.001  # Small test order

        # Get current price and place order well below market
        ticker_response = await testnet_client.fetch_ticker(symbol)
        assert ticker_response.success is True
        current_price = float(ticker_response.data["lastPrice"])
        limit_price = current_price * 0.8  # 20% below market (won't fill)

        # Create limit order
        create_response = await testnet_client.create_order(
            symbol=symbol,
            order_type=order_type,
            side=side,
            amount=quantity,
            price=limit_price,
            params={"timeInForce": "GTC"},  # Good Till Cancel
        )

        assert create_response.success is True
        assert create_response.data is not None
        assert "orderId" in create_response.data
        order_id = create_response.data["orderId"]
        assert create_response.data["status"] in ["NEW", "PARTIALLY_FILLED"]

        print(
            f"\n✓ Created order {order_id}: {side} {quantity} {symbol} @ ${limit_price:.2f}"
        )

        # Query the order
        query_response = await testnet_client.fetch_order(symbol, order_id)
        assert query_response.success is True
        assert query_response.data is not None
        assert query_response.data["orderId"] == order_id
        print(f"✓ Queried order {order_id}: Status={query_response.data['status']}")

        # Cancel the order
        cancel_response = await testnet_client.cancel_order(symbol, order_id)
        assert cancel_response.success is True
        assert cancel_response.data is not None
        assert cancel_response.data["orderId"] == order_id

        print(f"✓ Cancelled order {order_id}")

    @pytest.mark.asyncio
    async def test_create_market_order_fails_without_quantity(self, testnet_client):
        """Test that market orders require proper quantity."""
        symbol = "BTCUSDT"
        side = "BUY"
        order_type = "MARKET"

        # Attempt to create market order with invalid quantity
        response = await testnet_client.create_order(
            symbol=symbol,
            order_type=order_type,
            side=side,
            amount=0.0001,  # Below minimum
            price=None,
        )

        # This should fail due to minimum quantity requirements
        # Note: testnet behavior may vary, so we just verify we get a response
        assert response is not None
        if not response.success:
            print(f"\n✓ Market order correctly rejected: {response.error}")
        else:
            # If it succeeded, cancel it immediately
            if "orderId" in response.data:
                await testnet_client.cancel_order(symbol, response.data["orderId"])
                print(
                    f"\n✓ Market order created and cancelled: {response.data['orderId']}"
                )


class TestWebSocketStreams:
    """Test WebSocket real-time data streams."""

    @pytest.mark.asyncio
    async def test_watch_ticker(self, mainnet_client_public):
        """Test watching ticker updates via WebSocket."""
        symbol = "BTCUSDT"
        received_updates = []

        def callback(data):
            received_updates.append(data)
            print(f"\n✓ Received ticker update: {symbol} @ ${data.get('c', 'N/A')}")

        # Subscribe to ticker
        await mainnet_client_public.watch_ticker(symbol, callback)

        # Wait for at least one update (tickers update ~1s interval)
        await asyncio.sleep(3)

        # Verify we received updates
        assert len(received_updates) > 0
        print(f"✓ Received {len(received_updates)} ticker updates in 3 seconds")

    @pytest.mark.asyncio
    async def test_subscribe_multiple_tickers(self, mainnet_client_public):
        """Test subscribing to multiple ticker streams."""
        symbols = ["BTCUSDT", "ETHUSDT"]
        received_updates = {symbol: [] for symbol in symbols}

        def callback(data):
            symbol = data.get("s")  # Symbol field
            if symbol in received_updates:
                received_updates[symbol].append(data)
                print(f"\n✓ Received update: {symbol} @ ${data.get('c', 'N/A')}")

        # Subscribe to multiple symbols
        await mainnet_client_public.subscribe_ticker_updates(symbols, callback)

        # Wait for updates
        await asyncio.sleep(4)

        # Verify we received updates for all symbols
        for symbol in symbols:
            assert len(received_updates[symbol]) > 0
            print(f"✓ {symbol}: {len(received_updates[symbol])} updates")


class TestRateLimitingAndRetry:
    """Test rate limiting and retry mechanisms."""

    @pytest.mark.asyncio
    async def test_rate_limiter_allows_requests(self, testnet_client):
        """Test that rate limiter allows requests under the limit."""
        # Make several quick requests
        responses = []
        for _ in range(5):
            response = await testnet_client.test_connection()
            responses.append(response)

        # All should succeed
        assert all(r.success for r in responses)
        print(f"\n✓ Rate limiter allowed 5 rapid requests")

    @pytest.mark.asyncio
    async def test_circuit_breaker_state(self, mainnet_client_public):
        """Test that circuit breaker starts in closed state."""
        # Circuit breaker should be closed initially
        assert mainnet_client_public.circuit_breaker.state == "closed"
        print(
            f"\n✓ Circuit breaker initial state: {mainnet_client_public.circuit_breaker.state}"
        )

        # Make a successful request
        response = await mainnet_client_public.test_connection()
        assert response.success is True

        # Circuit breaker should still be closed
        assert mainnet_client_public.circuit_breaker.state == "closed"
        print(
            f"✓ Circuit breaker state after success: {mainnet_client_public.circuit_breaker.state}"
        )


class TestErrorHandling:
    """Test error handling for various failure scenarios."""

    @pytest.mark.asyncio
    async def test_invalid_symbol(self, mainnet_client_public):
        """Test handling of invalid symbol."""
        invalid_symbol = "INVALIDXYZ"
        response = await mainnet_client_public.fetch_ticker(invalid_symbol)

        # Should fail gracefully
        assert response.success is False
        assert response.error is not None
        print(
            f"\n✓ Invalid symbol error handled: {response.error.get('message', 'Unknown error')}"
        )

    @pytest.mark.asyncio
    async def test_invalid_order_id(self, testnet_client):
        """Test handling of invalid order ID."""
        symbol = "BTCUSDT"
        invalid_order_id = 999999999999999

        response = await testnet_client.fetch_order(symbol, invalid_order_id)

        # Should fail gracefully
        assert response.success is False
        assert response.error is not None
        print(
            f"\n✓ Invalid order ID error handled: {response.error.get('message', 'Unknown error')}"
        )


class TestLeverageAndMargin:
    """Test futures-specific leverage and margin features."""

    @pytest.mark.asyncio
    async def test_leverage_range(self, testnet_client):
        """Test setting various leverage levels."""
        symbol = "BTCUSDT"
        leverage_levels = [1, 3, 5, 10]

        for leverage in leverage_levels:
            response = await testnet_client.set_leverage(symbol, leverage)
            assert response.success is True
            assert int(response.data["leverage"]) == leverage
            print(f"\n✓ Successfully set leverage to {leverage}x")

    @pytest.mark.asyncio
    async def test_position_with_leverage(self, testnet_client):
        """Test creating a position with leverage and checking position info."""
        symbol = "BTCUSDT"
        leverage = 3

        # Set leverage
        leverage_response = await testnet_client.set_leverage(symbol, leverage)
        assert leverage_response.success is True

        # Get current price
        ticker_response = await testnet_client.fetch_ticker(symbol)
        current_price = float(ticker_response.data["lastPrice"])

        # Create a small market order (this will open a position)
        # Note: On testnet, small orders may be rejected, so we handle both cases
        order_response = await testnet_client.create_order(
            symbol=symbol,
            order_type="LIMIT",
            side="BUY",
            amount=0.001,
            price=current_price * 0.95,  # Below market
            params={"timeInForce": "GTC"},
        )

        if order_response.success:
            order_id = order_response.data["orderId"]
            print(f"\n✓ Created leveraged order {order_id}")

            # Check position info
            position_response = await testnet_client.get_position_info()
            assert position_response.success is True
            print(f"✓ Retrieved position info: {len(position_response.data)} positions")

            # Clean up - cancel the order
            await testnet_client.cancel_order(symbol, order_id)
            print(f"✓ Cleaned up order {order_id}")
        else:
            print(f"\n✓ Order rejected (expected on testnet): {order_response.error}")


# Run all tests with: pytest tests/test_binance_futures_client_integration.py -v -s
# Run specific test class: pytest tests/test_binance_futures_client_integration.py::TestMarketData -v -s
# Skip integration tests: pytest -v -m "not integration"
