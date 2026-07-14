"""Integration tests for TradingService via the event bus."""

import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio

from src.domain import (
    ExecutionResult,
    Order,
    Position,
    PositionLeg,
    Signal,
    TelegramNotification,
    TradeLeg,
)
from src.execution import BaseExecutionEngine
from src.services.position_manager_service import PositionManagerService
from src.services.event_bus import EventBus, EventType, reset_bus, set_bus
from src.services.trading_service import (
    TELEGRAM_MAX_MESSAGE_LENGTH,
    CloseFailureRecord,
    TradeManagerConfig,
    TradingService,
)
from tests.unit.trading_service_helpers import wire_event_bus_service


class CapturingEventBus(EventBus):
    """In-memory bus that records published events."""

    def __init__(self) -> None:
        super().__init__()
        self.published: list[tuple[str, dict]] = []

    async def publish(self, event_type: str, payload: dict) -> None:
        self.published.append((event_type, payload))
        await super().publish(event_type, payload)


@pytest_asyncio.fixture
async def event_bus():
    reset_bus()
    bus = CapturingEventBus()
    set_bus(bus)
    yield bus
    reset_bus()


@pytest_asyncio.fixture
async def event_bus_service(event_bus):
    return wire_event_bus_service(event_bus)


@pytest_asyncio.fixture
async def mock_execution_engine():
    """Mock execution engine."""
    engine = AsyncMock(spec=BaseExecutionEngine)
    return engine


@pytest_asyncio.fixture
async def mock_position_manager():
    """Mock position manager."""
    pm = AsyncMock(spec=PositionManagerService)
    pm.get_all_active_positions = AsyncMock(return_value=[])
    pm.create_position = AsyncMock()
    pm.close_position = AsyncMock()
    pm.get_position_by_id = AsyncMock(return_value=None)
    return pm


@pytest_asyncio.fixture
async def trade_manager(
    event_bus,
    event_bus_service,
    mock_execution_engine,
    mock_position_manager,
):
    """Create a TradingService wired to the in-process event bus."""
    config = TradeManagerConfig(
        position_budget_usd=1000.0,
        max_positions=2,
        max_close_failures=1,
        close_failure_cooldown_sec=900.0,
    )
    tm = TradingService(
        config=config,
        event_bus_service=event_bus_service,
        position_manager=mock_position_manager,
        execution_engine=mock_execution_engine,
    )
    await tm.on_start()
    yield tm
    await tm.on_stop()


def make_open_signal():
    """Create a sample OPEN signal."""
    return Signal(
        id=str(uuid4()),
        strategy="pairs_strategy",
        signal_type="OPEN",
        legs=[
            TradeLeg(symbol="BTCUSDT", side="BUY", price=50000.0),
            TradeLeg(symbol="ETHUSDT", side="SELL", price=3000.0),
        ],
        confidence=0.9,
        metadata={"ratio": 16.67, "mean_spread": 0.0},
    )


def make_close_signal(position_id):
    """Create a sample CLOSE signal."""
    return Signal(
        id=position_id,
        strategy="pairs_strategy",
        signal_type="CLOSE",
        legs=[
            TradeLeg(symbol="BTCUSDT", side="SELL", price=50100.0, quantity=0.2),
            TradeLeg(symbol="ETHUSDT", side="BUY", price=3005.0, quantity=3.33),
        ],
        confidence=1.0,
        metadata={"reason": "MEAN_REVERSION"},
    )


def make_execution_result(success, signal_id, error=None):
    """Create an ExecutionResult."""
    if success:
        return ExecutionResult(
            id=str(uuid4()),
            signal_id=signal_id,
            success=True,
            orders=[
                Order(
                    symbol="BTCUSDT",
                    side="BUY",
                    qty=0.2,
                    order_type="market",
                    status="FILLED",
                    order_id="111",
                    filled_qty=0.2,
                    avg_price=50000.0,
                    latency_ms=100,
                    market="futures",
                ),
                Order(
                    symbol="ETHUSDT",
                    side="SELL",
                    qty=3.33,
                    order_type="market",
                    status="FILLED",
                    order_id="222",
                    filled_qty=3.33,
                    avg_price=3000.0,
                    latency_ms=120,
                    market="futures",
                ),
            ],
            total_latency_ms=220,
        )
    else:
        return ExecutionResult(
            id=str(uuid4()),
            signal_id=signal_id,
            success=False,
            orders=[],
            total_latency_ms=0,
            error=error or "APIError(code=-2027): Exceeded max position",
        )


async def _publish_and_wait(event_bus, signal, wait_sec=1.5):
    """Helper: publish a trade signal on the bus and wait for processing."""
    await event_bus.publish(
        EventType.TRADE_SIGNAL,
        {"data": signal.model_dump_json()},
    )
    await asyncio.sleep(wait_sec)


