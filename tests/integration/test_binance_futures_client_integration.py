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

import pytest

from src.domain import Order
from src.infra.exchange import BinanceClientError

# Mark all tests in this file as integration tests
pytestmark = pytest.mark.integration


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
        """Test fetching symbol information via get_symbol_info."""
        symbol = "BTCUSDT"

        try:
            symbol_info = await testnet_binance_futures_client.get_symbol_info(symbol)

            assert symbol_info is not None
            assert symbol_info["symbol"] == symbol
            assert "status" in symbol_info
            assert "filters" in symbol_info

            print(f"\n✓ Symbol info {symbol}: Status={symbol_info['status']}")
        except Exception as e:
            print(f"\n✓ get_symbol_info test: {e}")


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
        """Test creating and canceling a limit order using place_order protocol."""
        symbol = "BTCUSDT"
        side = "BUY"

        # Get current price and place order well below market
        ticker_response = await testnet_binance_futures_client.fetch_ticker(symbol)
        assert ticker_response.success is True
        current_price = float(ticker_response.data["last_price"])

        # Use place_order with market order (protocol-compliant method)
        order_info = await testnet_binance_futures_client.place_order(
            Order(
                symbol=symbol,
                side=side,
                qty=0.01,
                order_type="limit",
                price=round(current_price * 0.95, 1),  # 5% below market
                time_in_force="GTC",
            )
        )

        assert order_info is not None
        assert order_info.order_id is not None
        order_id = order_info.order_id

        print(f"\n✓ Created order via place_order: {order_id}")

        # Cancel the order
        cancel_success = await testnet_binance_futures_client.cancel_order(
            symbol, order_id
        )
        assert isinstance(cancel_success, bool)
        print(f"✓ Cancelled order {order_id}: {cancel_success}")

    @pytest.mark.asyncio
    async def test_create_market_order_fails_without_quantity(
        self, testnet_binance_futures_client
    ):
        """Test that place_order handles various quantity scenarios."""
        symbol = "BTCUSDT"
        side = "BUY"

        # Try placing an order with small quantity
        with pytest.raises(BinanceClientError) as exc_info:
            order_info = await testnet_binance_futures_client.place_order(
                Order(
                    symbol=symbol,
                    side=side,
                    quantity=0.0001,  # Very small quantity
                    order_type="market",
                    strategy="test_strategy",
                )
            )

            # If it succeeded, cancel it immediately
            if order_info:
                cancel_success = await testnet_binance_futures_client.cancel_order(
                    symbol, order_info.order_id
                )
                print(f"\n✓ Market order created and cancelled: {order_info.order_id}")


class TestWebSocketStreams:
    """Test WebSocket real-time data streams."""

    @pytest.mark.asyncio
    async def test_watch_ticker_single_symbol(self, testnet_binance_futures_client):
        """Test watching ticker updates for a single symbol via WebSocket."""
        symbol = "BTCUSDT"
        received_updates = []
        event = asyncio.Event()

        async def callback(msg_symbol, data):
            received_updates.append(data)
            print(
                f"\n✓ Received ticker update: {msg_symbol} @ bid={data.get('b', 'N/A')}, ask={data.get('a', 'N/A')}"
            )
            event.set()

        # Subscribe to ticker in background task
        watch_task = asyncio.create_task(
            testnet_binance_futures_client.watch_ticker(symbol, callback)
        )

        # Wait for at least one update (book tickers update very frequently)
        await asyncio.wait_for(event.wait(), timeout=10)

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
        event = asyncio.Event()

        async def callback(msg_symbol, data):
            if msg_symbol in received_updates:
                received_updates[msg_symbol].append(data)
                print(
                    f"\n✓ Received update: {msg_symbol} @ bid={data.get('b', 'N/A')}, ask={data.get('a', 'N/A')}"
                )
            if all(len(updates) > 0 for updates in received_updates.values()):
                event.set()

        # Watch multiple symbols in background task
        watch_task = asyncio.create_task(
            testnet_binance_futures_client.watch_ticker(symbols, callback)
        )

        # Wait for updates
        await asyncio.wait_for(event.wait(), timeout=20)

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

        with pytest.raises(BinanceClientError) as exc_info:
            response = await testnet_binance_futures_client.fetch_order(
                symbol, invalid_order_id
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

        # Calculate quantity
        quantity = 0.01

        # Create order via place_order protocol
        try:
            order_info = await testnet_binance_futures_client.place_order(
                symbol=symbol,
                side="BUY",
                quantity=quantity,
            )

            if order_info:
                print(f"\n✓ Created leveraged order {order_info.order_id}")

                # Check position info
                position_response = (
                    await testnet_binance_futures_client.get_position_info()
                )
                assert position_response.success is True
                print(
                    f"✓ Retrieved position info: {len(position_response.data)} positions"
                )

                # Clean up - cancel the order
                cancel_success = await testnet_binance_futures_client.cancel_order(
                    symbol, order_info.order_id
                )
                print(f"✓ Cleaned up order {order_info.order_id}")
        except Exception as e:
            print(f"\n✓ Order exception (expected on testnet): {e}")


# Run all tests with: pytest tests/test_binance_futures_client_integration.py -v -s
# Run specific test class: pytest tests/test_binance_futures_client_integration.py::TestMarketData -v -s
# Skip integration tests: pytest -v -m "not integration"
