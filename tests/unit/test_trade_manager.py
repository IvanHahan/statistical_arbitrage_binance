"""Unit tests for TradeManager.

Tests cover:
- Failed execution handling (NoneType regression)
- Close failure cooldown to prevent death loops
- Signal routing and position sync
- Operator alert on open/close execution failure (published on
  the event bus as ``telegram_notification``)
- Binance error-code extraction in failure alerts (T-016)
"""

import json
import time
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio

from src.data_operations.positions import PositionCRUD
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
from src.services.event_bus import EventType
from src.services.trading_service import (
    MAX_LOCK_DURATION_SEC,
    TELEGRAM_MAX_MESSAGE_LENGTH,
    TRADE_MANAGER_STREAM,
    CloseFailureRecord,
    TradeManagerConfig,
    TradingService,
    _extract_error_code,
)
from tests.unit.conftest import CapturingEventBus
from tests.unit.trading_service_helpers import make_mock_event_bus_service


@pytest.fixture
def mock_event_bus_service():
    """Create a mock RedisEventBusService for TradingService."""
    return make_mock_event_bus_service()


@pytest.fixture
def mock_publisher(mock_event_bus_service):
    """Backward-compatible alias for tests asserting event-bus publishes."""
    return mock_event_bus_service


@pytest.fixture
def mock_bus(capturing_event_bus: CapturingEventBus) -> CapturingEventBus:
    return capturing_event_bus


@pytest.fixture
def mock_position_crud():
    """Create mock PositionCRUD for TradingService."""
    pm = AsyncMock(spec=PositionCRUD)
    pm.get_all_active_positions = AsyncMock(return_value=[])
    pm.has_active_positions = AsyncMock(return_value=False)
    pm.create = AsyncMock()
    pm.close_position = AsyncMock()
    return pm


@pytest.fixture
def mock_execution_engine():
    """Create mock execution engine."""
    engine = AsyncMock(spec=BaseExecutionEngine)
    return engine


@pytest_asyncio.fixture
async def trade_manager(
    mock_event_bus_service, mock_position_crud, mock_execution_engine
):
    """Create a TradingService with all mocks."""
    config = TradeManagerConfig(
        position_budget_usd=1000.0,
        max_positions=2,
        max_close_failures=3,
        close_failure_cooldown_sec=300.0,
    )
    return TradingService(
        config=config,
        event_bus_service=mock_event_bus_service,
        position_crud=mock_position_crud,
        execution_engine=mock_execution_engine,
    )


@pytest.fixture
def sample_open_signal():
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


@pytest.fixture
def sample_close_signal():
    """Create a sample CLOSE signal."""
    return Signal(
        id="test-position-id",
        strategy="pairs_strategy",
        signal_type="CLOSE",
        legs=[
            TradeLeg(symbol="BTCUSDT", side="SELL", price=50100.0, quantity=0.2),
            TradeLeg(symbol="ETHUSDT", side="BUY", price=3005.0, quantity=3.33),
        ],
        confidence=1.0,
        metadata={"reason": "MEAN_REVERSION"},
    )


@pytest.fixture
def filled_execution_result():
    """Create a successful execution result."""
    return ExecutionResult(
        id=str(uuid4()),
        signal_id="test-signal",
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


@pytest.fixture
def failed_execution_result():
    """Create a failed execution result."""
    return ExecutionResult(
        id=str(uuid4()),
        signal_id="test-signal",
        success=False,
        orders=[],
        total_latency_ms=0,
        error="APIError(code=-2027): Exceeded the maximum allowable position",
    )


# ============================================================================
# Test: NoneType Regression Fix
# ============================================================================


@pytest.mark.asyncio
async def test_failed_open_does_not_crash(
    trade_manager, sample_open_signal, failed_execution_result, mock_execution_engine
):
    """Failed OPEN execution must not crash with 'NoneType has no attribute...'."""
    mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

    # Should not raise AttributeError
    await trade_manager.on_trade_signal(sample_open_signal)

    mock_execution_engine.execute.assert_called_once()


@pytest.mark.asyncio
async def test_failed_close_does_not_crash(
    trade_manager,
    sample_close_signal,
    failed_execution_result,
    mock_execution_engine,
    mock_position_crud,
):
    """Failed CLOSE execution must not crash with 'NoneType has no attribute...'."""
    # Position exists in active positions
    mock_position_crud.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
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
            )
        ]
    )
    mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

    # Should not raise AttributeError
    await trade_manager.on_trade_signal(sample_close_signal)

    mock_execution_engine.execute.assert_called_once()


@pytest.mark.asyncio
async def test_successful_open_publishes_executed_trade_event(
    trade_manager,
    sample_open_signal,
    filled_execution_result,
    mock_execution_engine,
    mock_position_crud,
    mock_bus,
):
    """Successful OPEN should publish position as an executed_trade event."""
    mock_execution_engine.execute = AsyncMock(return_value=filled_execution_result)

    created_position = Position(
        id=sample_open_signal.id,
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
    mock_position_crud.create = AsyncMock(return_value=created_position)

    await trade_manager.on_trade_signal(sample_open_signal)

    # sync_position publishes to positions:opened, then on_trade_signal
    # publishes executed_trade on the event bus
    trade_calls = [
        c
        for c in trade_manager._event_bus_service.publish.await_args_list
        if c.args[0] == EventType.EXECUTED_TRADE
    ]
    assert len(trade_calls) == 1


# ============================================================================
# Test: Close Failure Cooldown
# ============================================================================


@pytest.mark.asyncio
async def test_close_failure_tracked(
    trade_manager,
    sample_close_signal,
    failed_execution_result,
    mock_execution_engine,
    mock_position_crud,
):
    """Failed close should increment failure count."""
    mock_position_crud.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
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
            )
        ]
    )
    mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

    await trade_manager.on_trade_signal(sample_close_signal)

    record = trade_manager._close_failures.get("test-position-id")
    assert record is not None
    assert record.count == 1
    assert record.last_failure_time > 0


