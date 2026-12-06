"""Unit tests for the Telegram close-position confirmation flow (T-046).

Covers the new keyboard builders and callback handlers:

- ``get_positions_keyboard`` emits first-tap callbacks with encoded
  view context (``close_all_positions:<strategy>``,
  ``close_profitable_positions:<strategy>``, ``close_pos:<id>``).
- ``get_close_all_confirm_keyboard`` / ``get_close_profitable_confirm_keyboard`` /
  ``get_close_position_confirm_keyboard`` return Confirm/Cancel keyboards.
- The callback handlers implement the two-tap pattern: first tap shows the
  confirmation prompt; second tap executes the close; cancel restores the
  previous view (or returns to the strategy list for individual closes).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.domain import Position, PositionLeg
from src.telegram_bot.handlers import (
    _handle_close_all_positions_callback,
    _handle_close_all_positions_cancel_callback,
    _handle_close_all_positions_confirm_callback,
    _handle_close_position_callback,
    _handle_close_position_cancel_callback,
    _handle_close_position_confirm_callback,
    _handle_close_profitable_positions_callback,
    _handle_close_profitable_positions_cancel_callback,
    _handle_close_profitable_positions_confirm_callback,
    _parse_close_callback_strategy,
    handle_callback,
)
from src.telegram_bot.keyboards import (
    get_close_all_confirm_keyboard,
    get_close_position_confirm_keyboard,
    get_close_profitable_confirm_keyboard,
    get_positions_keyboard,
    get_positions_strategy_keyboard,
)
from tests.unit.conftest import register_test_service


def _position(id: str, strategy_type: str, unrealized_pnl: float) -> Position:
    """Minimal Position object for keyboard/handler tests."""
    leg = PositionLeg(
        symbol="BTCUSDT",
        side="LONG",
        entry_price=100.0,
        expected_entry_price=100.0,
        quantity=1.0,
    )
    return Position(
        id=id,
        strategy_type=strategy_type,
        legs=[leg],
        status="OPEN",
        total_unrealized_pnl=unrealized_pnl,
    )


def _button_texts(markup):
    """Flatten the inline keyboard to a list of button labels."""
    return [btn.text for row in markup.inline_keyboard for btn in row]


def _callback_data(markup):
    """Flatten the inline keyboard to a list of callback_data strings."""
    return [btn.callback_data for row in markup.inline_keyboard for btn in row]


# ---------------------------------------------------------------------------
# Keyboard builders
# ---------------------------------------------------------------------------


def test_positions_keyboard_default_view_encodes_all():
    """``get_positions_keyboard`` without strategy_name encodes the bulk
    close callbacks with ``all`` and emits per-position close callbacks."""
    pos = _position("pos-1", "pairs", 10.0)
    markup = get_positions_keyboard([pos])
    data = _callback_data(markup)

    assert "close_pos:pos-1" in data
    assert "close_all_positions:all" in data
    assert "close_profitable_positions:all" in data
    assert "pos_strategy:all" in data


def test_positions_keyboard_strategy_view_encodes_strategy():
    """``get_positions_keyboard`` with a strategy_name encodes the strategy
    in the bulk close callbacks so the cancel handler can restore the view."""
    pos = _position("pos-2", "basket", 5.0)
    markup = get_positions_keyboard([pos], show_back=True, strategy_name="basket")
    data = _callback_data(markup)

    assert "close_pos:pos-2" in data
    assert "close_all_positions:basket" in data
    assert "close_profitable_positions:basket" in data
    assert "pos_strategy:basket" in data
    assert "pos_strategy_back" in data


def test_positions_keyboard_no_profitable_button_when_none_profitable():
    """The ``Close Profitable`` bulk button is omitted when no position
    is profitable."""
    pos = _position("pos-3", "pairs", -1.0)
    markup = get_positions_keyboard([pos])
    data = _callback_data(markup)

    assert "close_all_positions:all" in data
    assert "close_profitable_positions:all" not in data


def test_positions_strategy_keyboard_close_all_encodes_all():
    """The strategy-selection keyboard's ``Close All`` button encodes the
    ``all`` view (it closes all positions across all strategies)."""
    markup = get_positions_strategy_keyboard(["pairs", "basket"])
    data = _callback_data(markup)

    assert "close_all_positions:all" in data


def test_close_all_confirm_keyboard_callbacks():
    """The close-all confirmation keyboard has Confirm and Cancel buttons
    with the expected callbacks."""
    markup = get_close_all_confirm_keyboard("basket")
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "close_all_positions_confirm:basket" in data
    assert "close_all_positions_cancel:basket" in data
    assert "✅ Confirm" in texts
    assert "❌ Cancel" in texts


def test_close_profitable_confirm_keyboard_callbacks():
    """The close-profitable confirmation keyboard has Confirm and Cancel
    buttons with the expected callbacks."""
    markup = get_close_profitable_confirm_keyboard("all")
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "close_profitable_positions_confirm:all" in data
    assert "close_profitable_positions_cancel:all" in data
    assert "✅ Confirm" in texts
    assert "❌ Cancel" in texts


def test_close_position_confirm_keyboard_callbacks():
    """The single-position confirmation keyboard has Confirm and Cancel
    buttons with the expected callbacks."""
    markup = get_close_position_confirm_keyboard("pos-uuid")
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "close_pos_confirm:pos-uuid" in data
    assert "close_pos_cancel:pos-uuid" in data
    assert "✅ Confirm" in texts
    assert "❌ Cancel" in texts


# ---------------------------------------------------------------------------
# Pure helper
# ---------------------------------------------------------------------------


def test_parse_close_callback_strategy_valid():
    assert (
        _parse_close_callback_strategy("close_all_positions:all", "close_all_positions")
        == "all"
    )
    assert (
        _parse_close_callback_strategy(
            "close_all_positions:basket", "close_all_positions"
        )
        == "basket"
    )


def test_parse_close_callback_strategy_legacy_no_strategy_defaults_to_all():
    """Callbacks emitted before T-046 (without the ``:<strategy>`` suffix)
    are treated as the ``all`` view."""
    assert (
        _parse_close_callback_strategy("close_all_positions", "close_all_positions")
        == "all"
    )


def test_parse_close_callback_strategy_malformed_defaults_to_all():
    assert (
        _parse_close_callback_strategy("other:action", "close_all_positions") == "all"
    )


# ---------------------------------------------------------------------------
# Close-position callback handlers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_close_position_first_tap_renders_confirm_keyboard():
    position = _position("pos-1", "pairs", 12.0)
    position_crud = MagicMock()
    position_crud.get_by_id = AsyncMock(return_value=position)

    callback_query = MagicMock()
    callback_query.answer = AsyncMock()
    callback_query.edit_message_text = AsyncMock()

    with patch(
        "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
    ):
        await _handle_close_position_callback(callback_query, "close_pos:pos-1")

    callback_query.answer.assert_awaited_once()
    callback_query.edit_message_text.assert_awaited_once()
    text, kwargs = (
        callback_query.edit_message_text.call_args.args[0],
        callback_query.edit_message_text.call_args.kwargs,
    )
    assert "Are you sure" in text
    markup = kwargs["reply_markup"]
    assert "close_pos_confirm:pos-1" in _callback_data(markup)


@pytest.mark.asyncio
async def test_close_position_first_tap_missing_position():
    position_crud = MagicMock()
    position_crud.get_by_id = AsyncMock(return_value=None)

    callback_query = MagicMock()
    callback_query.answer = AsyncMock()
    callback_query.edit_message_text = AsyncMock()

    with patch(
        "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
    ):
        await _handle_close_position_callback(callback_query, "close_pos:pos-1")

    callback_query.answer.assert_awaited_once_with("Position not found.")
    callback_query.edit_message_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_close_position_confirm_executes_close():
    trading_service = MagicMock()
    trading_service.close_position = AsyncMock()
    register_test_service("trading", trading_service)
    position_crud = MagicMock()
    position_crud.get_all_active_positions = AsyncMock(return_value=[])

    callback_query = MagicMock()
    callback_query.answer = AsyncMock()

    with (
        patch(
            "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
        ),
        patch(
            "src.telegram_bot.handlers._render_positions_strategy_list", new=AsyncMock()
        ) as render,
    ):
        await _handle_close_position_confirm_callback(
            callback_query, "close_pos_confirm:pos-1"
        )

    trading_service.close_position.assert_awaited_once_with("pos-1")
    render.assert_awaited_once()


@pytest.mark.asyncio
async def test_close_position_cancel_returns_to_strategy_list():
    position_crud = MagicMock()
    position_crud.get_all_active_positions = AsyncMock(return_value=[])

    callback_query = MagicMock()
    callback_query.answer = AsyncMock()

    with (
        patch(
            "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
        ),
        patch(
            "src.telegram_bot.handlers._render_positions_strategy_list", new=AsyncMock()
        ) as render,
    ):
        await _handle_close_position_cancel_callback(
            callback_query, "close_pos_cancel:pos-1"
        )

    callback_query.answer.assert_awaited_once_with("Cancelled position close.")
    render.assert_awaited_once()


# ---------------------------------------------------------------------------
# Close-all callback handlers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_close_all_first_tap_renders_confirm_keyboard():
    position_crud = MagicMock()
    position_crud.get_all_active_positions = AsyncMock(
        return_value=[_position("p1", "pairs", 1.0)]
    )

    callback_query = MagicMock()
    callback_query.answer = AsyncMock()
    callback_query.edit_message_text = AsyncMock()

    with patch(
        "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
    ):
        await _handle_close_all_positions_callback(
            callback_query, "close_all_positions:all"
        )

    callback_query.answer.assert_awaited_once()
    text, kwargs = (
        callback_query.edit_message_text.call_args.args[0],
        callback_query.edit_message_text.call_args.kwargs,
    )
    assert "close ALL 1 position(s)" in text
    markup = kwargs["reply_markup"]
    assert "close_all_positions_confirm:all" in _callback_data(markup)


@pytest.mark.asyncio
async def test_close_all_first_tap_no_positions():
    position_crud = MagicMock()
    position_crud.get_all_active_positions = AsyncMock(return_value=[])

    callback_query = MagicMock()
    callback_query.answer = AsyncMock()
    callback_query.edit_message_text = AsyncMock()

    with patch(
        "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
    ):
        await _handle_close_all_positions_callback(
            callback_query, "close_all_positions:all"
        )

    callback_query.answer.assert_awaited_once_with("No positions to close.")
    callback_query.edit_message_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_close_all_confirm_executes_close():
    trading_service = MagicMock()
    trading_service.close_all_positions = AsyncMock()
    register_test_service("trading", trading_service)

    callback_query = MagicMock()
    callback_query.answer = AsyncMock()
    callback_query.edit_message_text = AsyncMock()

    with patch("src.telegram_bot.handlers._strategy_states", return_value={}):
        await _handle_close_all_positions_confirm_callback(
            callback_query, "close_all_positions_confirm:all"
        )

    trading_service.close_all_positions.assert_awaited_once()
    callback_query.edit_message_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_close_all_cancel_restores_all_positions_view():
    position_crud = MagicMock()
    position_crud.get_all_active_positions = AsyncMock(
        return_value=[_position("p1", "pairs", 1.0)]
    )

    client = MagicMock()
    callback_query = MagicMock()
    callback_query.answer = AsyncMock()
    callback_query.edit_message_text = AsyncMock()

    with patch(
        "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
    ):
        await _handle_close_all_positions_cancel_callback(
            client, callback_query, "close_all_positions_cancel:all"
        )

    callback_query.answer.assert_awaited_once_with("Cancelled close all.")
    callback_query.edit_message_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_close_all_cancel_restores_strategy_view():
    position_crud = MagicMock()
    position_crud.get_all_active_positions = AsyncMock(
        return_value=[_position("p1", "basket", 1.0), _position("p2", "pairs", 2.0)]
    )

    client = MagicMock()
    callback_query = MagicMock()
    callback_query.answer = AsyncMock()
    callback_query.edit_message_text = AsyncMock()

    with patch(
        "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
    ):
        await _handle_close_all_positions_cancel_callback(
            client, callback_query, "close_all_positions_cancel:basket"
        )

    callback_query.answer.assert_awaited_once_with("Cancelled close all.")
    callback_query.edit_message_text.assert_awaited_once()
    text, kwargs = (
        callback_query.edit_message_text.call_args.args[0],
        callback_query.edit_message_text.call_args.kwargs,
    )
    assert "📊 basket" in text
    markup = kwargs["reply_markup"]
    assert "close_all_positions:basket" in _callback_data(markup)


# ---------------------------------------------------------------------------
# Close-profitable callback handlers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_close_profitable_first_tap_renders_confirm_keyboard():
    position_crud = MagicMock()
    position_crud.get_all_active_positions = AsyncMock(
        return_value=[_position("p1", "pairs", 10.0), _position("p2", "pairs", -2.0)]
    )

    callback_query = MagicMock()
    callback_query.answer = AsyncMock()
    callback_query.edit_message_text = AsyncMock()

    with patch(
        "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
    ):
        await _handle_close_profitable_positions_callback(
            callback_query, "close_profitable_positions:all"
        )

    callback_query.answer.assert_awaited_once()
    text, kwargs = (
        callback_query.edit_message_text.call_args.args[0],
        callback_query.edit_message_text.call_args.kwargs,
    )
    assert "close 1 profitable position(s)" in text
    assert "Total unrealized PnL: 10.0000" in text
    markup = kwargs["reply_markup"]
    assert "close_profitable_positions_confirm:all" in _callback_data(markup)


@pytest.mark.asyncio
async def test_close_profitable_first_tap_no_profitable():
    position_crud = MagicMock()
    position_crud.get_all_active_positions = AsyncMock(
        return_value=[_position("p1", "pairs", -1.0)]
    )

    callback_query = MagicMock()
    callback_query.answer = AsyncMock()

    with patch(
        "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
    ):
        await _handle_close_profitable_positions_callback(
            callback_query, "close_profitable_positions:all"
        )

    callback_query.answer.assert_awaited_once_with("No profitable positions to close.")


@pytest.mark.asyncio
async def test_close_profitable_confirm_executes_close():
    trading_service = MagicMock()
    trading_service.close_profitable_positions = AsyncMock(return_value=3)
    register_test_service("trading", trading_service)
    position_crud = MagicMock()
    position_crud.get_all_active_positions = AsyncMock(return_value=[])

    callback_query = MagicMock()
    callback_query.answer = AsyncMock()

    with (
        patch(
            "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
        ),
        patch(
            "src.telegram_bot.handlers._render_positions_strategy_list", new=AsyncMock()
        ) as render,
    ):
        await _handle_close_profitable_positions_confirm_callback(
            callback_query, "close_profitable_positions_confirm:all"
        )

    trading_service.close_profitable_positions.assert_awaited_once()
    render.assert_awaited_once()


@pytest.mark.asyncio
async def test_close_profitable_cancel_restores_strategy_view():
    position_crud = MagicMock()
    position_crud.get_all_active_positions = AsyncMock(
        return_value=[_position("p1", "basket", 10.0), _position("p2", "pairs", 2.0)]
    )

    client = MagicMock()
    callback_query = MagicMock()
    callback_query.answer = AsyncMock()
    callback_query.edit_message_text = AsyncMock()

    with patch(
        "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
    ):
        await _handle_close_profitable_positions_cancel_callback(
            client, callback_query, "close_profitable_positions_cancel:basket"
        )

    callback_query.answer.assert_awaited_once_with("Cancelled close profitable.")
    callback_query.edit_message_text.assert_awaited_once()


# ---------------------------------------------------------------------------
# Top-level routing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_handle_callback_routes_close_position_confirm():
    """The top-level dispatcher routes ``close_pos_confirm:<id>`` to the
    confirm handler, not the first-tap handler."""
    callback_query = MagicMock()
    callback_query.data = "close_pos_confirm:pos-1"
    callback_query.answer = AsyncMock()

    trading_service = MagicMock()
    trading_service.close_position = AsyncMock()
    register_test_service("trading", trading_service)
    position_crud = MagicMock()
    position_crud.get_all_active_positions = AsyncMock(return_value=[])

    with (
        patch(
            "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
        ),
        patch(
            "src.telegram_bot.handlers._render_positions_strategy_list", new=AsyncMock()
        ),
    ):
        await handle_callback(MagicMock(), callback_query)

    trading_service.close_position.assert_awaited_once_with("pos-1")


@pytest.mark.asyncio
async def test_handle_callback_routes_close_position_cancel():
    callback_query = MagicMock()
    callback_query.data = "close_pos_cancel:pos-1"
    callback_query.answer = AsyncMock()

    position_crud = MagicMock()
    position_crud.get_all_active_positions = AsyncMock(return_value=[])

    with (
        patch(
            "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
        ),
        patch(
            "src.telegram_bot.handlers._render_positions_strategy_list", new=AsyncMock()
        ) as render,
    ):
        await handle_callback(MagicMock(), callback_query)

    render.assert_awaited_once()


@pytest.mark.asyncio
async def test_handle_callback_routes_close_all_positions():
    callback_query = MagicMock()
    callback_query.data = "close_all_positions:all"
    callback_query.answer = AsyncMock()
    callback_query.edit_message_text = AsyncMock()

    position_crud = MagicMock()
    position_crud.get_all_active_positions = AsyncMock(
        return_value=[_position("p1", "pairs", 1.0)]
    )

    with patch(
        "src.telegram_bot.handlers._get_position_crud", return_value=position_crud
    ):
        await handle_callback(MagicMock(), callback_query)

    callback_query.edit_message_text.assert_awaited_once()
    text = callback_query.edit_message_text.call_args.args[0]
    assert "close ALL" in text
