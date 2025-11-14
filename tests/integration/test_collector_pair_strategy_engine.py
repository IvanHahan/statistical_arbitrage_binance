import asyncio

import pytest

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
        collector.start()
        assert collector.is_running

        pair_strategy.start_listening()
        assert pair_strategy.is_listening

        engine.start_listening()
        assert engine.is_listening

        engine.register_strategies([pair_strategy.strategy_name])

        event = asyncio.Event()

        def callback(signal: dict):
            event.set()

        engine.consumer.register_callback(
            f"signals:{pair_strategy.strategy_name}", engine._on_signal
        )

        # Allow some time for processing
        await asyncio.wait_for(
            event.wait(),
            timeout=30,
        )

        # Cleanup
        engine.stop_listening()
        pair_strategy.stop_listening()
        collector.stop()
