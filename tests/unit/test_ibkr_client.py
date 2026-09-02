"""Unit tests for IBKRClient (mocked ib_async)."""

from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.domain import Order
from src.infra.exchange.ibkr_client import (
    IBKRClient,
    IBKRClientError,
    _bar_date_to_ms,
    _bars_to_candlesticks,
)
from src.infra.exchange.ibkr_config import IBKRClientConfig


@pytest.fixture
def ibkr_config():
    return IBKRClientConfig(host="127.0.0.1", port=4002, client_id=99)


@pytest.fixture
def mock_ib():
    ib = MagicMock()
    ib.isConnected.return_value = True
    ib.connectAsync = AsyncMock()
    es_contract = MagicMock(
        secType="FUT",
        symbol="ES",
        lastTradeDateOrContractMonth="20260919",
    )
    ib.reqContractDetailsAsync = AsyncMock(
        return_value=[MagicMock(contract=es_contract)]
    )
    ib.qualifyContractsAsync = AsyncMock(
        side_effect=lambda c: [c]
    )
    ib.accountSummaryAsync = AsyncMock(return_value=[])
    ib.reqPositionsAsync = AsyncMock(return_value=[])
    ib.trades.return_value = []
    ib.reqMarketDataType = MagicMock()
    return ib


@pytest.mark.unit
@pytest.mark.asyncio
async def test_ensure_connected(ibkr_config, mock_ib):
    client = IBKRClient(ibkr_config, ib=mock_ib)
    await client.ensure_connected()
    mock_ib.connectAsync.assert_awaited_once()
    mock_ib.reqMarketDataType.assert_called_once_with(3)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_fetch_ohlcv_maps_bars(ibkr_config, mock_ib):
    bar = MagicMock()
    bar.date.timestamp.return_value = 1_700_000_000.0
    bar.open = 100.0
    bar.high = 101.0
    bar.low = 99.0
    bar.close = 100.5
    bar.volume = 1000.0
    mock_ib.reqHistoricalDataAsync = AsyncMock(return_value=[bar])

    client = IBKRClient(ibkr_config, ib=mock_ib)
    candles = await client.fetch_ohlcv("ES", timeframe="1h", limit=10)
    assert len(candles) == 1
    assert candles[0].close == 100.5


@pytest.mark.unit
@pytest.mark.asyncio
async def test_place_order_market(ibkr_config, mock_ib):
    trade = MagicMock()
    trade.order.orderId = 42
    trade.orderStatus.avgFillPrice = 5000.0
    trade.orderStatus.filled = 1.0
    trade.orderStatus.status = "Filled"
    mock_ib.placeOrder.return_value = trade

    client = IBKRClient(ibkr_config, ib=mock_ib)
    order = Order(
        symbol="ES",
        side="BUY",
        qty=1.0,
        order_type="market",
    )
    filled = await client.place_order(order)
    assert filled.order_id == "42"
    assert filled.avg_price == 5000.0
    assert filled.status == "FILLED"


@pytest.mark.unit
def test_bars_to_candlesticks_empty():
    assert _bars_to_candlesticks([]) == []


@pytest.mark.unit
def test_bar_date_to_ms_accepts_datetime_date_and_epoch():
    dt = datetime(2024, 1, 15, 12, 0, tzinfo=timezone.utc)
    assert _bar_date_to_ms(dt) == int(dt.timestamp() * 1000)
    d = date(2024, 1, 15)
    assert _bar_date_to_ms(d) == int(
        datetime(2024, 1, 15, tzinfo=timezone.utc).timestamp() * 1000
    )
    assert _bar_date_to_ms(1_700_000_000) == 1_700_000_000_000


@pytest.mark.unit
def test_bars_to_candlesticks_daily_bar_date():
    bar = MagicMock()
    bar.date = date(2024, 6, 1)
    bar.open = 100.0
    bar.high = 101.0
    bar.low = 99.0
    bar.close = 100.5
    bar.volume = 1000.0
    candles = _bars_to_candlesticks([bar])
    assert len(candles) == 1
    assert candles[0].close == 100.5


@pytest.mark.unit
@pytest.mark.asyncio
async def test_account_info_uses_async_ib_calls(ibkr_config, mock_ib):
    client = IBKRClient(ibkr_config, ib=mock_ib)
    info = await client.account_info()
    mock_ib.accountSummaryAsync.assert_awaited_once()
    mock_ib.reqPositionsAsync.assert_awaited_once()
    assert info.positions == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_account_info_skips_non_numeric_summary_tags(ibkr_config, mock_ib):
    rows = [
        MagicMock(tag="AccountType", value="INDIVIDUAL"),
        MagicMock(tag="NetLiquidation", value="100000.50"),
        MagicMock(tag="AvailableFunds", value="95000.25"),
    ]
    mock_ib.accountSummaryAsync = AsyncMock(return_value=rows)
    client = IBKRClient(ibkr_config, ib=mock_ib)
    info = await client.account_info()
    assert info.total_wallet_balance == 100000.50
    assert info.available_balance == 95000.25


@pytest.mark.unit
@pytest.mark.asyncio
async def test_connect_failure_raises(ibkr_config, mock_ib):
    mock_ib.connectAsync = AsyncMock(side_effect=RuntimeError("refused"))
    ibkr_config.connect_max_retries = 2
    client = IBKRClient(ibkr_config, ib=mock_ib)
    with pytest.raises(IBKRClientError, match="connect failed after 2"):
        await client.ensure_connected()
    assert mock_ib.connectAsync.await_count == 2


@pytest.mark.unit
@pytest.mark.asyncio
async def test_ensure_connected_passes_timeout(ibkr_config, mock_ib):
    ibkr_config.connect_timeout = 45.0
    client = IBKRClient(ibkr_config, ib=mock_ib)
    await client.ensure_connected()
    mock_ib.connectAsync.assert_awaited_once()
    assert mock_ib.connectAsync.await_args.kwargs["timeout"] == 45.0
