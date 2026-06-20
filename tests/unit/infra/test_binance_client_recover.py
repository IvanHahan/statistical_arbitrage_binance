"""Unit tests for BinanceClient.recover_avg_price.

T-032: Binance Futures testnet intermittently returns avgPrice=0 in
place_order / fetch_order / allOrders even when the order has filled.
GET /fapi/v1/userTrades is the canonical source for the actual fill
price and is unaffected by this bug. recover_avg_price queries
userTrades, filters by orderId, and returns the VWAP of all fills.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.infra.exchange.binance_client import BinanceClient


@pytest.fixture
def mock_binance_client():
    """Create a BinanceClient with mocked internal state."""
    client = BinanceClient.__new__(BinanceClient)
    client.config = MagicMock()
    client.config.mode = "testnet"
    client.rate_limiter = MagicMock()
    client.circuit_breaker = MagicMock()
    client.circuit_breaker.allow_request = MagicMock(return_value=True)
    return client


def _trade(order_id: int, price: float, qty: float):
    return {"orderId": order_id, "price": str(price), "qty": str(qty)}


@pytest.mark.asyncio
async def test_recover_avg_price_single_fill(mock_binance_client):
    """Single fill: returns the trade price as-is."""
    raw_client = AsyncMock()
    raw_client.futures_account_trades = AsyncMock(
        return_value=[_trade(12345, 3.306, 92)]
    )
    mock_binance_client._get_client = MagicMock(return_value=raw_client)

    price = await mock_binance_client.recover_avg_price(
        symbol="ILVUSDT", order_id="12345", order_time_ms=1781760260442
    )

    assert price == pytest.approx(3.306)


@pytest.mark.asyncio
async def test_recover_avg_price_vwap_multiple_fills(mock_binance_client):
    """Multi-fill: returns the VWAP across all fills."""
    raw_client = AsyncMock()
    raw_client.futures_account_trades = AsyncMock(
        return_value=[
            _trade(12345, 3.30, 50),
            _trade(12345, 3.31, 42),
        ]
    )
    mock_binance_client._get_client = MagicMock(return_value=raw_client)

    # VWAP = (3.30*50 + 3.31*42) / (50+42) = 3.3045652173913043
    price = await mock_binance_client.recover_avg_price(
        symbol="BTCUSDT", order_id="12345", order_time_ms=1781760260442
    )

    assert price == pytest.approx(3.3045652173913043)


@pytest.mark.asyncio
async def test_recover_avg_price_filters_by_order_id(mock_binance_client):
    """userTrades returns many trades; filter to the right orderId."""
    raw_client = AsyncMock()
    raw_client.futures_account_trades = AsyncMock(
        return_value=[
            _trade(99999, 1.0, 10),  # wrong order
            _trade(12345, 3.306, 92),  # right order
            _trade(88888, 5.0, 20),  # wrong order
        ]
    )
    mock_binance_client._get_client = MagicMock(return_value=raw_client)

    price = await mock_binance_client.recover_avg_price(
        symbol="ILVUSDT", order_id="12345", order_time_ms=1781760260442
    )

    assert price == pytest.approx(3.306)


@pytest.mark.asyncio
async def test_recover_avg_price_no_match_returns_none(mock_binance_client):
    """No matching trade: returns None after max_attempts retries."""
    raw_client = AsyncMock()
    raw_client.futures_account_trades = AsyncMock(
        return_value=[_trade(99999, 1.0, 10)]
    )
    mock_binance_client._get_client = MagicMock(return_value=raw_client)

    price = await mock_binance_client.recover_avg_price(
        symbol="ILVUSDT",
        order_id="12345",
        order_time_ms=1781760260442,
        max_attempts=2,
        retry_delay_seconds=0.01,
    )

    assert price is None
    assert raw_client.futures_account_trades.await_count == 2


@pytest.mark.asyncio
async def test_recover_avg_price_retries_then_succeeds(mock_binance_client):
    """First calls return no matching trade, third call succeeds."""
    raw_client = AsyncMock()
    raw_client.futures_account_trades = AsyncMock(
        side_effect=[
            [],
            [],
            [_trade(12345, 3.306, 92)],
        ]
    )
    mock_binance_client._get_client = MagicMock(return_value=raw_client)

    price = await mock_binance_client.recover_avg_price(
        symbol="ILVUSDT",
        order_id="12345",
        order_time_ms=1781760260442,
        max_attempts=3,
        retry_delay_seconds=0.01,
    )

    assert price == pytest.approx(3.306)
    assert raw_client.futures_account_trades.await_count == 3


@pytest.mark.asyncio
async def test_recover_avg_price_no_order_id_returns_none(mock_binance_client):
    """Empty order_id: returns None without calling userTrades."""
    raw_client = AsyncMock()
    raw_client.futures_account_trades = AsyncMock()
    mock_binance_client._get_client = MagicMock(return_value=raw_client)

    price = await mock_binance_client.recover_avg_price(
        symbol="ILVUSDT", order_id="", order_time_ms=1781760260442
    )

    assert price is None
    raw_client.futures_account_trades.assert_not_called()


@pytest.mark.asyncio
async def test_recover_avg_price_handles_user_trades_error(
    mock_binance_client,
):
    """userTrades raises: retries and eventually returns None."""
    raw_client = AsyncMock()
    raw_client.futures_account_trades = AsyncMock(
        side_effect=Exception("userTrades error")
    )
    mock_binance_client._get_client = MagicMock(return_value=raw_client)

    price = await mock_binance_client.recover_avg_price(
        symbol="ILVUSDT",
        order_id="12345",
        order_time_ms=1781760260442,
        max_attempts=2,
        retry_delay_seconds=0.01,
    )

    assert price is None


@pytest.mark.asyncio
async def test_recover_avg_price_zero_price_in_trade_returns_none(
    mock_binance_client,
):
    """All trades have price=0: returns None (defensive)."""
    raw_client = AsyncMock()
    raw_client.futures_account_trades = AsyncMock(
        return_value=[_trade(12345, 0, 92)]
    )
    mock_binance_client._get_client = MagicMock(return_value=raw_client)

    price = await mock_binance_client.recover_avg_price(
        symbol="ILVUSDT",
        order_id="12345",
        order_time_ms=1781760260442,
        max_attempts=1,
    )

    assert price is None
