import asyncio
import json

import pytest

from src.domain import Signal
from src.execution import BaseExecutionEngine
from src.market_collector import MarketDataCollector
from src.strategies.pair_strategy import PairsStrategy
from src.trade_manager import TradeManager


class TestCollectorStrategyEngine:
    @pytest.mark.asyncio
    async def test_full_cycle(
        self,
        market_collector_with_asyncio_publisher: MarketDataCollector,
        execution_engine: BaseExecutionEngine,
        trade_manager: TradeManager,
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

        trade_manager.start_listening()
        assert trade_manager.is_listening

        trade_manager.register_strategies([pair_strategy.strategy_name])

        open_event = asyncio.Event()

        async def callback(signal: Signal):
            if signal.signal_type == "OPEN":
                open_event.set()

        trade_manager.consumer.register_callback(
            f"signals:{pair_strategy.strategy_name}",
            callback,
            parser=lambda data: Signal(**json.loads(data["data"])),
        )

        # Allow time for an OPEN signal to be generated and flow through
        await asyncio.wait_for(open_event.wait(), timeout=10)

        # Cleanup
        trade_manager.stop_listening()
        pair_strategy.stop_listening()
        await collector.stop()
