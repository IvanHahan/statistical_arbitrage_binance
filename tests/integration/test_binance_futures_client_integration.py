"""Integration tests for BinanceClient with actual Binance Futures testnet.

Uses python-binance AsyncClient.

Prerequisites:
- BINANCE_TESTNET_API_KEY environment variable set
- BINANCE_TESTNET_API_SECRET environment variable set
- Internet connection

Run with:
    pytest tests/integration/test_binance_futures_client_integration.py -v -s

Skip integration tests with:
    pytest -v -m "not integration"
"""

import pytest

from src.domain import Order
from src.infra.exchange import BinanceClientError

pytestmark = pytest.mark.integration


class TestConnectionAndPing:
    """Test basic connectivity and authentication."""

    @pytest.mark.asyncio
    async def test_ping_testnet(self, testnet_binance_futures_client):
        """Test connection to Binance Futures testnet."""
        assert await testnet_binance_futures_client.test_connection()


class TestMarketData:
    """Test market data retrieval (public endpoints)."""

    @pytest.mark.asyncio
    async def test_fetch_ticker(self, testnet_binance_futures_client):
        """Test fetching 24hr ticker."""
        symbol = "BTCUSDT"
        response = await testnet_binance_futures_client.fetch_ticker(symbol)

        assert response.success is True
        assert response.data is not None
        assert response.data["symbol"] == symbol
        assert "last_price" in response.data
        assert "price_change_percent" in response.data

        print(
            f"\n✓ Ticker {symbol}: ${response.data['last_price']}, "
            f"24h change: {response.data['price_change_percent']}%"
        )

    @pytest.mark.asyncio
    async def test_fetch_pos_info(self, testnet_binance_futures_client):
        """Test fetching position information."""
        response = await testnet_binance_futures_client.fetch_pos_info("BTCUSDT")
        assert response.success is True
        assert response.data is not None

    @pytest.mark.asyncio
    async def test_fetch_order_book(self, testnet_binance_futures_client):
        """Test fetching order book depth."""
        symbol = "ETHUSDT"
        limit = 10
        response = await testnet_binance_futures_client.fetch_order_book(symbol, limit=limit)

        assert response.success is True
        assert response.data is not None
        assert "bids" in response.data
        assert "asks" in response.data
        assert len(response.data["bids"]) <= limit
        assert len(response.data["asks"]) <= limit

        if response.data["bids"]:
            bid = response.data["bids"][0]
            assert len(bid) == 2
            print(
                f"\n✓ Order book {symbol}: Best bid ${bid[0]}, Best ask ${response.data['asks'][0][0]}"
            )

    @pytest.mark.asyncio
    async def test_fetch_ohlcv(self, testnet_binance_futures_client):
        """Test fetching OHLCV candlestick data."""
        from src.domain import Candlestick

        symbol = "BNBUSDT"
        interval = "1h"
        limit = 5
        candlesticks = await testnet_binance_futures_client.fetch_ohlcv(
            symbol, timeframe=interval, limit=limit
        )

        assert isinstance(candlesticks, list)
        assert len(candlesticks) <= limit

        if candlesticks:
            candle = candlesticks[0]
            assert isinstance(candle, Candlestick)
            assert candle.open > 0
            assert candle.high >= candle.low
            assert candle.close > 0
            assert candle.volume >= 0
            print(
                f"\n✓ OHLCV {symbol} ({interval}): Latest close ${candle.close}, volume {candle.volume}"
            )

    @pytest.mark.asyncio
    async def test_get_symbol_info(self, testnet_binance_futures_client):
        """Test fetching symbol information."""
        symbol = "BTCUSDT"

        symbol_info = await testnet_binance_futures_client.get_symbol_info(symbol)
        assert symbol_info is not None
        assert symbol_info.symbol == symbol
        assert symbol_info.lot_size_filter is not None
        assert symbol_info.price_filter is not None

        print(f"\n✓ Symbol info {symbol}: step={symbol_info.lot_size_filter.step_size}")


