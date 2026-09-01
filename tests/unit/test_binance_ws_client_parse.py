"""Unit tests for BinanceWebSocketClient tick parsing."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from src.infra.exchange.binance_ws_client import BinanceWebSocketClient


@pytest.mark.unit
def test_parse_book_ticker_uses_event_time_ms_when_present():
    tick = BinanceWebSocketClient.parse_book_ticker(
        "BTCUSDT",
        {
            "s": "BTCUSDT",
            "b": "100",
            "a": "101",
            "B": "1",
            "A": "2",
            "E": 1_700_000_000_123,
        },
    )
    assert tick.timestamp == 1_700_000_000_123


@pytest.mark.unit
def test_parse_book_ticker_fallback_timestamp_is_milliseconds():
    fixed = datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
    with patch(
        "src.infra.exchange.binance_ws_client.datetime",
        wraps=datetime,
    ) as mock_dt:
        mock_dt.now.return_value = fixed
        tick = BinanceWebSocketClient.parse_book_ticker(
            "BTCUSDT",
            {"s": "BTCUSDT", "b": "100", "a": "101", "B": "1", "A": "2"},
        )
    assert tick.timestamp == int(fixed.timestamp() * 1000)
