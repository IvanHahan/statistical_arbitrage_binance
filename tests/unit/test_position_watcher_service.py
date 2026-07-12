"""Unit tests for :class:`PositionWatcherService`."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.event_bus import EventType
from src.services.position_watcher_service import PositionWatcherService
from src.services.position_monitor_service import PositionMonitorConfig
from tests.unit.trading_service_helpers import make_mock_event_bus_service


def _make_watcher(
    *,
    enabled: bool = True,
    has_open: bool = False,
    symbols: list[str] | None = None,
    risk_running: bool = False,
) -> tuple[PositionWatcherService, MagicMock, MagicMock]:
    position_manager = MagicMock()
    position_manager.has_active_positions = AsyncMock(return_value=has_open)
    position_manager.get_active_symbols = AsyncMock(return_value=symbols or [])

    position_monitor = MagicMock()
    position_monitor.config = PositionMonitorConfig(enabled=enabled)
    position_monitor.is_running = risk_running
    position_monitor.start = AsyncMock()
    position_monitor.stop = AsyncMock()
    position_monitor.sync_symbols = MagicMock()
    position_monitor.prune_stale_position_state = AsyncMock()
    position_monitor.symbols = set(symbols or [])

    event_bus = make_mock_event_bus_service()
    watcher = PositionWatcherService(
        position_manager=position_manager,
        position_monitor_service=position_monitor,
        event_bus_service=event_bus,
    )
    return watcher, position_monitor, position_manager


@pytest.mark.asyncio
async def test_on_start_registers_position_lifecycle_listeners() -> None:
    watcher, _, _ = _make_watcher()

    await watcher.on_start()

    event_types = {
        call.args[1] for call in watcher._event_bus_service.add_listener.call_args_list
    }
    assert EventType.POSITION_OPENED in event_types
    assert EventType.POSITION_CLOSED in event_types


@pytest.mark.asyncio
async def test_refresh_starts_position_monitor_when_positions_exist() -> None:
    watcher, position_monitor, _ = _make_watcher(
        has_open=True,
        symbols=["BTCUSDT", "ETHUSDT"],
    )

    await watcher.refresh_position_monitor()

    position_monitor.start.assert_awaited_once()
    position_monitor.sync_symbols.assert_called_once_with(["BTCUSDT", "ETHUSDT"])
    position_monitor.prune_stale_position_state.assert_awaited_once()


@pytest.mark.asyncio
async def test_refresh_stops_position_monitor_when_no_positions() -> None:
    watcher, position_monitor, _ = _make_watcher(risk_running=True)

    await watcher.refresh_position_monitor()

    position_monitor.stop.assert_awaited_once()
    position_monitor.start.assert_not_called()


@pytest.mark.asyncio
async def test_refresh_syncs_symbols_without_restart_when_already_running() -> None:
    watcher, position_monitor, _ = _make_watcher(
        has_open=True,
        symbols=["SOLUSDT"],
        risk_running=True,
    )

    await watcher.refresh_position_monitor()

    position_monitor.start.assert_not_called()
    position_monitor.sync_symbols.assert_called_once_with(["SOLUSDT"])


@pytest.mark.asyncio
async def test_refresh_noop_when_position_monitor_disabled() -> None:
    watcher, position_monitor, position_manager = _make_watcher(enabled=False)

    await watcher.refresh_position_monitor()

    position_manager.has_active_positions.assert_not_called()
    position_monitor.start.assert_not_called()
    position_monitor.stop.assert_not_called()


@pytest.mark.asyncio
async def test_position_opened_event_triggers_refresh() -> None:
    watcher, _, _ = _make_watcher()
    watcher.refresh_position_monitor = AsyncMock()  # type: ignore[method-assign]

    await watcher._on_position_lifecycle_event({"data": "{}"})

    watcher.refresh_position_monitor.assert_awaited_once()
