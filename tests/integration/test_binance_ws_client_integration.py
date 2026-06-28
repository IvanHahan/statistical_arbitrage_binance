import asyncio

import pytest


class TestWebSocketStreams:
    """Test WebSocket real-time data streams."""

    @pytest.mark.asyncio
    async def test_watch_ticker_single_symbol(self, binance_ws_client):
        """Test watching ticker updates for a single symbol via WebSocket."""
        symbol = "BTCUSDT"
        received_updates = []
        event = asyncio.Event()

        async def callback(msg_symbol, data):
            received_updates.append(data)
            print(
                f"\n✓ Received ticker update: {msg_symbol} @ "
                f"bid={data.get('b', 'N/A')}, ask={data.get('a', 'N/A')}"
            )
            event.set()

        # Subscribe to ticker in background task
        watch_task = asyncio.create_task(
            binance_ws_client.watch_ticker(symbol, callback)
        )

        # Wait for at least one update (book tickers update very frequently)
        await asyncio.wait_for(event.wait(), timeout=120)

        # Cancel the watch task
        watch_task.cancel()
        try:
            await watch_task
        except asyncio.CancelledError:
            pass
        binance_ws_client.close()
        # Verify we received updates
        assert len(received_updates) > 0
        print(f"✓ Received {len(received_updates)} ticker updates in 3 seconds")

    @pytest.mark.asyncio
    async def test_watch_ticker_multiple_symbols(self, binance_ws_client):
        """Test watching ticker updates for multiple symbols via WebSocket."""
        symbols = ["BTCUSDT", "ETHUSDT"]
        received_updates = {symbol: [] for symbol in symbols}
        event = asyncio.Event()

        async def callback(msg_symbol, data):
            if msg_symbol in received_updates:
                received_updates[msg_symbol].append(data)
                print(
                    f"\n✓ Received update: {msg_symbol} @ "
                    f"bid={data.get('b', 'N/A')}, ask={data.get('a', 'N/A')}"
                )
            if all(len(updates) > 0 for updates in received_updates.values()):
                event.set()

        # Watch multiple symbols in background task
        watch_task = asyncio.create_task(
            binance_ws_client.watch_ticker(symbols, callback)
        )

        # Wait for updates
        await asyncio.wait_for(event.wait(), timeout=120)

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