@pytest.mark.asyncio
async def test_close_success_clears_failure_record(
    trade_manager,
    sample_close_signal,
    filled_execution_result,
    mock_execution_engine,
    mock_position_crud,
):
    """Successful close should clear failure record."""
    # Pre-populate a failure record
    trade_manager._close_failures["test-position-id"] = CloseFailureRecord()
    trade_manager._close_failures["test-position-id"].count = 2
    trade_manager._close_failures["test-position-id"].last_failure_time = 0.0

    mock_position_crud.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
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
            )
        ]
    )
    mock_execution_engine.execute = AsyncMock(return_value=filled_execution_result)
    closed_position = Position(
        id="test-position-id",
        strategy_type="pairs_strategy",
        status="CLOSED",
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
    mock_position_crud.close_position = AsyncMock(return_value=closed_position)

    await trade_manager.on_trade_signal(sample_close_signal)

    assert "test-position-id" not in trade_manager._close_failures


@pytest.mark.asyncio
async def test_close_cooldown_blocks_repeated_attempts(
    trade_manager,
    sample_close_signal,
    failed_execution_result,
    mock_execution_engine,
    mock_position_crud,
):
    """After max_close_failures, subsequent close signals should be skipped."""
    mock_position_crud.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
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
            )
        ]
    )
    mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

    # First 3 attempts should execute
    for _ in range(3):
        await trade_manager.on_trade_signal(sample_close_signal)

    assert trade_manager._close_failures["test-position-id"].count == 3
    assert mock_execution_engine.execute.call_count == 3

    # 4th attempt should be skipped due to cooldown
    await trade_manager.on_trade_signal(sample_close_signal)

    # execute should NOT be called again
    assert mock_execution_engine.execute.call_count == 3


@pytest.mark.asyncio
async def test_close_cooldown_allows_after_timeout(
    trade_manager,
    sample_close_signal,
    failed_execution_result,
    mock_execution_engine,
    mock_position_crud,
):
    """After cooldown expires, close attempts should be allowed again."""
    mock_position_crud.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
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
            )
        ]
    )
    mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

    # Pre-populate an old failure record past cooldown
    import time

    trade_manager._close_failures["test-position-id"] = CloseFailureRecord()
    trade_manager._close_failures["test-position-id"].count = 5
    trade_manager._close_failures["test-position-id"].last_failure_time = (
        time.time() - trade_manager.config.close_failure_cooldown_sec - 1
    )

    # Should allow execution because cooldown has expired
    await trade_manager.on_trade_signal(sample_close_signal)

    assert mock_execution_engine.execute.call_count == 1
    # Count resets/increments from the new attempt
    assert trade_manager._close_failures["test-position-id"].count == 6


# ============================================================================
# Test: Position Budget Assignment
# ============================================================================


@pytest.mark.asyncio
async def test_execute_sets_position_budget(
    trade_manager, sample_open_signal, mock_execution_engine
):
    """Execute should set position_budget_usd in signal metadata."""
    mock_execution_engine.execute = AsyncMock(
        return_value=ExecutionResult(
            id=str(uuid4()),
            signal_id=sample_open_signal.id,
            success=True,
            orders=[],
            total_latency_ms=0,
        )
    )

    await trade_manager.execute(sample_open_signal)

    assert sample_open_signal.metadata["position_budget_usd"] == 1000.0


@pytest.mark.asyncio
async def test_execute_close_does_not_inject_default_budget(
    trade_manager, sample_close_signal, mock_execution_engine
):
    """FORCE_CLOSE/CLOSE must not stamp trade_manager budget into metadata.

    Regression: agent opens at $2000, stop-loss close injected $300 and
    overwrote the open-time budget in persisted metadata / Telegram.
    """
    sample_close_signal.signal_type = "FORCE_CLOSE"
    sample_close_signal.metadata = {
        "reason": "STOP_LOSS_HIT",
        "triggered_by": "position_monitor",
    }
    mock_execution_engine.execute = AsyncMock(
        return_value=ExecutionResult(
            id=str(uuid4()),
            signal_id=sample_close_signal.id,
            success=True,
            orders=[],
            total_latency_ms=0,
        )
    )

    await trade_manager.execute(sample_close_signal)

    assert "position_budget_usd" not in sample_close_signal.metadata


