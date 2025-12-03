"""Keyboard builders for Telegram bot."""

from pyrogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from src.domain import Position
from src.runner import get_runner

# Persistent keyboard button texts
BTN_POSITIONS = "📊 Positions"
BTN_STRATEGIES = "📋 Strategies"
BTN_STATISTICS = "📈 Statistics"
BTN_START_ALL = "▶️ Start All"
BTN_PAUSE_ALL = "⏸️ Pause All"
BTN_CLOSE_ALL = "❌ Close All"
BTN_HELP = "❓ Help"
BTN_BACK = "🔙 Back"
BTN_MAIN_STATS = "🏠 Main Statistics"
BTN_PER_POSITION_PNL = "📉 Pos/Neg PnL Charts"
BTN_PER_STRATEGY_PNL = "📊 Per Strategy PnL Charts"
BTN_PER_SYMBOL_PNL = "📈 Per Symbol PnL Charts"


def get_main_keyboard() -> ReplyKeyboardMarkup:
    """Build persistent reply keyboard for main actions."""
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(BTN_POSITIONS), KeyboardButton(BTN_STRATEGIES)],
            [KeyboardButton(BTN_STATISTICS)],
            [KeyboardButton(BTN_START_ALL), KeyboardButton(BTN_PAUSE_ALL)],
            [KeyboardButton(BTN_CLOSE_ALL), KeyboardButton(BTN_HELP)],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def get_strategies_keyboard() -> InlineKeyboardMarkup:
    """Build inline keyboard with Start/Pause buttons for individual strategies."""
    runner = get_runner()

    if not runner or not getattr(runner, "strategies", None):
        return InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("No strategies available", callback_data="noop")],
            ]
        )

    rows = []
    any_active = False
    any_paused = False

    for name, strat in runner.strategies.items():
        is_active = getattr(strat, "is_listening", False)
        any_active = any_active or is_active
        any_paused = any_paused or (not is_active)

        button_text = f"Pause {name}" if is_active else f"Start {name}"
        callback_data = f"pause:{name}" if is_active else f"start:{name}"
        rows.append([InlineKeyboardButton(button_text, callback_data=callback_data)])

    # Add control row for bulk operations
    control_buttons = []
    if any_paused:
        control_buttons.append(
            InlineKeyboardButton("Start all strategies", callback_data="start_all")
        )
    if any_active:
        control_buttons.append(
            InlineKeyboardButton("Pause all strategies", callback_data="pause_all")
        )

    if control_buttons:
        rows.append(control_buttons)
    return InlineKeyboardMarkup(rows)


def get_statistics_keyboard() -> ReplyKeyboardMarkup:
    """Build reply keyboard for statistics submenu."""
    return ReplyKeyboardMarkup(
        [
            # Add your statistics buttons here
            [KeyboardButton(BTN_BACK)],
            [KeyboardButton(BTN_MAIN_STATS), KeyboardButton(BTN_PER_POSITION_PNL)],
            [KeyboardButton(BTN_PER_STRATEGY_PNL), KeyboardButton(BTN_PER_SYMBOL_PNL)],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def get_positions_keyboard(positions: list[Position]) -> InlineKeyboardMarkup:
    """Build inline keyboard with close buttons for each position."""
    rows = []

    for pos in positions:
        # Create a button for each position with close action
        button_text = f"❌ Close {pos.strategy_type} (ID: {pos.id[:8]}...)"
        callback_data = f"close_pos:{pos.id}"
        rows.append([InlineKeyboardButton(button_text, callback_data=callback_data)])

    # Add a "Close All" button at the end
    if positions:
        rows.append(
            [
                InlineKeyboardButton(
                    "❌ Close All Positions", callback_data="close_all_positions"
                )
            ]
        )

    # Add a refresh button
    rows.append(
        [InlineKeyboardButton("🔄 Refresh", callback_data="get_positions_menu")]
    )

    return InlineKeyboardMarkup(rows)
