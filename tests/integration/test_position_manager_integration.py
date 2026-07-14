import uuid

import pytest

from src.domain import ExecutionResult, Order, Signal, TradeLeg
from src.services.position_manager_service import PositionManagerService


class TestPositionManagerIntegration:

    @pytest.mark.asyncio
    async def test_position_manager_create_close_position(
        self,
        position_manager: PositionManagerService,
    ):

        strategy_id = f"strategy-{uuid.uuid4().hex[:8]}"
        signal = Signal(
            id=strategy_id,
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    id=f"leg-{uuid.uuid4().hex[:8]}",
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=0.1,
                )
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
            order_id=f"order-{uuid.uuid4().hex[:8]}",
            client_order_id=signal.legs[0].id,
        )
        execution_result = ExecutionResult(
            signal_id=strategy_id,
            id=f"exec-{uuid.uuid4().hex[:8]}",
            success=True,
            orders=[order],
            total_latency_ms=123,
            error=None,
        )

        # Act: create position
        position = await position_manager.create_position(signal, execution_result)
        assert position is not None
        assert position.id == strategy_id
        assert position.strategy_type == "test"
        assert len(position.legs) == 1
        assert position.legs[0].symbol == "BTCUSDT"
        assert position.legs[0].side == "LONG"

        # Check active positions
        active_positions = await position_manager.get_active_positions("test")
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