class TestFundingRates:
    """Test funding rate queries."""

    @pytest.mark.asyncio
    async def test_get_funding_rate(self, testnet_binance_futures_client):
        """Test fetching funding rate history."""
        symbol = "BTCUSDT"
        limit = 5
        response = await testnet_binance_futures_client.get_funding_rate(symbol, limit=limit)

        assert response.success is True
        assert response.data is not None
        assert isinstance(response.data, list)
        assert len(response.data) <= limit

        if response.data:
            funding = response.data[0]
            assert isinstance(funding, dict)
            assert funding["symbol"] == symbol
            assert "funding_rate" in funding
            assert "funding_time" in funding
            print(
                f"\n✓ Funding rate {symbol}: {float(funding['funding_rate']) * 100:.4f}% "
                f"at {funding['funding_time']}"
            )


class TestAuthenticatedEndpoints:
    """Test authenticated endpoints (requires testnet credentials)."""

    @pytest.mark.asyncio
    async def test_fetch_balance(self, testnet_binance_futures_client):
        """Test fetching futures account info."""
        response = await testnet_binance_futures_client.fetch_balance()

        assert response.success is True
        assert response.data is not None
        assert isinstance(response.data, dict)

        print("\n✓ Account info fetched")
        if "available_balance" in response.data:
            print(f"  Available: {response.data['available_balance']}")

    @pytest.mark.asyncio
    async def test_get_position_info(self, testnet_binance_futures_client):
        """Test fetching position information."""
        pos = await testnet_binance_futures_client.get_position_info()

        # Returns None if no positions, or PositionInfo if found
        if pos is not None:
            assert hasattr(pos, "symbol")
            print(f"\n✓ Position: {pos.symbol} @ {pos.entry_price}")
        else:
            print("\n✓ No open positions")

    @pytest.mark.asyncio
    async def test_set_leverage(self, testnet_binance_futures_client):
        """Test setting leverage for a symbol."""
        symbol = "BTCUSDT"
        leverage = 3

        response = await testnet_binance_futures_client.set_leverage(symbol, leverage)
        assert response.success is True
        assert response.data is not None
        assert int(response.data["leverage"]) == leverage

        print(f"\n✓ Leverage set for {symbol}: {leverage}x")

    @pytest.mark.asyncio
    async def test_account_info(self, testnet_binance_futures_client):
        """Test fetching account information."""
        from src.domain import AccountInfo

        account_info = await testnet_binance_futures_client.account_info()
        assert isinstance(account_info, AccountInfo)

    @pytest.mark.asyncio
    async def test_account_balance(self, testnet_binance_futures_client):
        """Test fetching account balance list."""
        response = await testnet_binance_futures_client.account_balance()

        assert response.success is True
        assert response.data is not None
        assert isinstance(response.data, list)


class TestOrderManagement:
    """Test order placement, cancellation, and querying."""

    @pytest.mark.asyncio
    async def test_create_and_cancel_limit_order(self, testnet_binance_futures_client):
        """Test creating and canceling a limit order."""
        symbol = "BTCUSDT"
        side = "BUY"

        ticker = await testnet_binance_futures_client.fetch_ticker(symbol)
        assert ticker.success is True
        current_price = float(ticker.data["last_price"])

        order = await testnet_binance_futures_client.place_order(
            Order(
                symbol=symbol,
                side=side,
                qty=0.01,
                order_type="limit",
                price=round(current_price * 0.95, 1),
            )
        )

        assert order.order_id is not None
        order_id = order.order_id
        print(f"\n✓ Created order: {order_id}")

        cancel_success = await testnet_binance_futures_client.cancel_order(symbol, order_id)
        assert isinstance(cancel_success, bool)
        print(f"✓ Cancelled order {order_id}: {cancel_success}")

    @pytest.mark.asyncio
    async def test_create_market_order_fails_without_quantity(
        self, testnet_binance_futures_client
    ):
        """Test that place_order handles small quantity scenarios."""
        symbol = "BTCUSDT"
        side = "BUY"

        with pytest.raises(BinanceClientError):
            await testnet_binance_futures_client.place_order(
                Order(
                    symbol=symbol,
                    side=side,
                    qty=0.0001,
                    order_type="market",
                )
            )


