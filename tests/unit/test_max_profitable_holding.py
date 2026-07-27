"""Unit tests for max profitable holding period (stalled-winner exit)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.domain import INVALIDATING_CLOSE_REASONS, Position, PositionCloseReason, PositionLeg
from src.data_operations.positions import PositionCRUD
from src.services.position_monitor_service import (
    PositionMonitorConfig,
    PositionMonitorService,
)
from tests.unit.trading_service_helpers import make_mock_event_bus_service


def make_position(
    position_id: str,
    *,
    metadata: Optional[Dict[str, Any]] = None,
    entry_time: Optional[datetime] = None,
    unrealized_pnl: float = 5.0,
) -> Position:
    legs_in: List[Dict[str, Any]] = [
        {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
        {"symbol": "ETHUSDT", "side": "SHORT", "entry_price": 3000.0},
    ]
    pos_legs = [
        PositionLeg(
            id=f"{position_id}_leg_{i}",
            symbol=leg["symbol"],
            side=leg["side"],
            entry_price=leg["entry_price"],
            expected_entry_price=leg["entry_price"],
            quantity=1.0,
            current_price=leg["entry_price"],
            unrealized_pnl=unrealized_pnl / 2,
            realized_pnl=0.0,
        )
        for i, leg in enumerate(legs_in)
    ]
    return Position(
        id=position_id,
        strategy_type="basket_strategy_2",
        legs=pos_legs,
        status="OPEN",
        entry_time=entry_time
        or (datetime.now(timezone.utc) - timedelta(hours=5)),
        total_unrealized_pnl=unrealized_pnl,
        metadata=metadata or {"position_budget_usd": 10000.0},
    )


@pytest.fixture
def position_monitor() -> PositionMonitorService:
    config = PositionMonitorConfig(
        stop_loss_pct=0.5,  # very wide so SL does not fire
        max_holding_period=None,
        max_holding_period_enabled=False,
        max_profitable_holding_period=14400,  # 4h
        max_profitable_holding_period_enabled=True,
        min_profitable_pnl_usd=2.0,
        take_profit_pct=None,
        take_profit_usd=None,
        stop_loss_mode="fixed",
        enabled=True,
    )
    mock_crud = MagicMock(spec=PositionCRUD)
    mock_crud.get_active_positions = AsyncMock(return_value=[])
    rm = PositionMonitorService(
        config=config,
        position_crud=mock_crud,
        event_bus_service=make_mock_event_bus_service(),
    )
    rm._current_prices["BTCUSDT"] = 50000.0
    rm._current_prices["ETHUSDT"] = 3000.0
    return rm


def _arm(position_monitor: PositionMonitorService, pos: Position) -> None:
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.0,
    }
    position_monitor.position_crud.get_active_positions = AsyncMock(
        return_value=[pos]
    )


@pytest.mark.asyncio
async def test_profitable_holding_triggers_when_green_and_aged(
    position_monitor: PositionMonitorService,
) -> None:
    pos = make_position(
        "ph_1",
        entry_time=datetime.now(timezone.utc) - timedelta(hours=5),
        unrealized_pnl=5.0,
    )
    _arm(position_monitor, pos)

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_awaited_once()
        assert mock_close.await_args.args[0] is pos
        assert (
            mock_close.await_args.kwargs["reason"]
            == PositionCloseReason.PROFITABLE_HOLDING_EXCEEDED
        )


@pytest.mark.asyncio
async def test_profitable_holding_skips_when_under_cap(
    position_monitor: PositionMonitorService,
) -> None:
    pos = make_position(
        "ph_2",
        entry_time=datetime.now(timezone.utc) - timedelta(hours=1),
        unrealized_pnl=5.0,
    )
    _arm(position_monitor, pos)

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_not_awaited()


@pytest.mark.asyncio
async def test_profitable_holding_skips_when_not_green_enough(
    position_monitor: PositionMonitorService,
) -> None:
    pos = make_position(
        "ph_3",
        entry_time=datetime.now(timezone.utc) - timedelta(hours=5),
        unrealized_pnl=1.0,  # below min_profitable_pnl_usd=2
    )
    _arm(position_monitor, pos)

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_not_awaited()


@pytest.mark.asyncio
async def test_profitable_holding_skips_when_disabled(
    position_monitor: PositionMonitorService,
) -> None:
    position_monitor.config.max_profitable_holding_period_enabled = False
    pos = make_position(
        "ph_4",
        entry_time=datetime.now(timezone.utc) - timedelta(hours=5),
        unrealized_pnl=5.0,
    )
    _arm(position_monitor, pos)

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_not_awaited()


@pytest.mark.asyncio
async def test_profitable_holding_skips_when_cap_unset(
    position_monitor: PositionMonitorService,
) -> None:
    position_monitor.config.max_profitable_holding_period = None
    pos = make_position(
        "ph_5",
        entry_time=datetime.now(timezone.utc) - timedelta(hours=5),
        unrealized_pnl=5.0,
    )
    _arm(position_monitor, pos)

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_not_awaited()


def test_profitable_holding_reason_does_not_invalidate_basket() -> None:
    assert (
        PositionCloseReason.PROFITABLE_HOLDING_EXCEEDED
        not in INVALIDATING_CLOSE_REASONS
    )


@pytest.mark.asyncio
async def test_trigger_close_does_not_lock_for_profitable_holding(
    position_monitor: PositionMonitorService,
) -> None:
    from tests.unit.conftest import published_trading_locks

    pos = make_position("ph_lock")
    await position_monitor._trigger_close(
        pos, reason=PositionCloseReason.PROFITABLE_HOLDING_EXCEEDED
    )
    assert not published_trading_locks()
