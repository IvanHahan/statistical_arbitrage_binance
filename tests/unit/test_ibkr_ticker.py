"""Unit tests for IBKR ticker price extraction."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from src.infra.exchange.ibkr_feed import _ticker_to_tickdata
from src.infra.exchange.ibkr_ticker import ib_ticker_price, ib_ticker_timestamp_ms


@pytest.mark.unit
def test_ib_ticker_price_uses_last_when_bid_ask_missing():
    ticker = MagicMock(bid=0, ask=0, last=4125.5, close=0)
    ticker.marketPrice = MagicMock(return_value=0)
    assert ib_ticker_price(ticker) == 4125.5


@pytest.mark.unit
def test_ib_ticker_timestamp_ms_accepts_datetime():
    dt = datetime(2024, 1, 15, 12, 0, tzinfo=timezone.utc)
    assert ib_ticker_timestamp_ms(MagicMock(time=dt)) == int(dt.timestamp() * 1000)


@pytest.mark.unit
def test_ticker_to_tickdata_delayed_last_only():
    ticker = MagicMock(
        bid=0,
        ask=0,
        last=110.25,
        close=0,
        bidSize=0,
        askSize=0,
        time=None,
    )
    ticker.marketPrice = MagicMock(return_value=0)
    tick = _ticker_to_tickdata("ZN", ticker)
    assert tick is not None
    assert tick.price == 110.25
    assert tick.bid == 110.25
    assert tick.ask == 110.25
