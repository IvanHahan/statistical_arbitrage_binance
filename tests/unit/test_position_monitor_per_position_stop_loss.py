"""Unit tests for per-position stop-loss and max-holding-period (ADR-018 D1).

Tests that the PositionMonitor reads per-position thresholds from
Position.metadata, falling back to its global config when absent.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.data_operations.positions import PositionCRUD
from src.domain import Position, PositionCloseReason, PositionLeg
from src.services.position_monitor_service import (
    PositionMonitorConfig,
    PositionMonitorService,
)
from tests.unit.trading_service_helpers import make_mock_event_bus_service


def make_position(
    position_id: str,
    legs: List[Dict[str, Any]],
    metadata: Optional[Dict[str, Any]] = None,
    entry_time: Optional[datetime] = None,
) -> Position:
    """Helper to build a Position with given legs and metadata."""
    pos_legs = []
    for i, leg_in in enumerate(legs):
        pos_legs.append(
            PositionLeg(
                id=f"{position_id}_leg_{i}",
                symbol=leg_in["symbol"],
                side=leg_in["side"],
                entry_price=leg_in["entry_price"],
                expected_entry_price=leg_in["entry_price"],
                quantity=leg_in.get("quantity", 1.0),
                current_price=leg_in.get("current_price", leg_in["entry_price"]),
                unrealized_pnl=leg_in.get("unrealized_pnl", -0.5),
                realized_pnl=0.0,
            )
        )
    if entry_time is None:
        entry_time = datetime.now(timezone.utc) - timedelta(hours=1)
    return Position(
        id=position_id,
        strategy_type="pairs_strategy",
        legs=pos_legs,
        status="OPEN",
        entry_time=entry_time,
        total_unrealized_pnl=sum(leg.get("unrealized_pnl", -0.5) for leg in legs),
        metadata=metadata or {},
    )


@pytest.fixture
def config() -> PositionMonitorConfig:
    return PositionMonitorConfig(
        stop_loss_pct=0.02,
        max_holding_period=86400,
        enabled=True,
    )


@pytest.fixture
def position_monitor(config: PositionMonitorConfig) -> PositionMonitorService:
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


# -----------------------------------------------------------------------
# stop_loss_pct from metadata
# -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stop_loss_pct_from_metadata_used(
    position_monitor: PositionMonitorService,
) -> None:
    """When stamped SL is tighter than global, the stamped value is used."""
    pos = make_position(
        "sl_pos_1",
        legs=[
            {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
            {"symbol": "ETHUSDT", "side": "SHORT", "entry_price": 3000.0},
        ],
        metadata={"stop_loss_pct": 0.01},  # tighter than global 0.02
    )
    # -0.5% = -50/10000 -> under 1% stamp (and 2% global)
    pos.total_unrealized_pnl = -50.0
    pos.metadata["position_budget_usd"] = 10000.0
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.0,
    }

    position_monitor.position_crud.get_active_positions = AsyncMock(return_value=[pos])

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_not_awaited()


@pytest.mark.asyncio
async def test_stop_loss_uses_min_of_metadata_and_global(
    position_monitor: PositionMonitorService,
) -> None:
    """A wide stamped SL is capped by the global monitor stop_loss_pct."""
    pos = make_position(
        "sl_pos_cap",
        legs=[
            {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
            {"symbol": "ETHUSDT", "side": "SHORT", "entry_price": 3000.0},
        ],
        metadata={"stop_loss_pct": 0.05},  # wider than global 0.02
    )
    # -3% = -300/10000 -> misses 5% stamp, hits 2% global cap
    pos.total_unrealized_pnl = -300.0
    pos.metadata["position_budget_usd"] = 10000.0
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.0,
    }

    position_monitor.position_crud.get_active_positions = AsyncMock(return_value=[pos])

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_awaited_once()


@pytest.mark.asyncio
async def test_stop_loss_pct_from_metadata_triggers(
    position_monitor: PositionMonitorService,
) -> None:
    """When metadata has stop_loss_pct, it triggers close at that threshold."""
    pos = make_position(
        "sl_pos_2",
        legs=[
            {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
            {"symbol": "ETHUSDT", "side": "SHORT", "entry_price": 3000.0},
        ],
        metadata={"stop_loss_pct": 0.05},
    )
    # -6% = -600/10000 -> HIT at min(5%, 2% global)=2%
    pos.total_unrealized_pnl = -600.0
    pos.metadata["position_budget_usd"] = 10000.0
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.0,
    }

    position_monitor.position_crud.get_active_positions = AsyncMock(return_value=[pos])

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_awaited_once()


@pytest.mark.asyncio
async def test_stop_loss_pct_fallback_to_global(
    position_monitor: PositionMonitorService,
) -> None:
    """When metadata has no stop_loss_pct, global config.stop_loss_pct is used."""
    pos = make_position(
        "sl_pos_3",
        legs=[
            {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
            {"symbol": "ETHUSDT", "side": "SHORT", "entry_price": 3000.0},
        ],
        metadata={},  # no stop_loss_pct
    )
    # -2.5% = -250/10000 -> exceeds global -2% -> HIT
    pos.total_unrealized_pnl = -250.0
    pos.metadata["position_budget_usd"] = 10000.0
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.0,
    }

    position_monitor.position_crud.get_active_positions = AsyncMock(return_value=[pos])

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_awaited_once()


# -----------------------------------------------------------------------
# max_holding_period from metadata
# -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_max_holding_period_from_metadata_used(
    position_monitor: PositionMonitorService,
) -> None:
    """When metadata is tighter than global, metadata wins via min()."""
    pos = make_position(
        "hp_pos_1",
        legs=[
            {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
            {"symbol": "ETHUSDT", "side": "SHORT", "entry_price": 3000.0},
        ],
        metadata={"max_holding_period": 7200},  # 2 hours < global 86400
        entry_time=datetime.now(timezone.utc) - timedelta(hours=3),  # 3 hours old
    )
    # Positive PnL + exceeded holding period -> HOLDING trigger
    pos.total_unrealized_pnl = 100.0
    pos.metadata["position_budget_usd"] = 10000.0
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.0,
    }

    position_monitor.position_crud.get_active_positions = AsyncMock(return_value=[pos])

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_awaited_once()


@pytest.mark.asyncio
async def test_max_holding_period_uses_min_of_metadata_and_global(
    position_monitor: PositionMonitorService,
) -> None:
    """Global cap wins when it is tighter than the stamped metadata value."""
    # Stamped 10h, global 86400s (24h) by fixture — set global to 1h so min=1h.
    position_monitor.config.max_holding_period = 3600
    pos = make_position(
        "hp_pos_min",
        legs=[
            {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
            {"symbol": "ETHUSDT", "side": "SHORT", "entry_price": 3000.0},
        ],
        metadata={"max_holding_period": 36000},  # 10 hours
        entry_time=datetime.now(timezone.utc) - timedelta(hours=2),  # 2h > 1h global
    )
    pos.total_unrealized_pnl = 100.0
    pos.metadata["position_budget_usd"] = 10000.0
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.0,
    }

    position_monitor.position_crud.get_active_positions = AsyncMock(return_value=[pos])

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_awaited_once()


@pytest.mark.asyncio
async def test_max_holding_period_disabled_skips_close(
    position_monitor: PositionMonitorService,
) -> None:
    """When max_holding_period_enabled is false, timeout closes are skipped."""
    position_monitor.config.max_holding_period_enabled = False
    pos = make_position(
        "hp_pos_disabled",
        legs=[
            {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
            {"symbol": "ETHUSDT", "side": "SHORT", "entry_price": 3000.0},
        ],
        metadata={"max_holding_period": 7200},
        entry_time=datetime.now(timezone.utc) - timedelta(hours=3),
    )
    pos.total_unrealized_pnl = 100.0
    pos.metadata["position_budget_usd"] = 10000.0
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.0,
    }

    position_monitor.position_crud.get_active_positions = AsyncMock(return_value=[pos])

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_not_awaited()


@pytest.mark.asyncio
async def test_max_holding_period_fallback(
    position_monitor: PositionMonitorService,
) -> None:
    """When metadata has no max_holding_period, global config is used."""
    pos = make_position(
        "hp_pos_2",
        legs=[
            {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
            {"symbol": "ETHUSDT", "side": "SHORT", "entry_price": 3000.0},
        ],
        metadata={},  # no max_holding_period
        entry_time=datetime.now(timezone.utc)
        - timedelta(seconds=86401),  # > global 86400
    )
    # Positive PnL + exceeded global holding period -> HOLDING trigger
    pos.total_unrealized_pnl = 100.0
    pos.metadata["position_budget_usd"] = 10000.0
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.0,
    }

    position_monitor.position_crud.get_active_positions = AsyncMock(return_value=[pos])

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_awaited_once()


@pytest.mark.asyncio
async def test_max_holding_period_not_exceeded(
    position_monitor: PositionMonitorService,
) -> None:
    """Position under the effective (min) max_holding_period is NOT closed."""
    pos = make_position(
        "hp_pos_3",
        legs=[
            {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
            {"symbol": "ETHUSDT", "side": "SHORT", "entry_price": 3000.0},
        ],
        metadata={"max_holding_period": 7200},  # 2 hours < global 86400
        entry_time=datetime.now(timezone.utc) - timedelta(hours=1),  # 1 hour old
    )
    # Positive PnL + under per-position holding period -> NOT triggered
    pos.total_unrealized_pnl = 100.0
    pos.metadata["position_budget_usd"] = 10000.0
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.0,
    }

    position_monitor.position_crud.get_active_positions = AsyncMock(return_value=[pos])

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_not_awaited()


# -----------------------------------------------------------------------
# Both fields independent
# -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_both_fields_independent(
    position_monitor: PositionMonitorService,
) -> None:
    """stop_loss_pct and max_holding_period from metadata operate independently."""
    pos = make_position(
        "both_pos",
        legs=[
            {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
            {"symbol": "ETHUSDT", "side": "SHORT", "entry_price": 3000.0},
        ],
        metadata={
            "stop_loss_pct": 0.10,  # 10% — won't trigger at -3%
            "max_holding_period": 3600,  # 1 hour
        },
        entry_time=datetime.now(timezone.utc) - timedelta(hours=2),  # > 1h
    )
    # -3% PnL + exceeded 1h holding period -> HOLDING trigger (not SL)
    pos.total_unrealized_pnl = -300.0
    pos.metadata["position_budget_usd"] = 10000.0
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.0,
    }

    position_monitor.position_crud.get_active_positions = AsyncMock(return_value=[pos])

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        # Should close due to holding period exceeded, despite SL not hit
        mock_close.assert_awaited_once()
        call_reason = mock_close.await_args.kwargs.get("reason", "")
        assert "HOLDING" in call_reason


# -----------------------------------------------------------------------
# Trailing stop / take-profit can be stamped per position (agents)
# -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_trailing_stop_uses_stamped_thresholds(
    position_monitor: PositionMonitorService,
) -> None:
    """Stamped trailing_stop_pct enables trail even when global trail is null."""
    position_monitor.config.trailing_stop_pct = None
    position_monitor.config.trailing_stop_activation_pct = 0.10

    pos = make_position(
        "trail_pos",
        legs=[
            {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
            {"symbol": "ETHUSDT", "side": "SHORT", "entry_price": 3000.0},
        ],
        metadata={
            "trailing_stop_activation_pct": 0.005,
            "trailing_stop_pct": 0.02,
            "stop_loss_pct": 0.10,
            "position_budget_usd": 10000.0,
        },
    )
    # +3% PnL current, +6% best -> drawdown 3% > stamped trail 2% -> trigger
    pos.total_unrealized_pnl = 300.0
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.06,
    }

    position_monitor.position_crud.get_active_positions = AsyncMock(return_value=[pos])

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_awaited_once()
        assert (
            mock_close.await_args.kwargs["reason"]
            == PositionCloseReason.TRAILING_STOP_HIT
        )


@pytest.mark.asyncio
async def test_null_trailing_stop_pct_disables_trail(
    position_monitor: PositionMonitorService,
) -> None:
    """Without trailing_stop_pct (global or stamped), trailing does not fire."""
    position_monitor.config.trailing_stop_pct = None
    position_monitor.config.trailing_stop_activation_pct = 0.005
    position_monitor.config.stop_loss_pct = 0.20

    pos = make_position(
        "no_trail",
        legs=[
            {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
        ],
        metadata={"stop_loss_pct": 0.20, "position_budget_usd": 10000.0},
    )
    pos.total_unrealized_pnl = 300.0
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.06,
    }
    position_monitor.position_crud.get_active_positions = AsyncMock(return_value=[pos])

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 50000.0)
        mock_close.assert_not_awaited()


@pytest.mark.asyncio
async def test_take_profit_uses_stamped_pct(
    position_monitor: PositionMonitorService,
) -> None:
    """Stamped take_profit_pct closes even when global TP is null."""
    position_monitor.config.take_profit_pct = None
    position_monitor.config.take_profit_usd = None
    position_monitor.config.trailing_stop_pct = None
    position_monitor.config.stop_loss_pct = 0.20

    pos = make_position(
        "tp_pos",
        legs=[
            {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 50000.0},
        ],
        metadata={
            "take_profit_pct": 0.05,
            "stop_loss_pct": 0.20,
            "position_budget_usd": 10000.0,
        },
    )
    # +6% = 600/10000 -> above stamped 5% TP
    pos.total_unrealized_pnl = 600.0
    position_monitor._position_risk_state[pos.id] = {
        "is_closing": False,
        "best_combined_pnl_pct": 0.06,
    }
    position_monitor.position_crud.get_active_positions = AsyncMock(return_value=[pos])

    with patch.object(position_monitor, "_trigger_close", AsyncMock()) as mock_close:
        await position_monitor._check_positions_for_symbol("BTCUSDT", 53000.0)
        mock_close.assert_awaited_once()
        assert (
            mock_close.await_args.kwargs["reason"]
            == PositionCloseReason.TAKE_PROFIT_HIT
        )
