"""Unit tests for position-monitor standby/monitoring lifecycle."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.event_bus import EventType
from src.services.position_monitor_service import (
    MonitorState,
    PositionMonitorConfig,
    PositionMonitorService,
)
from tests.unit.trading_service_helpers import make_mock_event_bus_service


def _make_monitor(
    *,
    enabled: bool = True,
    has_open: bool = False,
    symbols: list[str] | None = None,
) -> tuple[PositionMonitorService, MagicMock]:
    position_manager = MagicMock()
    position_manager.has_active_positions = AsyncMock(return_value=has_open)
    position_manager.get_active_symbols = AsyncMock(return_value=symbols or [])
    position_manager.get_all_active_positions = AsyncMock(return_value=[])

    monitor = PositionMonitorService(
        config=PositionMonitorConfig(enabled=enabled),
        position_manager=position_manager,
        event_bus_service=make_mock_event_bus_service(),
    )
    return monitor, position_manager


@pytest.mark.asyncio
async def test_on_start_registers_position_lifecycle_listeners() -> None:
    monitor, _ = _make_monitor()

    await monitor.on_start()

    event_types = {
        call.args[1] for call in monitor._event_bus_service.add_listener.call_args_list
    }
    assert EventType.POSITION_OPENED in event_types
    assert EventType.POSITION_CLOSED in event_types
    assert monitor.state == MonitorState.RUNNING_STANDBY


@pytest.mark.asyncio
async def test_refresh_enters_monitoring_when_positions_exist() -> None:
    monitor, _ = _make_monitor(has_open=True, symbols=["BTCUSDT", "ETHUSDT"])
    monitor._begin_monitoring = AsyncMock()  # type: ignore[method-assign]

    await monitor.refresh_from_open_positions()

    monitor._begin_monitoring.assert_awaited_once_with(["BTCUSDT", "ETHUSDT"])


@pytest.mark.asyncio
async def test_refresh_leaves_monitoring_when_no_positions() -> None:
    monitor, _ = _make_monitor()
    monitor._mark_running_monitoring()
    monitor._market_tick_listener = MagicMock()
    monitor._end_monitoring = AsyncMock()  # type: ignore[method-assign]

    await monitor.refresh_from_open_positions()

    monitor._end_monitoring.assert_awaited_once()


@pytest.mark.asyncio
async def test_refresh_syncs_symbols_without_reentering_monitoring() -> None:
    monitor, _ = _make_monitor(has_open=True, symbols=["SOLUSDT"])
    monitor._mark_running_monitoring()
    monitor.sync_symbols = MagicMock()
    monitor.prune_stale_position_state = AsyncMock()

    await monitor.refresh_from_open_positions()

    monitor.sync_symbols.assert_called_once_with(["SOLUSDT"])
    monitor.prune_stale_position_state.assert_awaited_once()


@pytest.mark.asyncio
async def test_refresh_noop_when_disabled() -> None:
    monitor, position_manager = _make_monitor(enabled=False)

    await monitor.refresh_from_open_positions()

    position_manager.has_active_positions.assert_not_called()


@pytest.mark.asyncio
async def test_position_opened_event_triggers_refresh() -> None:
    monitor, _ = _make_monitor()
    monitor.refresh_from_open_positions = AsyncMock()  # type: ignore[method-assign]

    await monitor._on_position_lifecycle_event({"data": "{}"})

    monitor.refresh_from_open_positions.assert_awaited_once()


@pytest.mark.asyncio
async def test_begin_monitoring_publishes_open_position_symbols() -> None:
    monitor, position_manager = _make_monitor(
        has_open=True, symbols=["BTCUSDT", "ETHUSDT"]
    )

    await monitor._begin_monitoring(["BTCUSDT", "ETHUSDT"])

    monitor._event_bus_service.publish.assert_awaited()
    publish_calls = [
        call
        for call in monitor._event_bus_service.publish.await_args_list
        if call.args[0] == EventType.MARKET_SYMBOLS_UPDATED
    ]
    assert publish_calls
    _, payload = publish_calls[-1].args
    assert '"source": "position_monitor"' in payload["data"]
    assert "BTCUSDT" in payload["data"]
    assert "ETHUSDT" in payload["data"]


@pytest.mark.asyncio
async def test_publish_market_symbols_fetches_open_positions_when_unspecified() -> None:
    monitor, position_manager = _make_monitor(
        has_open=True, symbols=["SOLUSDT"]
    )

    await monitor._publish_market_symbols()

    position_manager.get_active_symbols.assert_awaited_once()
    publish_calls = [
        call
        for call in monitor._event_bus_service.publish.await_args_list
        if call.args[0] == EventType.MARKET_SYMBOLS_UPDATED
    ]
    assert publish_calls
    _, payload = publish_calls[-1].args
    assert "SOLUSDT" in payload["data"]


@pytest.mark.asyncio
async def test_refresh_publishes_empty_symbols_when_no_positions() -> None:
    monitor, _ = _make_monitor(has_open=False)

    await monitor.refresh_from_open_positions()

    publish_calls = [
        call
        for call in monitor._event_bus_service.publish.await_args_list
        if call.args[0] == EventType.MARKET_SYMBOLS_UPDATED
    ]
    assert publish_calls
    _, payload = publish_calls[-1].args
    assert '"symbols": []' in payload["data"]


@pytest.mark.asyncio
async def test_begin_monitoring_registers_market_tick_listener() -> None:
    monitor, _ = _make_monitor()

    await monitor._begin_monitoring(["BTCUSDT"])

    assert monitor.state == MonitorState.RUNNING_MONITORING
    event_types = {
        call.args[1] for call in monitor._event_bus_service.add_listener.call_args_list
    }
    assert EventType.MARKET_TICK in event_types


@pytest.mark.asyncio
async def test_end_monitoring_returns_to_standby() -> None:
    monitor, _ = _make_monitor()
    await monitor._begin_monitoring(["BTCUSDT"])

    await monitor._end_monitoring()

    assert monitor.state == MonitorState.RUNNING_STANDBY
    assert monitor._market_tick_listener is None
