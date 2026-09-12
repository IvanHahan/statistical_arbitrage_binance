"""Unit tests for IBKR market data feed."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.infra.exchange.ibkr_feed import IBKRMarketDataFeed


@pytest.mark.unit
@pytest.mark.asyncio
async def test_watch_ticker_skips_unresolved_symbols(monkeypatch):
    client = MagicMock()
    client.ib = MagicMock()
    client.ensure_connected = AsyncMock()
    client._resolve_contract = AsyncMock(
        side_effect=[MagicMock(), ValueError("Unknown IBKR futures symbol 'TN'")]
    )

    feed = IBKRMarketDataFeed(client)
    feed._seed_symbol = AsyncMock()
    feed._stop.set()

    async def _run_watch():
        feed._stop.clear()
        task = __import__("asyncio").create_task(
            feed.watch_ticker(["ES", "TN"], callback=AsyncMock())
        )
        await __import__("asyncio").sleep(0.05)
        feed._stop.set()
        await task

    await _run_watch()
    assert client._resolve_contract.await_count == 2
    assert len(feed._subscriptions) == 1
