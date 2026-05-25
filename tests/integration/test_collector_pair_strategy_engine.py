import asyncio

import pytest

from src.domain import Signal
from src.execution import ExecutionEngine
from src.market_collector import MarketDataCollector
from src.strategies.pair_strategy import PairsStrategy


class TestCollectorStrategyEngine:

    @pytest.mark.asyncio
    async def test_full_cycle(
        self,
        market_collector_with_asyncio_publisher: MarketDataCollector,
        execution_engine: ExecutionEngine,
        pair_strategy: PairsStrategy,
    ):
        """Test end-to-end data flow from collector to execution engine."""
        collector = market_collector_with_asyncio_publisher
        engine = execution_engine

        # Start the market data collector
        await collector.start()
        assert collector.is_running

        pair_strategy.start_listening()
        assert pair_strategy.is_listening

        engine.start_listening()
        assert engine.is_listening

        engine.register_strategies([pair_strategy.strategy_name])

        open_event = asyncio.Event()
        close_event = asyncio.Event()

        def callback(signal: Signal):
            if signal.signal_type == "OPEN":
                open_event.set()
            elif signal.signal_type == "CLOSE":
                close_event.set()

        engine.consumer.register_callback(
            f"signals:{pair_strategy.strategy_name}", callback
        )

        # Allow some time for processing
        await asyncio.wait_for(
            asyncio.gather(open_event.wait(), close_event.wait()),
            timeout=60,
        )

        # Cleanup
        engine.stop_listening()
        pair_strategy.stop_listening()
        collector.stop()
