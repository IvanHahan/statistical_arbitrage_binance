"""Unit tests for TradeManager.

Tests cover:
- Failed execution handling (NoneType regression)
- Close failure cooldown to prevent death loops
- Signal routing and position sync
- Telegram notification on open/close execution failure
"""

import sys
import types
from unittest.mock import ANY, AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio

from src.domain import ExecutionResult, Order, Position, PositionLeg, Signal, TradeLeg
from src.execution import BaseExecutionEngine
from src.position_manager import BasePositionManager
from src.streams.consumer import BaseConsumer
from src.streams.publisher import BasePublisher
from src.trade_manager import (
    TRADE_MANAGER_STREAM,
    TRADES_STREAM,
    CloseFailureRecord,
    TradeManager,
    TradeManagerConfig,
)


@pytest.fixture
def mock_consumer():
    """Create mock consumer."""
    consumer = AsyncMock(spec=BaseConsumer)
    consumer.register_callback = AsyncMock()
    return consumer


@pytest.fixture
def mock_publisher():
    """Create mock publisher."""
    publisher = AsyncMock(spec=BasePublisher)
    publisher.publish = AsyncMock(return_value="test-entry-id")
    return publisher


@pytest.fixture
def mock_position_manager():
    """Create mock position manager."""
    pm = AsyncMock(spec=BasePositionManager)
    pm.get_all_active_positions = AsyncMock(return_value=[])
    pm.create_position = AsyncMock()
    pm.close_position = AsyncMock()
    return pm


@pytest.fixture
def mock_execution_engine():
    """Create mock execution engine."""
    engine = AsyncMock(spec=BaseExecutionEngine)
    return engine


@pytest_asyncio.fixture
async def trade_manager(
    mock_consumer, mock_publisher, mock_position_manager, mock_execution_engine
):
    """Create a TradeManager with all mocks."""
    config = TradeManagerConfig(
        position_budget_usd=1000.0,
        max_positions=2,
        max_close_failures=3,
        close_failure_cooldown_sec=300.0,
    )
    return TradeManager(
        config=config,
        consumer=mock_consumer,
        publisher=mock_publisher,
        position_manager=mock_position_manager,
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
    """Failed OPEN execution must not crash with 'NoneType has no attribute metadata'."""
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
    mock_position_manager,
):
    """Failed CLOSE execution must not crash with 'NoneType has no attribute metadata'."""
    # Position exists in active positions
    mock_position_manager.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
                strategy_type="pairs_strategy",
                status="OPEN",
                legs=[
                    PositionLeg(
                        id="leg1", symbol="BTCUSDT", side="LONG", quantity=0.2,
                        entry_price=50000.0, expected_entry_price=50000.0,
                    ),
                    PositionLeg(
                        id="leg2", symbol="ETHUSDT", side="SHORT", quantity=3.33,
                        entry_price=3000.0, expected_entry_price=3000.0,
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
async def test_successful_open_publishes_to_trades_stream(
    trade_manager,
    sample_open_signal,
    filled_execution_result,
    mock_execution_engine,
    mock_publisher,
    mock_position_manager,
):
    """Successful OPEN should publish position to trades stream."""
    mock_execution_engine.execute = AsyncMock(return_value=filled_execution_result)

    created_position = Position(
        id=sample_open_signal.id,
        strategy_type="pairs_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id="leg1", symbol="BTCUSDT", side="LONG", quantity=0.2,
                entry_price=50000.0, expected_entry_price=50000.0,
            ),
            PositionLeg(
                id="leg2", symbol="ETHUSDT", side="SHORT", quantity=3.33,
                entry_price=3000.0, expected_entry_price=3000.0,
            ),
        ],
        metadata={"ratio": 16.67},
    )
    mock_position_manager.create_position = AsyncMock(return_value=created_position)

    await trade_manager.on_trade_signal(sample_open_signal)

    # sync_position publishes to positions:opened, then on_trade_signal publishes to TRADES_STREAM
    trades_calls = [
        c for c in mock_publisher.publish.call_args_list
        if c[0][0] == TRADES_STREAM
    ]
    assert len(trades_calls) == 1


# ============================================================================
# Test: Close Failure Cooldown
# ============================================================================