@pytest.mark.asyncio
async def test_close_preserves_open_time_budget_in_persisted_metadata(
    trade_manager,
    sample_close_signal,
    mock_execution_engine,
    mock_position_crud,
):
    """Close merge must keep open-time position_budget_usd."""
    open_budget = 2000.0
    existing = Position(
        id=sample_close_signal.id,
        strategy_type="agent_crypto",
        status="OPEN",
        legs=[
            PositionLeg(
                id="leg1",
                symbol="ARBUSDT",
                side="SHORT",
                quantity=1000.0,
                entry_price=0.5,
                expected_entry_price=0.5,
                current_price=0.5,
            )
        ],
        metadata={"position_budget_usd": open_budget, "source": "tradingagents"},
    )
    mock_position_crud.get_all_active_positions = AsyncMock(return_value=[existing])

    closed = existing.model_copy(deep=True)
    closed.status = "CLOSED"
    closed.metadata = {
        "position_budget_usd": open_budget,
        "source": "tradingagents",
        "reason": "STOP_LOSS_HIT",
    }

    async def _close_position(**kwargs):
        # Simulate PositionCRUD merge: open metadata + close patch
        meta = dict(existing.metadata)
        meta.update(kwargs.get("metadata") or {})
        closed.metadata = meta
        return closed

    mock_position_crud.close_position = AsyncMock(side_effect=_close_position)
    mock_position_crud.update_pnl = AsyncMock()
    mock_position_crud.cleanup_pnl = AsyncMock()

    sample_close_signal.signal_type = "FORCE_CLOSE"
    # Poison the signal the way the old bug did: default budget on close
    sample_close_signal.metadata = {
        "reason": "STOP_LOSS_HIT",
        "triggered_by": "position_monitor",
        "position_budget_usd": 300.0,
    }
    mock_execution_engine.execute = AsyncMock(
        return_value=ExecutionResult(
            id=str(uuid4()),
            signal_id=sample_close_signal.id,
            success=True,
            orders=[
                Order(
                    symbol="ARBUSDT",
                    side="BUY",
                    qty=1000.0,
                    order_type="market",
                    client_order_id="leg1",
                    status="FILLED",
                    filled_qty=1000.0,
                    avg_price=0.503,
                    market="futures",
                )
            ],
            total_latency_ms=10,
        )
    )

    await trade_manager.on_trade_signal(sample_close_signal)

    call_kwargs = mock_position_crud.close_position.await_args.kwargs
    assert "position_budget_usd" not in (call_kwargs.get("metadata") or {})
    assert closed.metadata["position_budget_usd"] == open_budget
    assert closed.metadata["reason"] == "STOP_LOSS_HIT"


@pytest.mark.asyncio
async def test_execute_sets_leg_quantities(
    trade_manager, sample_open_signal, mock_execution_engine
):
    """Execute should calculate and set leg quantities from budget."""
    mock_execution_engine.execute = AsyncMock(
        return_value=ExecutionResult(
            id=str(uuid4()),
            signal_id=sample_open_signal.id,
            success=True,
            orders=[],
            total_latency_ms=0,
        )
    )

    await trade_manager.execute(sample_open_signal)

    # 2 legs, $1000 budget = $500 per leg
    # BTC: $500 / $50000 = 0.01
    assert sample_open_signal.legs[0].quantity == pytest.approx(0.01, abs=1e-6)
    # ETH: $500 / $3000 = 0.1667
    assert sample_open_signal.legs[1].quantity == pytest.approx(0.1667, abs=1e-4)


# ============================================================================
# Test: OPEN Position Limit
# ============================================================================


@pytest.mark.asyncio
async def test_open_skipped_when_max_positions_reached(
    trade_manager,
    sample_open_signal,
    mock_position_crud,
    mock_execution_engine,
):
    """OPEN signal should be skipped when max_positions is reached."""
    mock_position_crud.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="pos-1", strategy_type="pairs_strategy", status="OPEN", legs=[]
            ),
            Position(
                id="pos-2", strategy_type="pairs_strategy", status="OPEN", legs=[]
            ),
        ]
    )

    await trade_manager.on_trade_signal(sample_open_signal)

    mock_execution_engine.execute.assert_not_called()


# ============================================================================
# Test: Operator alert on execution failure (T-021 migration)
# ============================================================================


def _alert_calls(bus: CapturingEventBus) -> list:
    """All event-bus ``publish`` calls for ``telegram_notification``."""
    return [
        (event_type, payload)
        for event_type, payload in bus.published
        if event_type == EventType.TELEGRAM_NOTIFICATION
    ]


@pytest.mark.asyncio
async def test_failed_open_publishes_alert_on_telegram_notify(
    trade_manager,
    sample_open_signal,
    failed_execution_result,
    mock_execution_engine,
    mock_bus,
):
    mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

    await trade_manager.on_trade_signal(sample_open_signal)

    calls = _alert_calls(mock_bus)
    assert len(calls) == 1
    n = TelegramNotification(**json.loads(calls[0][1]["data"]))
    assert n.level == "error"
    body = n.text
    assert "Position Open Failed" in body
    assert sample_open_signal.strategy in body
    assert "BTCUSDT" in body
    assert "ETHUSDT" in body
    assert sample_open_signal.id in body
    assert "APIError" in body


@pytest.mark.asyncio
async def test_failed_close_publishes_alert_on_telegram_notify(
    trade_manager,
    sample_close_signal,
    failed_execution_result,
    mock_execution_engine,
    mock_position_crud,
    mock_bus,
):
    """Failed CLOSE execution must publish a Telegram alert (ADR-007)."""
    mock_position_crud.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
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
            )
        ]
    )
    mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

    await trade_manager.on_trade_signal(sample_close_signal)

    calls = _alert_calls(mock_bus)
    assert len(calls) == 1
    n = TelegramNotification(**json.loads(calls[0][1]["data"]))
    assert n.level == "error"
    body = n.text
    assert "Position Close Failed" in body
    assert "test-position-id" in body
    # failure #1/3 should appear in the message
    assert "Failure #1/3" in body


@pytest.mark.asyncio
async def test_successful_execution_does_not_publish_alert(
    trade_manager,
    sample_open_signal,
    filled_execution_result,
    mock_execution_engine,
    mock_position_crud,
    mock_bus,
):
    """Successful execution must NOT publish a Telegram alert."""
    mock_execution_engine.execute = AsyncMock(return_value=filled_execution_result)
    mock_position_crud.create = AsyncMock(
        return_value=Position(
            id=sample_open_signal.id,
            strategy_type="pairs_strategy",
            status="OPEN",
            legs=[],
            metadata={},
        )
    )

    await trade_manager.on_trade_signal(sample_open_signal)

    assert _alert_calls(mock_bus) == []  # no alert calls