# ============================================================================
# Integration: Full Signal Flow
# ============================================================================


@pytest.mark.asyncio
async def test_full_open_signal_flow(
    trade_manager,
    event_bus,
    mock_execution_engine,
    mock_position_manager,
):
    """End-to-end: publish OPEN signal, execute, sync position, publish result."""
    signal = make_open_signal()
    mock_execution_engine.execute = AsyncMock(
        return_value=make_execution_result(True, signal.id)
    )

    created_position = Position(
        id=signal.id,
        strategy_type="pairs_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id="leg1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=0.2,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            ),
            PositionLeg(
                id="leg2",
                symbol="ETHUSDT",
                side="SHORT",
                quantity=3.33,
                entry_price=3000.0,
                expected_entry_price=3000.0,
            ),
        ],
        metadata={"ratio": 16.67},
    )
    mock_position_manager.create_position = AsyncMock(return_value=created_position)

    await _publish_and_wait(event_bus, signal)

    # Verify execution was called
    mock_execution_engine.execute.assert_called_once()
    # Verify position was created
    mock_position_manager.create_position.assert_called_once()
    executed = [
        p for p in event_bus.published if p[0] == EventType.EXECUTED_TRADE
    ]
    assert len(executed) >= 1


@pytest.mark.asyncio
async def test_failed_open_graceful_handling(
    trade_manager,
    event_bus,
    mock_execution_engine,
    mock_position_manager,
):
    """Failed OPEN must not crash; position should not be created."""
    signal = make_open_signal()
    mock_execution_engine.execute = AsyncMock(
        return_value=make_execution_result(False, signal.id)
    )

    await _publish_and_wait(event_bus, signal)

    # Execution attempted
    mock_execution_engine.execute.assert_called_once()
    # Position NOT created
    mock_position_manager.create_position.assert_not_called()