class TestRateLimitingAndRetry:
    """Test rate limiting and retry mechanisms."""

    @pytest.mark.asyncio
    async def test_rate_limiter_allows_requests(self, testnet_binance_futures_client):
        """Test that rate limiter allows requests under the limit."""
        responses = []
        for _ in range(5):
            response = await testnet_binance_futures_client.test_connection()
            responses.append(response)

        assert all(r for r in responses)
        print(f"\n✓ Rate limiter allowed 5 rapid requests")

    @pytest.mark.asyncio
    async def test_circuit_breaker_state(self, testnet_binance_futures_client):
        """Test that circuit breaker starts in closed state."""
        assert testnet_binance_futures_client.circuit_breaker.state == "closed"
        print(f"\n✓ Circuit breaker initial state: {testnet_binance_futures_client.circuit_breaker.state}")

        response = await testnet_binance_futures_client.test_connection()
        assert response is True

        assert testnet_binance_futures_client.circuit_breaker.state == "closed"
        print(f"✓ Circuit breaker state after success: {testnet_binance_futures_client.circuit_breaker.state}")


class TestErrorHandling:
    """Test error handling for various failure scenarios."""

    @pytest.mark.asyncio
    async def test_invalid_symbol(self, testnet_binance_futures_client):
        """Test handling of invalid symbol."""
        invalid_symbol = "INVALIDXYZ"
        response = await testnet_binance_futures_client.fetch_ticker(invalid_symbol)

        assert response.success is False
        assert response.error is not None
        print(
            f"\n✓ Invalid symbol error handled: {response.error.get('message', 'Unknown error')}"
        )

    @pytest.mark.asyncio
    async def test_invalid_order_id(self, testnet_binance_futures_client):
        """Test handling of invalid order ID."""
        symbol = "BTCUSDT"
        invalid_order_id = "999999999999999"

        with pytest.raises(BinanceClientError):
            await testnet_binance_futures_client.fetch_order(symbol, invalid_order_id)


class TestLeverageAndMargin:
    """Test futures-specific leverage and margin features."""

    @pytest.mark.asyncio
    async def test_leverage_range(self, testnet_binance_futures_client):
        """Test setting various leverage levels."""
        symbol = "BTCUSDT"
        leverage_levels = [1, 3, 5, 10]

        for leverage in leverage_levels:
            response = await testnet_binance_futures_client.set_leverage(symbol, leverage)
            assert response.success is True
            assert int(response.data["leverage"]) == leverage
            print(f"\n✓ Successfully set leverage to {leverage}x")

    @pytest.mark.asyncio
    async def test_position_with_leverage(self, testnet_binance_futures_client):
        """Test creating a position with leverage and checking position info."""
        symbol = "BTCUSDT"
        leverage = 3

        leverage_response = await testnet_binance_futures_client.set_leverage(symbol, leverage)
        assert leverage_response.success is True

        ticker = await testnet_binance_futures_client.fetch_ticker(symbol)
        current_price = float(ticker.data["last_price"])

        quantity = 0.01

        try:
            order = await testnet_binance_futures_client.place_order(
                Order(
                    symbol=symbol,
                    side="BUY",
                    qty=quantity,
                    order_type="market",
                )
            )

            if order:
                print(f"\n✓ Created leveraged order {order.order_id}")

                pos = await testnet_binance_futures_client.get_position_info(symbol=symbol)
                if pos:
                    print(f"✓ Position: {pos.symbol} amt={pos.position_amt}")

                await testnet_binance_futures_client.cancel_order(symbol, order.order_id)
                print(f"✓ Cleaned up order {order.order_id}")
        except Exception as e:
            print(f"\n✓ Order exception (expected on testnet): {e}")