@pytest.mark.asyncio
async def test_cooldown_skipped_signal_does_not_publish_alert(
    trade_manager,
    sample_close_signal,
    failed_execution_result,
    mock_execution_engine,
    mock_position_crud,
    mock_bus,
):
    """Signals skipped by close cooldown must NOT publish (no execution)."""
    mock_position_crud.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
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
                    )
                ],
            )
        ]
    )
    mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

    # Drive 3 failures to enter cooldown
    for _ in range(3):
        await trade_manager.on_trade_signal(sample_close_signal)
    assert len(_alert_calls(mock_bus)) == 3

    # 4th attempt should be skipped (cooldown), no notification
    await trade_manager.on_trade_signal(sample_close_signal)
    assert len(_alert_calls(mock_bus)) == 3


@pytest.mark.asyncio
async def test_alert_publish_failure_does_not_crash_trade_manager(
    trade_manager,
    sample_open_signal,
    failed_execution_result,
    mock_execution_engine,
    mock_bus,
):
    """A failure in event-bus publish must not break the trade loop.

    ``on_trade_signal`` already wraps its body in a top-level
    ``try/except Exception`` (so the consumer doesn't see crashes on
    bus-down). The test asserts the loop survives and the publish
    was attempted. The T-018 binding decision (cooldown credit on
    transport failure) is enforced in PositionReconcilerJob, not
    TradeManager.
    """
    mock_bus.publish = AsyncMock(side_effect=RuntimeError("bus down"))  # type: ignore[method-assign]
    mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

    # Must not raise
    await trade_manager.on_trade_signal(sample_open_signal)

    mock_execution_engine.execute.assert_called_once()


# ============================================================================
# Test: T-016 — Binance error code surfaced in Telegram alert
# ============================================================================


class TestExtractErrorCode:
    """Unit tests for the `_extract_error_code` helper."""

    def test_extracts_code_from_apierror_wrapped_message(self):
        """APIError(code=-NNNN) string should yield the bare numeric code."""
        error = (
            "futures_create_order failed after 3 attempts: "
            "APIError(code=-2019): Margin is insufficient."
        )
        assert _extract_error_code(error) == "-2019"

    def test_extracts_code_from_apierror_short_form(self):
        """Short APIError(code=-NNNN) form should also match."""
        error = "APIError(code=-4164): Order's notional must be no smaller " "than 5..."
        assert _extract_error_code(error) == "-4164"

    def test_extracts_code_from_per_symbol_cap(self):
        """The -2027 per-symbol cap code should be matched."""
        error = "APIError(code=-2027): Exceeded the maximum allowable position"
        assert _extract_error_code(error) == "-2027"

    def test_extracts_bare_negative_numeric_string(self):
        """A bare ``-NNNN`` string should be parsed as the code itself."""
        assert _extract_error_code("-2019") == "-2019"

    def test_extracts_bare_positive_numeric_string(self):
        """A bare positive numeric string is also a valid code."""
        assert _extract_error_code("200") == "200"

    def test_returns_none_for_empty_string(self):
        """Empty string should return None (no crash)."""
        assert _extract_error_code("") is None

    def test_returns_none_for_none(self):
        """None input should return None (no crash)."""
        assert _extract_error_code(None) is None

    def test_returns_none_when_no_code_present(self):
        """Free-text error with no `code=` token returns None."""
        assert _extract_error_code("connection refused") is None

    def test_first_code_wins_when_multiple_present(self):
        """If multiple `code=` tokens appear, the first one is returned."""
        error = "wrapped: APIError(code=-2019): retry failed code=-1111"
        assert _extract_error_code(error) == "-2019"