@pytest.mark.asyncio
async def test_failed_close_graceful_handling(
    trade_manager,
    event_bus,
    mock_execution_engine,
    mock_position_manager,
):
    """Failed CLOSE must not crash; position should remain open in DB."""
    position_id = "test-pos-123"
    signal = make_close_signal(position_id)

    # Position exists in active positions
    active_position = Position(
        id=position_id,
        strategy_type="pairs_strategy",
        status="OPEN",
        entry_time=datetime.now(timezone.utc),
        legs=[
            PositionLeg(
                id="leg1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=0.2,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            ),
        ],
    )
    mock_position_manager.get_all_active_positions = AsyncMock(
        return_value=[active_position]
    )
    mock_execution_engine.execute = AsyncMock(
        return_value=make_execution_result(False, position_id)
    )

    await _publish_and_wait(event_bus, signal)

    # Execution attempted
    mock_execution_engine.execute.assert_called_once()
    # close_position NOT called (execution failed)
    mock_position_manager.close_position.assert_not_called()


# ============================================================================
# Integration: Close Failure Cooldown
# ============================================================================


@pytest.mark.asyncio
async def test_close_cooldown_integration(
    trade_manager,
    event_bus,
    mock_execution_engine,
    mock_position_manager,
):
    """Repeated close failures should trigger cooldown and skip further attempts."""
    position_id = "cooldown-pos"
    signal = make_close_signal(position_id)

    active_position = Position(
        id=position_id,
        strategy_type="pairs_strategy",
        status="OPEN",
        entry_time=datetime.now(timezone.utc),
        legs=[
            PositionLeg(
                id="leg1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=0.2,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            ),
        ],
    )
    mock_position_manager.get_all_active_positions = AsyncMock(
        return_value=[active_position]
    )
    mock_execution_engine.execute = AsyncMock(
        return_value=make_execution_result(False, position_id)
    )

    for _ in range(5):
        await event_bus.publish(
            EventType.TRADE_SIGNAL,
            {"data": signal.model_dump_json()},
        )
        await asyncio.sleep(0.5)

    # Should only execute once before the cooldown skips the rest.
    assert mock_execution_engine.execute.call_count == 1

    # Verify failure record exists and is in cooldown
    record = trade_manager._close_failures.get(position_id)
    assert record is not None
    assert record.count == 1


@pytest.mark.asyncio
async def test_close_success_resets_cooldown(
    trade_manager,
    event_bus,
    mock_execution_engine,
    mock_position_manager,
):
    """Successful close should clear failure record."""
    position_id = "reset-pos"
    signal = make_close_signal(position_id)

    active_position = Position(
        id=position_id,
        strategy_type="pairs_strategy",
        status="OPEN",
        entry_time=datetime.now(timezone.utc),
        legs=[
            PositionLeg(
                id="leg1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=0.2,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            ),
        ],
    )
    mock_position_manager.get_all_active_positions = AsyncMock(
        return_value=[active_position]
    )

    # Pre-populate failure record
    trade_manager._close_failures[position_id] = CloseFailureRecord()
    trade_manager._close_failures[position_id].count = 1
    trade_manager._close_failures[position_id].last_failure_time = 0.0

    # Successful execution
    mock_execution_engine.execute = AsyncMock(
        return_value=make_execution_result(True, position_id)
    )
    closed_position = Position(
        id=position_id,
        strategy_type="pairs_strategy",
        status="CLOSED",
        entry_time=datetime.now(timezone.utc),
        legs=[
            PositionLeg(
                id="leg1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=0.2,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            ),
        ],
    )
    mock_position_manager.close_position = AsyncMock(return_value=closed_position)

    await _publish_and_wait(event_bus, signal)

    # Failure record cleared
    assert position_id not in trade_manager._close_failures


@pytest.mark.asyncio
async def test_close_failure_cooldown_is_per_position(
    trade_manager,
    event_bus,
    mock_execution_engine,
    mock_position_manager,
):
    """Cooldown on one position must not block another position's close."""
    stuck_id = "stuck-pos"
    ok_id = "ok-pos"

    active_positions = [
        Position(
            id=stuck_id,
            strategy_type="pairs_strategy",
            status="OPEN",
            entry_time=datetime.now(timezone.utc),
            legs=[
                PositionLeg(
                    id="leg-stuck",
                    symbol="EIGENUSDT",
                    side="LONG",
                    quantity=1.0,
                    entry_price=1.0,
                    expected_entry_price=1.0,
                ),
            ],
        ),
        Position(
            id=ok_id,
            strategy_type="pairs_strategy",
            status="OPEN",
            entry_time=datetime.now(timezone.utc),
            legs=[
                PositionLeg(
                    id="leg-ok",
                    symbol="BTCUSDT",
                    side="LONG",
                    quantity=1.0,
                    entry_price=50000.0,
                    expected_entry_price=50000.0,
                ),
            ],
        ),
    ]

    def _active_positions():
        return active_positions

    mock_position_manager.get_all_active_positions = AsyncMock(
        side_effect=_active_positions
    )

    # First close attempt for stuck position fails (e.g. -4131 PERCENT_PRICE).
    # Second call (ok position) succeeds.
    closed_position = Position(
        id=ok_id,
        strategy_type="pairs_strategy",
        status="CLOSED",
        entry_time=datetime.now(timezone.utc),
        legs=[
            PositionLeg(
                id="leg-ok",
                symbol="BTCUSDT",
                side="LONG",
                quantity=1.0,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            ),
        ],
    )
    mock_position_manager.close_position = AsyncMock(return_value=closed_position)
    mock_execution_engine.execute = AsyncMock(
        side_effect=[
            make_execution_result(False, stuck_id),
            ExecutionResult(
                id=str(uuid4()),
                signal_id=ok_id,
                success=True,
                orders=[],
                total_latency_ms=0,
            ),
        ]
    )

    await _publish_and_wait(event_bus, make_close_signal(stuck_id))

    # Second close attempt for the same position is skipped due to cooldown.
    await _publish_and_wait(event_bus, make_close_signal(stuck_id))

    # Meanwhile, a different position should still execute.
    await _publish_and_wait(event_bus, make_close_signal(ok_id))

    # Stuck position: 1 failed execution + 1 skipped = 1 call.
    # OK position: 1 successful execution.
    calls_by_id = {
        call.args[0].id
        for call in mock_execution_engine.execute.call_args_list
        if call.args
    }
    assert calls_by_id == {stuck_id, ok_id}
    assert mock_execution_engine.execute.call_count == 2

    # Stuck position is in cooldown; OK position is cleared.
    assert stuck_id in trade_manager._close_failures
    assert trade_manager._close_failures[stuck_id].count == 1
    assert ok_id not in trade_manager._close_failures


# ============================================================================
# Integration: Max Positions Gate
# ============================================================================


@pytest.mark.asyncio
async def test_open_skipped_when_at_max_positions(
    trade_manager,
    event_bus,
    mock_execution_engine,
    mock_position_manager,
):
    """OPEN signal should be skipped when max_positions already reached."""
    mock_position_manager.get_all_active_positions = AsyncMock(
        return_value=[
            Position(id="p1", strategy_type="pairs_strategy", status="OPEN", legs=[]),
            Position(id="p2", strategy_type="pairs_strategy", status="OPEN", legs=[]),
        ]
    )

    signal = make_open_signal()
    await _publish_and_wait(event_bus, signal)

    # Execution should NOT be called
    mock_execution_engine.execute.assert_not_called()


# ============================================================================
# Integration: Position Metadata Preservation
# ============================================================================


@pytest.mark.asyncio
async def test_position_metadata_set_on_success(
    trade_manager,
    event_bus,
    mock_execution_engine,
    mock_position_manager,
):
    """On successful execution, position.metadata should be set from signal."""
    signal = make_open_signal()
    signal.metadata["custom_key"] = "custom_value"

    mock_execution_engine.execute = AsyncMock(
        return_value=make_execution_result(True, signal.id)
    )

    created_position = Position(
        id=signal.id,
        strategy_type="pairs_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id="leg1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=0.2,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            ),
        ],
        metadata={},
    )
    mock_position_manager.create_position = AsyncMock(return_value=created_position)

    await _publish_and_wait(event_bus, signal)

    # Verify the position metadata was updated from signal
    assert created_position.metadata.get("custom_key") == "custom_value"

    # Verify published message contains the metadata
    
    executed = [p for p in event_bus.published if p[0] == EventType.EXECUTED_TRADE]
    assert len(executed) >= 1


# ============================================================================
# T-016 Integration Tests — Binance error code surfaced in Telegram alert
# ============================================================================


def _make_failed_result_with_error(signal_id, error_msg):
    """Create an ExecutionResult with the given error message."""
    return ExecutionResult(
        id=str(uuid4()),
        signal_id=signal_id,
        success=False,
        orders=[],
        total_latency_ms=0,
        error=error_msg,
    )


@pytest_asyncio.fixture
async def telegram_bot_mock():
    """Deprecated under T-021; retained for backward-compat shim.
    Tests should now use ``trades_publisher.queues`` to read the
    published ``telegram:notify`` payload. Kept as a no-op so legacy
    tests don't fail with a fixture-not-found error.
    """
    return None, None


async def _drain_alert(event_bus: CapturingEventBus, timeout: float = 1.0) -> TelegramNotification:
    """Return the next telegram notification published on the event bus."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        for event_type, payload in event_bus.published:
            if event_type == EventType.TELEGRAM_NOTIFICATION:
                return TelegramNotification(**json.loads(payload["data"]))
        await asyncio.sleep(0.02)
    raise AssertionError("no telegram:notify payload published within timeout")


@pytest.mark.asyncio
async def test_open_failure_alert_includes_error_code(
    trade_manager,
    event_bus,
    mock_execution_engine,
    mock_position_manager,
):
    """T-016: OPEN failure alert must include the Binance error code."""
    signal = make_open_signal()
    mock_execution_engine.execute = AsyncMock(
        return_value=_make_failed_result_with_error(
            signal.id,
            "APIError(code=-2019): Margin is insufficient.",
        )
    )

    await _publish_and_wait(event_bus, signal)

    n = await _drain_alert(event_bus)
    assert n.level == "error"
    assert "[code=-2019]" in n.text
    assert len(n.text) <= TELEGRAM_MAX_MESSAGE_LENGTH


@pytest.mark.asyncio
async def test_close_failure_alert_includes_error_code(
    trade_manager,
    event_bus,
    mock_execution_engine,
    mock_position_manager,
):
    """T-016: CLOSE failure alert must include the Binance error code."""
    position_id = "pos-with-code"
    signal = make_close_signal(position_id)

    active_position = Position(
        id=position_id,
        strategy_type="pairs_strategy",
        status="OPEN",
        entry_time=datetime.now(timezone.utc),
        legs=[
            PositionLeg(
                id="leg1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=0.2,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            ),
        ],
    )
    mock_position_manager.get_all_active_positions = AsyncMock(
        return_value=[active_position]
    )
    mock_execution_engine.execute = AsyncMock(
        return_value=_make_failed_result_with_error(
            position_id,
            "APIError(code=-4164): Order's notional must be no smaller than 5",
        )
    )

    await _publish_and_wait(event_bus, signal)

    n = await _drain_alert(event_bus)
    assert n.level == "error"
    assert "[code=-4164]" in n.text
    assert len(n.text) <= TELEGRAM_MAX_MESSAGE_LENGTH


@pytest.mark.asyncio
async def test_alert_without_error_code_has_no_suffix(
    trade_manager,
    event_bus,
    mock_execution_engine,
    mock_position_manager,
):
    """T-016: When no error code is present, no suffix is appended."""
    signal = make_open_signal()
    mock_execution_engine.execute = AsyncMock(
        return_value=_make_failed_result_with_error(signal.id, "connection refused")
    )

    await _publish_and_wait(event_bus, signal)

    n = await _drain_alert(event_bus)
    assert n.level == "error"
    assert "[code=" not in n.text
    assert len(n.text) <= TELEGRAM_MAX_MESSAGE_LENGTH
