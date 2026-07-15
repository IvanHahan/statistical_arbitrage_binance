import uuid

import pytest

from src.domain import Position, PositionLeg


class TestPositionCRUDIntegration:

    @pytest.mark.asyncio
    async def test_position_crud_create_close_position(self, position_crud):
        position_id = f"pos-{uuid.uuid4().hex[:8]}"
        strategy_id = f"strategy-{uuid.uuid4().hex[:8]}"

        position = Position(
            id=position_id,
            strategy_type=strategy_id,
            status="OPEN",
            legs=[
                PositionLeg(
                    id=f"leg-{uuid.uuid4().hex[:8]}",
                    symbol="BTCUSDT",
                    side="LONG",
                    quantity=0.1,
                    entry_price=50000.0,
                    expected_entry_price=50000.0,
                )
            ],
            metadata={"foo": "bar"},
        )

        # Act: create position
        created = await position_crud.create(
            position_id=position.id,
            strategy_type=position.strategy_type,
            legs=position.legs,
            metadata=position.metadata,
        )
        assert created is not None
        assert created.id == position_id
        assert created.strategy_type == strategy_id
        assert len(created.legs) == 1
        assert created.legs[0].symbol == "BTCUSDT"
        assert created.legs[0].side == "LONG"

        # Check active positions
        active_positions = await position_crud.get_active_positions(
            strategy_type=strategy_id
        )
        assert any(p.id == position_id for p in active_positions)

        # Act: close position
        close_result = await position_crud.close_position(
            position_id=position_id,
            exit_prices={created.legs[0].id: 50000.0},
            status="CLOSED",
        )
        assert close_result is not None
        assert close_result.status == "CLOSED"
        assert all(leg.status == "CLOSED" for leg in close_result.legs)

        # After closing, should not be in active positions
        active_positions_after = await position_crud.get_active_positions(
            strategy_id
        )
        assert all(p.id != position_id for p in active_positions_after)