class TestNotifyExecutionFailureErrorCode:
    """Snapshot tests for the Telegram alert body emitted by
    `_notify_execution_failure`, covering the three documented Binance codes
    (`-2019`, `-4164`, `-2027`) and the no-code regression path.

    T-021 migration: the body is captured from the
    ``telegram:notify`` stream publish call (not a mocked
    ``trading_bot.bot.send_message``).
    """

    @staticmethod
    def _build_signal(signal_id: str = "snapshot-signal") -> Signal:
        return Signal(
            id=signal_id,
            strategy="pairs_strategy",
            signal_type="OPEN",
            legs=[
                TradeLeg(symbol="CHRUSDT", side="BUY", price=0.02),
                TradeLeg(symbol="ONEUSDT", side="SELL", price=0.0018),
            ],
            confidence=0.9,
            metadata={},
        )

    @staticmethod
    def _failed_result(error: str) -> ExecutionResult:
        return ExecutionResult(
            id=str(uuid4()),
            signal_id="snapshot-signal",
            success=False,
            orders=[],
            total_latency_ms=0,
            error=error,
        )

    @pytest.mark.asyncio
    async def test_alert_body_for_code_minus_2019(self, trade_manager, mock_bus):
        """Insufficient-margin failure (-2019) appends `[code=-2019]`."""
        signal = self._build_signal()
        result = self._failed_result(
            "futures_create_order failed after 3 attempts: "
            "APIError(code=-2019): Margin is insufficient."
        )

        await trade_manager._notify_execution_failure(signal, result)

        expected = (
            "❌ Position Open Failed\n\n"
            "Strategy: pairs_strategy\n"
            "Symbols (2): CHRUSDT, ONEUSDT\n"
            "Signal ID: snapshot-signal\n"
            "Error: futures_create_order failed after 3 attempts: "
            "APIError(code=-2019): Margin is insufficient."
            " [code=-2019]"
        )
        calls = _alert_calls(mock_bus)
        assert len(calls) == 1
        n = TelegramNotification(**json.loads(calls[0][1]["data"]))
        assert n.level == "error"
        body = n.text
        assert body == expected
        assert len(body) <= TELEGRAM_MAX_MESSAGE_LENGTH

    @pytest.mark.asyncio
    async def test_alert_body_for_code_minus_4164(self, trade_manager, mock_bus):
        """Min-notional failure (-4164) appends `[code=-4164]` suffix."""
        signal = self._build_signal()
        result = self._failed_result(
            "APIError(code=-4164): Order's notional must be no smaller than 5"
            " (unless you choose reduce only)."
        )

        await trade_manager._notify_execution_failure(signal, result)

        expected = (
            "❌ Position Open Failed\n\n"
            "Strategy: pairs_strategy\n"
            "Symbols (2): CHRUSDT, ONEUSDT\n"
            "Signal ID: snapshot-signal\n"
            "Error: APIError(code=-4164): Order's notional must be no smaller "
            "than 5 (unless you choose reduce only)."
            " [code=-4164]"
        )
        calls = _alert_calls(mock_bus)
        assert len(calls) == 1
        n = TelegramNotification(**json.loads(calls[0][1]["data"]))
        assert n.level == "error"
        body = n.text
        assert body == expected
        assert len(body) <= TELEGRAM_MAX_MESSAGE_LENGTH

    @pytest.mark.asyncio
    async def test_alert_body_for_code_minus_2027(self, trade_manager, mock_bus):
        """Per-symbol cap failure (-2027) appends `[code=-2027]` suffix."""
        signal = self._build_signal()
        result = self._failed_result(
            "APIError(code=-2027): Exceeded the maximum allowable position"
            " at current leverage."
        )

        await trade_manager._notify_execution_failure(signal, result)

        expected = (
            "❌ Position Open Failed\n\n"
            "Strategy: pairs_strategy\n"
            "Symbols (2): CHRUSDT, ONEUSDT\n"
            "Signal ID: snapshot-signal\n"
            "Error: APIError(code=-2027): Exceeded the maximum allowable "
            "position at current leverage."
            " [code=-2027]"
        )
        calls = _alert_calls(mock_bus)
        assert len(calls) == 1
        n = TelegramNotification(**json.loads(calls[0][1]["data"]))
        assert n.level == "error"
        body = n.text
        assert body == expected
        assert len(body) <= TELEGRAM_MAX_MESSAGE_LENGTH

    @pytest.mark.asyncio
    async def test_alert_body_without_code_is_unchanged(self, trade_manager, mock_bus):
        """Regression guard: when no `code=` token is present, no suffix is
        appended and the message keeps its original shape."""
        signal = self._build_signal()
        result = self._failed_result("connection refused")

        await trade_manager._notify_execution_failure(signal, result)

        expected = (
            "❌ Position Open Failed\n\n"
            "Strategy: pairs_strategy\n"
            "Symbols (2): CHRUSDT, ONEUSDT\n"
            "Signal ID: snapshot-signal\n"
            "Error: connection refused"
        )
        calls = _alert_calls(mock_bus)
        assert len(calls) == 1
        n = TelegramNotification(**json.loads(calls[0][1]["data"]))
        assert n.level == "error"
        body = n.text
        assert body == expected
        assert "[code=" not in body
        assert len(body) <= TELEGRAM_MAX_MESSAGE_LENGTH

    @pytest.mark.asyncio
    async def test_alert_body_truncated_when_error_exceeds_telegram_limit(
        self, trade_manager, mock_bus
    ):
        """A pathological multi-kilobyte error must be truncated to the
        Telegram limit before publishing. Defensive: should never trigger
        for real Binance errors but guarantees we never publish an
        oversize message."""
        signal = self._build_signal()
        # Build an error body that on its own exceeds 4096 chars
        result = self._failed_result("X" * (TELEGRAM_MAX_MESSAGE_LENGTH + 500))

        await trade_manager._notify_execution_failure(signal, result)

        calls = _alert_calls(mock_bus)
        assert len(calls) == 1
        n = TelegramNotification(**json.loads(calls[0][1]["data"]))
        body = n.text
        assert len(body) <= TELEGRAM_MAX_MESSAGE_LENGTH
        assert body.endswith("…")  # truncation marker

    @pytest.mark.asyncio
    async def test_close_failure_alert_appends_code_before_failure_count(
        self,
        trade_manager,
        sample_close_signal,
        failed_execution_result,
        mock_execution_engine,
        mock_position_crud,
        mock_bus,
    ):
        """For a CLOSE failure with an APIError code and a tracked failure
        record, the alert must include both `[code=-NNNN]` (on the Error
        line) and `Failure #X/Y` (on its own line below)."""
        mock_position_crud.get_all_active_positions = AsyncMock(
            return_value=[
                Position(
                    id="test-position-id",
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
                )
            ]
        )
        mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

        await trade_manager.on_trade_signal(sample_close_signal)

        calls = _alert_calls(mock_bus)
        assert len(calls) == 1
        n = TelegramNotification(**json.loads(calls[0][1]["data"]))
        body = n.text
        assert "[code=-2027]" in body
        assert "Failure #1/3" in body
        assert body.index("[code=-2027]") < body.index("Failure #1/3")
        assert len(body) <= TELEGRAM_MAX_MESSAGE_LENGTH