@pytest.mark.asyncio
async def test_close_failure_tracked(
    trade_manager,
    sample_close_signal,
    failed_execution_result,
    mock_execution_engine,
    mock_position_manager,
):
    """Failed close should increment failure count."""
    mock_position_manager.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
                strategy_type="pairs_strategy",
                status="OPEN",
                legs=[
                    PositionLeg(
                        id="leg1", symbol="BTCUSDT", side="LONG", quantity=0.2,
                        entry_price=50000.0, expected_entry_price=50000.0,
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
    mock_position_manager,
):
    """Successful close should clear failure record."""
    # Pre-populate a failure record
    trade_manager._close_failures["test-position-id"] = CloseFailureRecord()
    trade_manager._close_failures["test-position-id"].count = 2
    trade_manager._close_failures["test-position-id"].last_failure_time = 0.0

    mock_position_manager.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
                strategy_type="pairs_strategy",
                status="OPEN",
                legs=[
                    PositionLeg(
                        id="leg1", symbol="BTCUSDT", side="LONG", quantity=0.2,
                        entry_price=50000.0, expected_entry_price=50000.0,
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
                id="leg1", symbol="BTCUSDT", side="LONG", quantity=0.2,
                entry_price=50000.0, expected_entry_price=50000.0,
            ),
        ],
    )
    mock_position_manager.close_position = AsyncMock(return_value=closed_position)

    await trade_manager.on_trade_signal(sample_close_signal)

    assert "test-position-id" not in trade_manager._close_failures


@pytest.mark.asyncio
async def test_close_cooldown_blocks_repeated_attempts(
    trade_manager,
    sample_close_signal,
    failed_execution_result,
    mock_execution_engine,
    mock_position_manager,
):
    """After max_close_failures, subsequent close signals should be skipped."""
    mock_position_manager.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
                strategy_type="pairs_strategy",
                status="OPEN",
                legs=[
                    PositionLeg(
                        id="leg1", symbol="BTCUSDT", side="LONG", quantity=0.2,
                        entry_price=50000.0, expected_entry_price=50000.0,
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
    mock_position_manager,
):
    """After cooldown expires, close attempts should be allowed again."""
    mock_position_manager.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
                strategy_type="pairs_strategy",
                status="OPEN",
                legs=[
                    PositionLeg(
                        id="leg1", symbol="BTCUSDT", side="LONG", quantity=0.2,
                        entry_price=50000.0, expected_entry_price=50000.0,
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
    mock_position_manager,
    mock_execution_engine,
):
    """OPEN signal should be skipped when max_positions is reached."""
    mock_position_manager.get_all_active_positions = AsyncMock(
        return_value=[
            Position(id="pos-1", strategy_type="pairs_strategy", status="OPEN", legs=[]),
            Position(id="pos-2", strategy_type="pairs_strategy", status="OPEN", legs=[]),
        ]
    )

    await trade_manager.on_trade_signal(sample_open_signal)

    mock_execution_engine.execute.assert_not_called()


# ============================================================================
# Test: Telegram Notification on Execution Failure
# ============================================================================


@pytest.fixture
def mock_telegram_bot():
    """Install a fake `src.telegram_bot.bot` module with a mock `trading_bot`.

    The trade manager imports `trading_bot` lazily inside `_notify_telegram`,
    so we override `sys.modules` to point that import at our mock. Returns
    the mock so tests can assert call counts and messages.
    """
    fake_bot = AsyncMock()
    fake_module = types.ModuleType("src.telegram_bot.bot")
    fake_module.trading_bot = fake_bot
    return fake_bot, fake_module


@pytest.mark.asyncio
async def test_failed_open_sends_telegram_notification(
    trade_manager,
    sample_open_signal,
    failed_execution_result,
    mock_execution_engine,
    monkeypatch,
    mock_telegram_bot,
):
    """Failed OPEN execution must trigger a Telegram notification."""
    fake_bot, fake_module = mock_telegram_bot
    monkeypatch.setitem(sys.modules, "src.telegram_bot.bot", fake_module)
    mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

    await trade_manager.on_trade_signal(sample_open_signal)

    fake_bot.bot.send_message.assert_awaited_once()
    kwargs = fake_bot.bot.send_message.await_args.kwargs
    assert "Position Open Failed" in kwargs["text"]
    assert sample_open_signal.strategy in kwargs["text"]
    assert "BTCUSDT" in kwargs["text"]
    assert "ETHUSDT" in kwargs["text"]
    assert sample_open_signal.id in kwargs["text"]
    assert "APIError" in kwargs["text"]


@pytest.mark.asyncio
async def test_failed_close_sends_telegram_notification(
    trade_manager,
    sample_close_signal,
    failed_execution_result,
    mock_execution_engine,
    mock_position_manager,
    monkeypatch,
    mock_telegram_bot,
):
    """Failed CLOSE execution must trigger a Telegram notification."""
    fake_bot, fake_module = mock_telegram_bot
    monkeypatch.setitem(sys.modules, "src.telegram_bot.bot", fake_module)
    mock_position_manager.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
                strategy_type="pairs_strategy",
                status="OPEN",
                legs=[
                    PositionLeg(
                        id="leg1", symbol="BTCUSDT", side="LONG", quantity=0.2,
                        entry_price=50000.0, expected_entry_price=50000.0,
                    ),
                    PositionLeg(
                        id="leg2", symbol="ETHUSDT", side="SHORT", quantity=3.33,
                        entry_price=3000.0, expected_entry_price=3000.0,
                    ),
                ],
            )
        ]
    )
    mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

    await trade_manager.on_trade_signal(sample_close_signal)

    fake_bot.bot.send_message.assert_awaited_once()
    kwargs = fake_bot.bot.send_message.await_args.kwargs
    assert "Position Close Failed" in kwargs["text"]
    assert "test-position-id" in kwargs["text"]
    # failure #1/3 should appear in the message
    assert "Failure #1/3" in kwargs["text"]


