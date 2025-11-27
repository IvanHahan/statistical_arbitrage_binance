import pytest

from src.domain import ExecutionResult, Order, Signal, TradeLeg
from src.position_manager import BasePositionManager


class TestPositionManagerIntegration:

    @pytest.mark.asyncio
    async def test_position_manager_create_close_position(
        self,
        position_manager: BasePositionManager,
    ):

        strategy_id = "strategy-123"
        signal = Signal(
            id=strategy_id,
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(id="leg-1", symbol="BTCUSDT", side="BUY", target_size_usd=0.1)
            ],
            confidence=0.9,
            metadata={"foo": "bar"},
        )
        order = Order(
            symbol="BTCUSDT",
            side="BUY",
            order_type="market",
            avg_price=50000.0,
            qty=0.1,
            status="FILLED",
            filled_qty=0.1,
            order_id="order-1",
            client_order_id="leg-1",
        )
        execution_result = ExecutionResult(
            signal_id=strategy_id,
            id="exec-123",
            success=True,
            orders=[order],
            total_latency_ms=123,
            error=None,
        )

        # Act: create position
        position = await position_manager.create_position(signal, execution_result)
        assert position is not None
        assert position.strategy_id == strategy_id
        assert len(position.legs) == 1
        assert position.legs[0].symbol == "BTCUSDT"
        assert position.legs[0].side == "LONG"

        # Check active positions
        active_positions = await position_manager.get_active_positions(strategy_id)
        assert any(p.id == position.id for p in active_positions)

        # Act: close position
        close_result = await position_manager.close_position(
            position_id=position.id,
            exit_prices={
                order.client_order_id: order.avg_price
                for order in execution_result.orders
            },
            status="CLOSED",
        )
        assert close_result is not None
        assert close_result.status == "CLOSED"

        # After closing, should not be in active positions
        active_positions_after = await position_manager.get_active_positions(
            strategy_id
        )
        assert all(p.id != position.id for p in active_positions_after)