class TestOpenFailureUntradeableEvent:
    """Failed OPEN execution must publish symbols:untradeable with failed symbols only."""  # noqa: E501

    @pytest.mark.asyncio
    async def test_failed_open_publishes_untradeable_event(
        self, trade_manager, sample_open_signal, mock_execution_engine, mock_publisher
    ):
        """When OPEN fails, symbols:untradeable is published with failed_symbols."""
        from src.services.trading_service import SYMBOLS_UNTRADEABLE_STREAM

        failed_result = ExecutionResult(
            id=str(uuid4()),
            signal_id=sample_open_signal.id,
            success=False,
            orders=[],
            total_latency_ms=0,
            error="APIError(code=-2019): Margin is insufficient",
            failed_symbols=["GALAUSDT"],
        )
        mock_execution_engine.execute = AsyncMock(return_value=failed_result)

        await trade_manager.on_trade_signal(sample_open_signal)

        untradeable_calls = [
            c
            for c in mock_publisher.publish.await_args_list
            if c.args[0] == SYMBOLS_UNTRADEABLE_STREAM
        ]
        assert len(untradeable_calls) == 1
        payload = untradeable_calls[0].args[1]
        assert payload["symbols"] == ["GALAUSDT"]

    @pytest.mark.asyncio
    async def test_failed_open_fallbacks_to_all_leg_symbols_when_failed_symbols_missing(
        self, trade_manager, sample_open_signal, mock_execution_engine, mock_publisher
    ):
        """Backward-compat: if failed_symbols is None, use all leg symbols."""
        from src.services.trading_service import SYMBOLS_UNTRADEABLE_STREAM

        failed_result = ExecutionResult(
            id=str(uuid4()),
            signal_id=sample_open_signal.id,
            success=False,
            orders=[],
            total_latency_ms=0,
            error="APIError(code=-2019): Margin is insufficient",
            failed_symbols=None,
        )
        mock_execution_engine.execute = AsyncMock(return_value=failed_result)

        await trade_manager.on_trade_signal(sample_open_signal)

        untradeable_calls = [
            c
            for c in mock_publisher.publish.await_args_list
            if c.args[0] == SYMBOLS_UNTRADEABLE_STREAM
        ]
        assert len(untradeable_calls) == 1
        payload = untradeable_calls[0].args[1]
        assert set(payload["symbols"]) == {"BTCUSDT", "ETHUSDT"}

    @pytest.mark.asyncio
    async def test_successful_open_does_not_publish_untradeable(
        self,
        trade_manager,
        sample_open_signal,
        filled_execution_result,
        mock_execution_engine,
        mock_position_crud,
        mock_publisher,
    ):
        """Successful OPEN must NOT publish symbols:untradeable."""
        from src.services.trading_service import SYMBOLS_UNTRADEABLE_STREAM

        mock_execution_engine.execute = AsyncMock(return_value=filled_execution_result)
        mock_position_crud.create = AsyncMock(
            return_value=Position(
                id=sample_open_signal.id,
                strategy_type="pairs_strategy",
                status="OPEN",
                legs=[],
                metadata={},
            )
        )

        await trade_manager.on_trade_signal(sample_open_signal)

        untradeable_calls = [
            c
            for c in mock_publisher.publish.await_args_list
            if c.args[0] == SYMBOLS_UNTRADEABLE_STREAM
        ]
        assert len(untradeable_calls) == 0


# ============================================================================
# Test: create_position returns None (T-032 defensive guard)
# ============================================================================


@pytest.mark.asyncio
async def test_create_position_refused_does_not_publish(
    trade_manager,
    sample_open_signal,
    filled_execution_result,
    mock_execution_engine,
    mock_position_crud,
    mock_publisher,
):
    """T-032: create_position None → no stream events."""
    from src.services.trading_service import POSITIONS_OPENED_STREAM

    mock_execution_engine.execute = AsyncMock(return_value=filled_execution_result)
    mock_position_crud.create = AsyncMock(return_value=None)

    await trade_manager.on_trade_signal(sample_open_signal)

    opened_calls = [
        c
        for c in mock_publisher.publish.await_args_list
        if c.args[0] == POSITIONS_OPENED_STREAM
    ]
    assert len(opened_calls) == 0


@pytest.mark.asyncio
async def test_close_position_publishes_force_close_signal(
    trade_manager, mock_position_crud, mock_publisher
):
    """close_position must publish a FORCE_CLOSE signal when the position exists.

    Regression for the UnboundLocalError where the `signal` assignment was
    wrongly nested inside the `if not position:` branch (dead code after a
    `return`), so the happy path referenced an unbound `signal`.
    """
    position = Position(
        id="pos-close-1",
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
                current_price=51000.0,
            ),
            PositionLeg(
                id="leg2",
                symbol="ETHUSDT",
                side="SHORT",
                quantity=1.0,
                entry_price=3000.0,
                expected_entry_price=3000.0,
                current_price=2950.0,
            ),
        ],
    )
    mock_position_crud.get_by_id = AsyncMock(return_value=position)

    await trade_manager.close_position("pos-close-1")

    mock_publisher.publish.assert_awaited_once()
    event_type, payload = mock_publisher.publish.await_args.args
    assert event_type == TRADE_MANAGER_STREAM
    signal = Signal.model_validate_json(payload["data"])
    assert signal.signal_type == "FORCE_CLOSE"
    assert signal.id == position.id
    assert signal.strategy == position.strategy_type
    assert signal.metadata["reason"] == "Manual close_position"
    # Legs are inverted for the closing side and use current_price when present.
    # LONG -> SELL, SHORT -> BUY (TradeLeg.side is BUY/SELL, not LONG/SHORT).
    assert [leg.side for leg in signal.legs] == ["SELL", "BUY"]
    assert [leg.price for leg in signal.legs] == [51000.0, 2950.0]


@pytest.mark.asyncio
async def test_close_position_missing_does_not_publish(
    trade_manager, mock_position_crud, mock_publisher
):
    """close_position is a no-op (no publish) when the position is not found."""
    mock_position_crud.get_by_id = AsyncMock(return_value=None)

    await trade_manager.close_position("does-not-exist")

    mock_publisher.publish.assert_not_awaited()


