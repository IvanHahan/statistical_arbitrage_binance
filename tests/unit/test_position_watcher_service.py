"""Unit tests for :class:`PositionWatcherService`."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.event_bus import EventType
from src.services.position_watcher_service import PositionWatcherService
from src.services.risk_manager_service import RiskManagerConfig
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

    risk_manager = MagicMock()
    risk_manager.config = RiskManagerConfig(enabled=enabled)
    risk_manager.is_running = risk_running
    risk_manager.start = AsyncMock()
    risk_manager.stop = AsyncMock()
    risk_manager.sync_symbols = MagicMock()
    risk_manager.prune_stale_position_state = AsyncMock()
    risk_manager.symbols = set(symbols or [])

    event_bus = make_mock_event_bus_service()
    watcher = PositionWatcherService(
        position_manager=position_manager,
        risk_manager_service=risk_manager,
        event_bus_service=event_bus,
    )
    return watcher, risk_manager, position_manager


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
async def test_refresh_starts_risk_manager_when_positions_exist() -> None:
    watcher, risk_manager, _ = _make_watcher(
        has_open=True,
        symbols=["BTCUSDT", "ETHUSDT"],
    )

    await watcher.refresh_risk_manager()

    risk_manager.start.assert_awaited_once()
    risk_manager.sync_symbols.assert_called_once_with(["BTCUSDT", "ETHUSDT"])
    risk_manager.prune_stale_position_state.assert_awaited_once()


@pytest.mark.asyncio
async def test_refresh_stops_risk_manager_when_no_positions() -> None:
    watcher, risk_manager, _ = _make_watcher(risk_running=True)

    await watcher.refresh_risk_manager()

    risk_manager.stop.assert_awaited_once()
    risk_manager.start.assert_not_called()


@pytest.mark.asyncio
async def test_refresh_syncs_symbols_without_restart_when_already_running() -> None:
    watcher, risk_manager, _ = _make_watcher(
        has_open=True,
        symbols=["SOLUSDT"],
        risk_running=True,
    )

    await watcher.refresh_risk_manager()

    risk_manager.start.assert_not_called()
    risk_manager.sync_symbols.assert_called_once_with(["SOLUSDT"])


@pytest.mark.asyncio
async def test_refresh_noop_when_risk_manager_disabled() -> None:
    watcher, risk_manager, position_manager = _make_watcher(enabled=False)

    await watcher.refresh_risk_manager()

    position_manager.has_active_positions.assert_not_called()
    risk_manager.start.assert_not_called()
    risk_manager.stop.assert_not_called()


@pytest.mark.asyncio
async def test_position_opened_event_triggers_refresh() -> None:
    watcher, _, _ = _make_watcher()
    watcher.refresh_risk_manager = AsyncMock()  # type: ignore[method-assign]

    await watcher._on_position_lifecycle_event({"data": "{}"})

    watcher.refresh_risk_manager.assert_awaited_once()