@pytest.mark.asyncio
async def test_successful_execution_does_not_notify_telegram(
    trade_manager,
    sample_open_signal,
    filled_execution_result,
    mock_execution_engine,
    mock_position_manager,
    monkeypatch,
    mock_telegram_bot,
):
    """Successful execution must NOT trigger a Telegram failure notification."""
    fake_bot, fake_module = mock_telegram_bot
    monkeypatch.setitem(sys.modules, "src.telegram_bot.bot", fake_module)
    mock_execution_engine.execute = AsyncMock(return_value=filled_execution_result)
    mock_position_manager.create_position = AsyncMock(
        return_value=Position(
            id=sample_open_signal.id,
            strategy_type="pairs_strategy",
            status="OPEN",
            legs=[],
            metadata={},
        )
    )

    await trade_manager.on_trade_signal(sample_open_signal)

    fake_bot.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_cooldown_skipped_signal_does_not_notify_telegram(
    trade_manager,
    sample_close_signal,
    failed_execution_result,
    mock_execution_engine,
    mock_position_manager,
    monkeypatch,
    mock_telegram_bot,
):
    """Signals skipped by the close cooldown must NOT notify (no execution happened)."""
    fake_bot, fake_module = mock_telegram_bot
    monkeypatch.setitem(sys.modules, "src.telegram_bot.bot", fake_module)
    mock_position_manager.get_all_active_positions = AsyncMock(
        return_value=[
            Position(
                id="test-position-id",
                strategy_type="pairs_strategy",
                status="OPEN",
                legs=[PositionLeg(
                    id="leg1", symbol="BTCUSDT", side="LONG", quantity=0.2,
                    entry_price=50000.0, expected_entry_price=50000.0,
                )],
            )
        ]
    )
    mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

    # Drive 3 failures to enter cooldown
    for _ in range(3):
        await trade_manager.on_trade_signal(sample_close_signal)
    assert fake_bot.bot.send_message.await_count == 3

    # 4th attempt should be skipped (cooldown), no notification
    await trade_manager.on_trade_signal(sample_close_signal)
    assert fake_bot.bot.send_message.await_count == 3


@pytest.mark.asyncio
async def test_telegram_send_failure_does_not_crash_trade_manager(
    trade_manager,
    sample_open_signal,
    failed_execution_result,
    mock_execution_engine,
    monkeypatch,
    mock_telegram_bot,
):
    """Telegram transport errors must be swallowed and not break the trade loop."""
    fake_bot, fake_module = mock_telegram_bot
    monkeypatch.setitem(sys.modules, "src.telegram_bot.bot", fake_module)
    fake_bot.bot.send_message.side_effect = RuntimeError("telegram offline")
    mock_execution_engine.execute = AsyncMock(return_value=failed_execution_result)

    # Must not raise
    await trade_manager.on_trade_signal(sample_open_signal)

    mock_execution_engine.execute.assert_called_once()