# ============================================================================
# Test: Partial close (T-NNN)
# ============================================================================


@pytest.fixture
def partial_close_execution_result():
    """CLOSE execution with partial fill (1 of 2 legs succeeded)."""
    return ExecutionResult(
        id=str(uuid4()),
        signal_id="test-signal",
        success=True,
        orders=[
            Order(
                symbol="BTCUSDT",
                side="SELL",
                qty=0.2,
                order_type="market",
                status="FILLED",
                order_id="111",
                filled_qty=0.2,
                avg_price=50100.0,
                client_order_id="leg1",
                latency_ms=100,
                market="futures",
            ),
        ],
        total_latency_ms=100,
        error="APIError(code=-2027): ETH leg failed",
        failed_symbols=["ETHUSDT"],
    )


@pytest.fixture
def partial_close_closed_position():
    """Position returned by close_position after a partial close."""
    return Position(
        id="test-position-id",
        strategy_type="pairs_strategy",
        status="CLOSED",
        legs=[
            PositionLeg(
                id="leg1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=0.2,
                entry_price=50000.0,
                expected_entry_price=50000.0,
                exit_price=50100.0,
                realized_pnl=20.0,
            ),
            PositionLeg(
                id="leg2",
                symbol="ETHUSDT",
                side="SHORT",
                quantity=3.33,
                entry_price=3000.0,
                expected_entry_price=3000.0,
                realized_pnl=0.0,
            ),
        ],
        total_realized_pnl=20.0,
        total_unrealized_pnl=0.0,
        metadata={"partial_close": True, "reason": "MEAN_REVERSION"},
    )


async def _setup_partial_close(
    trade_manager,
    sample_close_signal,
    partial_close_execution_result,
    mock_execution_engine,
    mock_position_crud,
):
    """Helper: configure mocks for a partial close scenario."""
    mock_position_crud.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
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
            )
        ]
    )
    mock_execution_engine.execute = AsyncMock(
        return_value=partial_close_execution_result
    )


@pytest.mark.asyncio
async def test_partial_close_publishes_warning_alert(
    trade_manager,
    sample_close_signal,
    partial_close_execution_result,
    partial_close_closed_position,
    mock_execution_engine,
    mock_position_crud,
    mock_bus,
):
    """Partial close should publish a warning-level Telegram alert."""
    await _setup_partial_close(
        trade_manager,
        sample_close_signal,
        partial_close_execution_result,
        mock_execution_engine,
        mock_position_crud,
    )
    mock_position_crud.close_position = AsyncMock(
        return_value=partial_close_closed_position
    )

    await trade_manager.on_trade_signal(sample_close_signal)

    calls = _alert_calls(mock_bus)
    assert len(calls) == 1
    n = TelegramNotification(**json.loads(calls[0][1]["data"]))
    assert n.level == "warning"
    assert "Partially Closed" in n.text
    assert "BTCUSDT" in n.text
    assert "ETHUSDT" in n.text
    assert "1/2" in n.text  # 1 of 2 legs filled
    assert "20.00" in n.text  # realized PnL


@pytest.mark.asyncio
async def test_partial_close_passes_metadata_to_close_position(
    trade_manager,
    sample_close_signal,
    partial_close_execution_result,
    partial_close_closed_position,
    mock_execution_engine,
    mock_position_crud,
):
    """Partial close should pass signal close-reason plus partial_close flag."""
    await _setup_partial_close(
        trade_manager,
        sample_close_signal,
        partial_close_execution_result,
        mock_execution_engine,
        mock_position_crud,
    )
    mock_position_crud.close_position = AsyncMock(
        return_value=partial_close_closed_position
    )

    await trade_manager.on_trade_signal(sample_close_signal)

    mock_position_crud.close_position.assert_awaited_once()
    call_kwargs = mock_position_crud.close_position.await_args.kwargs
    meta = call_kwargs.get("metadata") or {}
    assert meta.get("reason") == "MEAN_REVERSION"
    assert meta.get("partial_close") is True


@pytest.mark.asyncio
async def test_partial_close_clears_failure_record(
    trade_manager,
    sample_close_signal,
    partial_close_execution_result,
    partial_close_closed_position,
    mock_execution_engine,
    mock_position_crud,
):
    """Partial close (success=True) should clear the close failure record."""
    # Pre-populate a failure record
    trade_manager._close_failures["test-position-id"] = CloseFailureRecord()

    await _setup_partial_close(
        trade_manager,
        sample_close_signal,
        partial_close_execution_result,
        mock_execution_engine,
        mock_position_crud,
    )
    mock_position_crud.close_position = AsyncMock(
        return_value=partial_close_closed_position
    )

    await trade_manager.on_trade_signal(sample_close_signal)

    assert "test-position-id" not in trade_manager._close_failures


@pytest.mark.asyncio
async def test_partial_close_publishes_lifecycle_events(
    trade_manager,
    sample_close_signal,
    partial_close_execution_result,
    partial_close_closed_position,
    mock_execution_engine,
    mock_position_crud,
    mock_publisher,
):
    """Partial close should publish position_closed lifecycle event."""
    await _setup_partial_close(
        trade_manager,
        sample_close_signal,
        partial_close_execution_result,
        mock_execution_engine,
        mock_position_crud,
    )
    mock_position_crud.close_position = AsyncMock(
        return_value=partial_close_closed_position
    )

    await trade_manager.on_trade_signal(sample_close_signal)

    from src.services.event_bus import EventType

    closed_calls = [
        c
        for c in mock_publisher.publish.await_args_list
        if c.args[0] == EventType.POSITION_CLOSED
    ]
    assert len(closed_calls) == 1
    assert closed_calls[0].args[1]["strategy_type"] == "pairs_strategy"


