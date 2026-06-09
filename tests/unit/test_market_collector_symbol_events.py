"""Unit tests for MarketDataCollector symbol event publishing.

Tests that MarketDataCollector publishes ``symbols:added`` and
``symbols:removed`` events when its subscription set changes via
``update_symbols()``.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.market_collector.collector import MarketCollectorConfig, MarketDataCollector


@pytest.fixture
def mock_publisher():
    pub = AsyncMock()
    pub.publish = AsyncMock(return_value="test-id")
    return pub


@pytest.fixture
def collector(mock_publisher):
    ws = MagicMock()
    ws.watch_ticker = AsyncMock()
    ws.close = AsyncMock()
    return MarketDataCollector(
        config=MarketCollectorConfig(),
        exchange_client=ws,
        publisher=mock_publisher,
    )


@pytest.mark.asyncio
async def test_update_symbols_publishes_added(collector, mock_publisher):
    """Adding symbols should publish symbols:added."""
    collector.symbols = ["BTCUSDT"]

    await collector.update_symbols(["BTCUSDT", "ETHUSDT"])

    mock_publisher.publish.assert_called()
    calls = mock_publisher.publish.call_args_list
    added_call = [c for c in calls if c[0][0] == "symbols:added"]
    assert len(added_call) == 1
    payload = json.loads(added_call[0][0][1]["data"])
    assert payload["symbols"] == ["ETHUSDT"]


@pytest.mark.asyncio
async def test_update_symbols_publishes_removed(collector, mock_publisher):
    """Removing symbols should publish symbols:removed."""
    collector.symbols = ["BTCUSDT", "ETHUSDT"]

    await collector.update_symbols(["BTCUSDT"])

    calls = mock_publisher.publish.call_args_list
    removed_call = [c for c in calls if c[0][0] == "symbols:removed"]
    assert len(removed_call) == 1
    payload = json.loads(removed_call[0][0][1]["data"])
    assert payload["symbols"] == ["ETHUSDT"]


@pytest.mark.asyncio
async def test_update_symbols_publishes_added_and_removed(collector, mock_publisher):
    """Simultaneous add and remove should publish both events."""
    collector.symbols = ["BTCUSDT"]

    await collector.update_symbols(["ETHUSDT"])

    calls = mock_publisher.publish.call_args_list
    streams = {c[0][0] for c in calls}
    assert "symbols:added" in streams
    assert "symbols:removed" in streams

    added_call = [c for c in calls if c[0][0] == "symbols:added"][0]
    removed_call = [c for c in calls if c[0][0] == "symbols:removed"][0]
    assert json.loads(added_call[0][1]["data"])["symbols"] == ["ETHUSDT"]
    assert json.loads(removed_call[0][1]["data"])["symbols"] == ["BTCUSDT"]


@pytest.mark.asyncio
async def test_update_symbols_no_publish_when_unchanged(collector, mock_publisher):
    """No events when symbol list does not change."""
    collector.symbols = ["BTCUSDT", "ETHUSDT"]

    await collector.update_symbols(["BTCUSDT", "ETHUSDT"])

    for call in mock_publisher.publish.call_args_list:
        assert call[0][0] not in ("symbols:added", "symbols:removed")


@pytest.mark.asyncio
async def test_update_symbols_no_publish_without_publisher():
    """Should not fail when publisher is None."""
    ws = MagicMock()
    ws.watch_ticker = AsyncMock()
    ws.close = AsyncMock()
    coll = MarketDataCollector(
        config=MarketCollectorConfig(),
        exchange_client=ws,
        publisher=None,
    )
    coll.symbols = ["BTCUSDT"]

    await coll.update_symbols(["BTCUSDT", "ETHUSDT"])

    # No exception raised; test passes implicitly.
