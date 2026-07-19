"""Unit tests for BinanceWebSocketClient cancel / cleanup paths."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.infra.exchange.binance_client import BinanceClientConfig
from src.infra.exchange.binance_ws_client import BinanceWebSocketClient


@pytest.mark.asyncio
async def test_watch_ticker_cancel_during_connect_does_not_raise_unbound_local():
    """Cancel before ``ws`` is bound must not crash in ``finally``."""
    client = BinanceWebSocketClient(
        BinanceClientConfig(mode="testnet", sdk="futures")
    )

    class _FailingConnect:
        async def __aenter__(self):
            raise asyncio.CancelledError()

        async def __aexit__(self, *args):
            return False

    with patch(
        "src.infra.exchange.binance_ws_client.websockets.connect",
        return_value=_FailingConnect(),
    ):
        task = asyncio.create_task(client.watch_ticker(["BTCUSDT"]))
        with pytest.raises(asyncio.CancelledError):
            await task

    assert client._active_ws == set()


@pytest.mark.asyncio
async def test_watch_ticker_discards_ws_after_connected_cancel():
    """Connected sockets are removed from ``_active_ws`` on cancel."""
    client = BinanceWebSocketClient(
        BinanceClientConfig(mode="testnet", sdk="futures")
    )
    fake_ws = MagicMock()
    fake_ws.recv = AsyncMock(side_effect=asyncio.CancelledError())

    class _Connected:
        async def __aenter__(self):
            return fake_ws

        async def __aexit__(self, *args):
            return False

    with patch(
        "src.infra.exchange.binance_ws_client.websockets.connect",
        return_value=_Connected(),
    ):
        with pytest.raises(asyncio.CancelledError):
            await client.watch_ticker(["BTCUSDT"])

    assert fake_ws not in client._active_ws