@pytest.mark.asyncio
async def test_partial_close_does_not_publish_error_alert(
    trade_manager,
    sample_close_signal,
    partial_close_execution_result,
    partial_close_closed_position,
    mock_execution_engine,
    mock_position_crud,
    mock_bus,
):
    """Partial close should NOT publish the error-level failure alert."""
    await _setup_partial_close(
        trade_manager,
        sample_close_signal,
        partial_close_execution_result,
        mock_execution_engine,
        mock_position_crud,
    )
    mock_position_crud.close_position = AsyncMock(
        return_value=partial_close_closed_position
    )

    await trade_manager.on_trade_signal(sample_close_signal)

    # Only warning-level alert, no error-level alert
    calls = _alert_calls(mock_bus)
    assert len(calls) == 1
    n = TelegramNotification(**json.loads(calls[0][1]["data"]))
    assert n.level == "warning"


# ============================================================================
# Test: Trading lock / unlock (T-047)
# ============================================================================


@pytest.mark.asyncio
async def test_on_start_registers_event_bus_listeners(
    trade_manager,
    mock_event_bus_service,
):
    """on_start must subscribe to trade and lock events on the event bus."""
    await trade_manager.on_start()

    event_types = {
        c.args[1] for c in mock_event_bus_service.add_listener.call_args_list
    }
    assert EventType.TRADE_SIGNAL in event_types
    assert EventType.TRADE_ON_DEMAND in event_types
    assert EventType.TRADING_LOCK in event_types
    assert EventType.TRADING_UNLOCK in event_types


@pytest.mark.asyncio
async def test_trading_lock_blocks_open_signals(
    trade_manager,
    sample_open_signal,
    filled_execution_result,
    mock_execution_engine,
    mock_position_crud,
):
    """OPEN signals are skipped while the strategy is trading-locked."""
    mock_execution_engine.execute = AsyncMock(return_value=filled_execution_result)
    mock_position_crud.create = AsyncMock(
        return_value=Position(
            id=sample_open_signal.id,
            strategy_type="pairs_strategy",
            status="OPEN",
            legs=[],
            metadata={},
        )
    )

    await trade_manager._on_trading_lock({"strategy": sample_open_signal.strategy})

    await trade_manager.on_trade_signal(sample_open_signal)

    mock_execution_engine.execute.assert_not_called()


@pytest.mark.asyncio
async def test_trading_unlock_allows_open_signals(
    trade_manager,
    sample_open_signal,
    filled_execution_result,
    mock_execution_engine,
    mock_position_crud,
):
    """OPEN signals are allowed again after the strategy is unlocked."""
    mock_execution_engine.execute = AsyncMock(return_value=filled_execution_result)
    mock_position_crud.create = AsyncMock(
        return_value=Position(
            id=sample_open_signal.id,
            strategy_type="pairs_strategy",
            status="OPEN",
            legs=[],
            metadata={},
        )
    )

    await trade_manager._on_trading_lock({"strategy": sample_open_signal.strategy})
    await trade_manager._on_trading_unlock({"strategy": sample_open_signal.strategy})

    await trade_manager.on_trade_signal(sample_open_signal)

    mock_execution_engine.execute.assert_called_once()


@pytest.mark.asyncio
async def test_trading_lock_does_not_block_close_signals(
    trade_manager,
    sample_close_signal,
    filled_execution_result,
    mock_execution_engine,
    mock_position_crud,
):
    """CLOSE/FORCE_CLOSE signals must still be processed while locked."""
    mock_position_crud.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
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
                    )
                ],
            )
        ]
    )
    mock_execution_engine.execute = AsyncMock(return_value=filled_execution_result)
    mock_position_crud.close_position = AsyncMock(
        return_value=Position(
            id="test-position-id",
            strategy_type="pairs_strategy",
            status="CLOSED",
            legs=[],
        )
    )

    await trade_manager._on_trading_lock({"strategy": sample_close_signal.strategy})

    await trade_manager.on_trade_signal(sample_close_signal)

    mock_execution_engine.execute.assert_called_once()


@pytest.mark.asyncio
async def test_trading_lock_stale_auto_released(
    trade_manager,
    sample_open_signal,
    filled_execution_result,
    mock_execution_engine,
    mock_position_crud,
):
    """Locks older than MAX_LOCK_DURATION_SEC are auto-released."""
    mock_execution_engine.execute = AsyncMock(return_value=filled_execution_result)
    mock_position_crud.create = AsyncMock(
        return_value=Position(
            id=sample_open_signal.id,
            strategy_type="pairs_strategy",
            status="OPEN",
            legs=[],
            metadata={},
        )
    )

    trade_manager._locked_strategies[sample_open_signal.strategy] = (
        time.time() - MAX_LOCK_DURATION_SEC - 1
    )

    assert not trade_manager._is_strategy_locked(sample_open_signal.strategy)
    assert sample_open_signal.strategy not in trade_manager._locked_strategies

    await trade_manager.on_trade_signal(sample_open_signal)
    mock_execution_engine.execute.assert_called_once()


@pytest.mark.asyncio
async def test_is_strategy_locked_ignores_malformed_events(trade_manager):
    """Malformed lock/unlock events must not crash or mutate state."""
    await trade_manager._on_trading_lock({"strategy": None})
    await trade_manager._on_trading_lock({"strategy": 123})
    await trade_manager._on_trading_unlock({})
    assert trade_manager._locked_strategies == {}
