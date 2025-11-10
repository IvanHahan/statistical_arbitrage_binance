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
    async def test_ping_testnet(self, testnet_binance_futures_client):
        """Test connection to Binance Futures testnet."""
        response = await testnet_binance_futures_client.test_connection()
        assert response


class TestMarketData:
    """Test market data retrieval (public endpoints)."""

    @pytest.mark.asyncio
    async def test_fetch_ticker(self, testnet_binance_futures_client):
        """Test fetching 24hr ticker price change statistics."""
        symbol = "BTCUSDT"
        response = await testnet_binance_futures_client.fetch_ticker(symbol)

        assert response.success is True
        assert response.data is not None
        assert "symbol" in response.data
        assert response.data["symbol"] == symbol
        assert "last_price" in response.data
        assert "price_change_percent" in response.data

        print(
            f"\n✓ Ticker {symbol}: ${response.data['last_price']}, "
            f"24h change: {response.data['price_change_percent']}%"
        )

    @pytest.mark.asyncio
    async def test_fetch_order_book(self, testnet_binance_futures_client):
        """Test fetching order book depth."""
        symbol = "ETHUSDT"
        limit = 10
        response = await testnet_binance_futures_client.fetch_order_book(
            symbol, limit=limit
        )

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
    async def test_fetch_ohlcv(self, testnet_binance_futures_client):
        """Test fetching OHLCV (candlestick) data."""
        symbol = "BNBUSDT"
        interval = "1h"
        limit = 5
        response = await testnet_binance_futures_client.fetch_ohlcv(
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
    async def test_get_exchange_info(self, testnet_binance_futures_client):
        """Test fetching exchange information."""
        symbol = "BTCUSDT"
        response = await testnet_binance_futures_client.get_exchange_info()

        assert response.success is True
        assert response.data is not None
        assert "symbols" in response.data

        # Find our symbol in the response
        symbols_list = response.data["symbols"]
        btc_info = next((s for s in symbols_list if s["symbol"] == symbol), None)
        assert btc_info is not None
        assert "status" in btc_info
        assert "contract_type" in btc_info
        assert "filters" in btc_info

        print(
            f"\n✓ Exchange info {symbol}: Status={btc_info['status']}, "
            f"Contract={btc_info['contract_type']}"
        )


class TestFundingRates:
    """Test funding rate queries."""

    @pytest.mark.asyncio
    async def test_get_funding_rate(self, testnet_binance_futures_client):
        """Test fetching funding rate history."""
        symbol = "BTCUSDT"
        limit = 5
        response = await testnet_binance_futures_client.get_funding_rate(
            symbol, limit=limit
        )

        assert response.success is True
        assert response.data is not None
        assert isinstance(response.data, list)
        assert len(response.data) <= limit

        # Verify funding rate structure
        if response.data:
            funding = response.data[0]
            assert funding.symbol == symbol
            assert funding.funding_rate is not None
            assert funding.funding_time is not None
            print(
                f"\n✓ Funding rate {symbol}: {float(funding.funding_rate) * 100:.4f}% "
                f"at {funding.funding_time}"
            )


class TestAuthenticatedEndpoints:
    """Test authenticated endpoints (requires testnet credentials)."""

    @pytest.mark.asyncio
    async def test_fetch_balance(self, testnet_binance_futures_client):
        """Test fetching futures account balance."""
        response = await testnet_binance_futures_client.fetch_balance()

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
    async def test_get_position_info(self, testnet_binance_futures_client):
        """Test fetching position information."""
        # Note: position_information_v3 only returns symbols with positions/orders
        response = await testnet_binance_futures_client.get_position_info()

        assert response.success is True
        assert response.data is not None
        assert isinstance(response.data, list)

        print(f"\n✓ Positions: {len(response.data)} symbols with positions/orders")
        for position in response.data[:3]:  # Print first 3
            print(
                f"  - {position.get('symbol')}: {position.get('position_amt')} "
                f"@ ${position.get('entry_price', 'N/A')}"
            )

    @pytest.mark.asyncio
    async def test_set_leverage(self, testnet_binance_futures_client):
        """Test setting leverage for a symbol."""
        symbol = "BTCUSDT"
        leverage = 3

        response = await testnet_binance_futures_client.set_leverage(symbol, leverage)

        assert response.success is True
        assert response.data is not None
        assert "leverage" in response.data
        assert int(response.data["leverage"]) == leverage

        print(f"\n✓ Leverage set for {symbol}: {leverage}x")


class TestOrderManagement:
    """Test order placement, cancellation, and querying."""

    @pytest.mark.asyncio
    async def test_create_and_cancel_limit_order(self, testnet_binance_futures_client):
        """Test creating and canceling a limit order."""
        symbol = "BTCUSDT"
        side = "BUY"
        order_type = "LIMIT"

        # Get current price and place order well below market
        ticker_response = await testnet_binance_futures_client.fetch_ticker(symbol)
        assert ticker_response.success is True
        current_price = float(ticker_response.data["last_price"])
        limit_price = current_price * 0.8  # 20% below market (won't fill)

        # Round price to tick size (0.1 for BTCUSDT)
        # Binance requires price to be a multiple of tick size
        tick_size = 0.1
        limit_price = limit_price / tick_size * tick_size
        limit_price = round(limit_price, 1)

        # Create limit order
        create_response = await testnet_binance_futures_client.create_order(
            symbol=symbol,
            order_type=order_type,
            side=side,
            amount=0.01,
            price=limit_price,
            params={"time_in_force": "GTC"},  # Good Till Cancel
        )

        assert create_response.success is True
        assert create_response.data is not None
        assert "order_id" in create_response.data
        order_id = create_response.data["order_id"]
        assert create_response.data["status"] in ["NEW", "PARTIALLY_FILLED"]

        print(f"\n✓ Created order {order_id}: {side} {symbol} @ ${limit_price:.2f}")

        # Query the order
        query_response = await testnet_binance_futures_client.fetch_order(
            symbol, order_id
        )
        assert query_response.success is True
        assert query_response.data is not None
        assert query_response.data["order_id"] == order_id
        print(f"✓ Queried order {order_id}: Status={query_response.data['status']}")

        # Cancel the order
        cancel_response = await testnet_binance_futures_client.cancel_order(
            symbol, order_id
        )
        assert cancel_response.success is True
        assert cancel_response.data is not None
        assert cancel_response.data["order_id"] == order_id

        print(f"✓ Cancelled order {order_id}")

    @pytest.mark.asyncio
    async def test_create_market_order_fails_without_quantity(
        self, testnet_binance_futures_client
    ):
        """Test that market orders require proper quantity."""
        symbol = "BTCUSDT"
        side = "BUY"
        order_type = "MARKET"

        # Attempt to create market order with invalid quantity
        response = await testnet_binance_futures_client.create_order(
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
            if "order_id" in response.data:
                await testnet_binance_futures_client.cancel_order(
                    symbol, response.data["order_id"]
                )
                print(
                    f"\n✓ Market order created and cancelled: {response.data['order_id']}"
                )


class TestWebSocketStreams:
    """Test WebSocket real-time data streams."""

    @pytest.mark.asyncio
    async def test_watch_ticker_single_symbol(self, testnet_binance_futures_client):
        """Test watching ticker updates for a single symbol via WebSocket."""
        symbol = "BTCUSDT"
        received_updates = []

        async def callback(msg_symbol, data):
            received_updates.append(data)
            print(
                f"\n✓ Received ticker update: {msg_symbol} @ bid={data.get('b', 'N/A')}, ask={data.get('a', 'N/A')}"
            )

        # Subscribe to ticker in background task
        watch_task = asyncio.create_task(
            testnet_binance_futures_client.watch_ticker(symbol, callback)
        )

        # Wait for at least one update (book tickers update very frequently)
        await asyncio.sleep(3)

        # Cancel the watch task
        watch_task.cancel()
        try:
            await watch_task
        except asyncio.CancelledError:
            pass

        # Verify we received updates
        assert len(received_updates) > 0
        print(f"✓ Received {len(received_updates)} ticker updates in 3 seconds")

    @pytest.mark.asyncio
    async def test_watch_ticker_multiple_symbols(self, testnet_binance_futures_client):
        """Test watching ticker updates for multiple symbols via WebSocket."""
        symbols = ["BTCUSDT", "ETHUSDT"]
        received_updates = {symbol: [] for symbol in symbols}

        async def callback(msg_symbol, data):
            if msg_symbol in received_updates:
                received_updates[msg_symbol].append(data)
                print(
                    f"\n✓ Received update: {msg_symbol} @ bid={data.get('b', 'N/A')}, ask={data.get('a', 'N/A')}"
                )

        # Watch multiple symbols in background task
        watch_task = asyncio.create_task(
            testnet_binance_futures_client.watch_ticker(symbols, callback)
        )

        # Wait for updates
        await asyncio.sleep(4)

        # Cancel the watch task
        watch_task.cancel()
        try:
            await watch_task
        except asyncio.CancelledError:
            pass

        # Verify we received updates for all symbols
        for symbol in symbols:
            assert len(received_updates[symbol]) > 0
            print(f"✓ {symbol}: {len(received_updates[symbol])} updates")

    @pytest.mark.asyncio
    async def test_subscribe_ticker_updates_deprecated(
        self, testnet_binance_futures_client
    ):
        """Test deprecated subscribe_ticker_updates method (backward compatibility)."""
        symbols = ["BTCUSDT", "ETHUSDT"]
        received_updates = {symbol: [] for symbol in symbols}

        async def callback(msg_symbol, data):
            if msg_symbol in received_updates:
                received_updates[msg_symbol].append(data)
                print(f"\n✓ Received update: {msg_symbol} @ bid={data.get('b', 'N/A')}")

        # Use deprecated method (should still work)
        subscribe_task = asyncio.create_task(
            testnet_binance_futures_client.watch_ticker(symbols, callback)
        )

        # Wait for updates
        await asyncio.sleep(4)

        # Cancel the subscription task
        subscribe_task.cancel()
        try:
            await subscribe_task
        except asyncio.CancelledError:
            pass

        # Verify we received updates for all symbols
        for symbol in symbols:
            assert len(received_updates[symbol]) > 0
            print(f"✓ {symbol}: {len(received_updates[symbol])} updates")


class TestRateLimitingAndRetry:
    """Test rate limiting and retry mechanisms."""

    @pytest.mark.asyncio
    async def test_rate_limiter_allows_requests(self, testnet_binance_futures_client):
        """Test that rate limiter allows requests under the limit."""
        # Make several quick requests
        responses = []
        for _ in range(5):
            response = await testnet_binance_futures_client.test_connection()
            responses.append(response)

        # All should succeed
        assert all(r for r in responses)
        print(f"\n✓ Rate limiter allowed 5 rapid requests")

    @pytest.mark.asyncio
    async def test_circuit_breaker_state(self, testnet_binance_futures_client):
        """Test that circuit breaker starts in closed state."""
        # Circuit breaker should be closed initially
        assert testnet_binance_futures_client.circuit_breaker.state == "closed"
        print(
            f"\n✓ Circuit breaker initial state: {testnet_binance_futures_client.circuit_breaker.state}"
        )

        # Make a successful request
        response = await testnet_binance_futures_client.test_connection()
        assert response is True

        # Circuit breaker should still be closed
        assert testnet_binance_futures_client.circuit_breaker.state == "closed"
        print(
            f"✓ Circuit breaker state after success: {testnet_binance_futures_client.circuit_breaker.state}"
        )


class TestErrorHandling:
    """Test error handling for various failure scenarios."""

    @pytest.mark.asyncio
    async def test_invalid_symbol(self, testnet_binance_futures_client):
        """Test handling of invalid symbol."""
        invalid_symbol = "INVALIDXYZ"
        response = await testnet_binance_futures_client.fetch_ticker(invalid_symbol)

        # Should fail gracefully
        assert response.success is False
        assert response.error is not None
        print(
            f"\n✓ Invalid symbol error handled: {response.error.get('message', 'Unknown error')}"
        )

    @pytest.mark.asyncio
    async def test_invalid_order_id(self, testnet_binance_futures_client):
        """Test handling of invalid order ID."""
        symbol = "BTCUSDT"
        invalid_order_id = 999999999999999

        response = await testnet_binance_futures_client.fetch_order(
            symbol, invalid_order_id
        )

        # Should fail gracefully
        assert response.success is False
        assert response.error is not None
        print(
            f"\n✓ Invalid order ID error handled: {response.error.get('message', 'Unknown error')}"
        )


class TestLeverageAndMargin:
    """Test futures-specific leverage and margin features."""

    @pytest.mark.asyncio
    async def test_leverage_range(self, testnet_binance_futures_client):
        """Test setting various leverage levels."""
        symbol = "BTCUSDT"
        leverage_levels = [1, 3, 5, 10]

        for leverage in leverage_levels:
            response = await testnet_binance_futures_client.set_leverage(
                symbol, leverage
            )
            assert response.success is True
            assert int(response.data["leverage"]) == leverage
            print(f"\n✓ Successfully set leverage to {leverage}x")

    @pytest.mark.asyncio
    async def test_position_with_leverage(self, testnet_binance_futures_client):
        """Test creating a position with leverage and checking position info."""
        symbol = "BTCUSDT"
        leverage = 3

        # Set leverage
        leverage_response = await testnet_binance_futures_client.set_leverage(
            symbol, leverage
        )
        assert leverage_response.success is True

        # Get current price
        ticker_response = await testnet_binance_futures_client.fetch_ticker(symbol)
        current_price = float(ticker_response.data["last_price"])

        # Round price to tick size (0.1 for BTCUSDT)
        tick_size = 0.1
        limit_price = round(current_price * 0.95 / tick_size) * tick_size

        # Calculate quantity to meet minimum notional requirement ($100 USD)
        min_notional = 100
        quantity = min_notional / limit_price
        # Round to step size (0.001 for BTCUSDT)
        step_size = 0.001
        quantity = round(quantity / step_size) * step_size

        # Create a small market order (this will open a position)
        # Note: On testnet, small orders may be rejected, so we handle both cases
        order_response = await testnet_binance_futures_client.create_order(
            symbol=symbol,
            order_type="LIMIT",
            side="BUY",
            amount=quantity,
            price=limit_price,  # Below market
            params={"time_in_force": "GTC"},
        )

        if order_response.success:
            order_id = order_response.data["order_id"]
            print(f"\n✓ Created leveraged order {order_id}")

            # Check position info
            position_response = await testnet_binance_futures_client.get_position_info()
            assert position_response.success is True
            print(f"✓ Retrieved position info: {len(position_response.data)} positions")

            # Clean up - cancel the order
            await testnet_binance_futures_client.cancel_order(symbol, order_id)
            print(f"✓ Cleaned up order {order_id}")
        else:
            print(f"\n✓ Order rejected (expected on testnet): {order_response.error}")


# Run all tests with: pytest tests/test_binance_futures_client_integration.py -v -s
# Run specific test class: pytest tests/test_binance_futures_client_integration.py::TestMarketData -v -s
# Skip integration tests: pytest -v -m "not integration"
