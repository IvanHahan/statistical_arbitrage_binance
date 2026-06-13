"""Keyboard builders for Telegram bot."""

from typing import Dict

from pyrogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from src.domain import Position

# Persistent keyboard button texts
BTN_POSITIONS = "📊 Positions"
BTN_STRATEGIES = "📋 Strategies"
BTN_STATISTICS = "📈 Statistics"
BTN_START_ALL = "▶️ Start All"
BTN_PAUSE_ALL = "⏸️ Pause All"
BTN_CLOSE_ALL = "❌ Close All"
BTN_HELP = "❓ Help"
BTN_BACK = "🔙 Back"
BTN_DISCOVER_PAIRS = "🔍 Discover Pairs"
BTN_MAIN_STATS = "🏠 Main Statistics"
BTN_PER_STRATEGY_PNL = "📊 Per Strategy Stats"
BTN_PER_SYMBOL_PNL = "📈 Per Symbol Stats"

# Status submenu buttons
BTN_STATUS = "📡 Status"
BTN_STATUS_COLLECTOR = "📡 Collector"
BTN_STATUS_STRATEGY = "📊 Strategy"
BTN_STATUS_RISK = "🛡 Risk"
BTN_STATUS_SCHEDULER = "⏱ Scheduler"


def _get_mode_label(testnet: bool) -> str:
    return "🧪 Testnet" if testnet else "💰 Live"


def get_main_keyboard(testnet: bool = True) -> ReplyKeyboardMarkup:
    """Build persistent reply keyboard for main actions."""
    mode_label = _get_mode_label(testnet)
    switch_label = f"🔄 Switch to {_get_mode_label(not testnet)}"
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(mode_label), KeyboardButton(switch_label)],
            [KeyboardButton(BTN_POSITIONS), KeyboardButton(BTN_STRATEGIES)],
            [KeyboardButton(BTN_DISCOVER_PAIRS), KeyboardButton(BTN_STATISTICS)],
            [KeyboardButton(BTN_STATUS), KeyboardButton(BTN_START_ALL)],
            [KeyboardButton(BTN_PAUSE_ALL), KeyboardButton(BTN_CLOSE_ALL)],
            [KeyboardButton(BTN_HELP)],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def get_strategies_keyboard(
    strategy_states: Dict[str, bool],
) -> InlineKeyboardMarkup:
    """Build inline keyboard with Start/Pause buttons for individual strategies.

    Pure function — takes the strategy state mapping as an argument and
    does not reach into the runner. The mapping is
    ``{strategy_name: is_listening}``. An empty mapping yields a single
    "No strategies available" no-op button.

    The caller (``telegram_bot/handlers.py``) reads ``runner.strategies``
    once and passes the mapping in. This keeps the keyboard builder
    decoupled from the runner (T-022 cleanup: shrinks the
    ``telegram_bot → runner`` import edge and makes the function
    unit-testable without setting up a runner).
    """
    if not strategy_states:
        return InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("No strategies available", callback_data="noop")],
            ]
        )

    rows = []
    any_active = False
    any_paused = False

    for name, is_listening in strategy_states.items():
        is_active = bool(is_listening)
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
            [KeyboardButton(BTN_MAIN_STATS)],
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

    # Add bulk action buttons
    if positions:
        bulk_rows = []
        bulk_rows.append(
            InlineKeyboardButton(
                "❌ Close All Positions", callback_data="close_all_positions"
            )
        )
        # Check if any positions are profitable
        if any(pos.total_unrealized_pnl > 0 for pos in positions):
            bulk_rows.append(
                InlineKeyboardButton(
                    "💰 Close Profitable", callback_data="close_profitable_positions"
                )
            )
        rows.append(bulk_rows)

    # Add a refresh button
    rows.append(
        [InlineKeyboardButton("🔄 Refresh", callback_data="get_positions_menu")]
    )

    return InlineKeyboardMarkup(rows)


def get_status_keyboard() -> ReplyKeyboardMarkup:
    """Build reply keyboard for status submenu."""
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(BTN_BACK)],
            [KeyboardButton(BTN_STATUS_COLLECTOR)],
            [KeyboardButton(BTN_STATUS_STRATEGY), KeyboardButton(BTN_STATUS_RISK)],
            [KeyboardButton(BTN_STATUS_SCHEDULER)],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def get_discovery_universe_keyboard() -> InlineKeyboardMarkup:
    """Build inline keyboard for universe selection."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "Top 20 by volume", callback_data="discover:universe:top20"
                )
            ],
            [
                InlineKeyboardButton(
                    "Top 50 by volume", callback_data="discover:universe:top50"
                )
            ],
            [
                InlineKeyboardButton(
                    "Top 100 by volume", callback_data="discover:universe:top100"
                )
            ],
            [
                InlineKeyboardButton(
                    "Current symbols", callback_data="discover:universe:current"
                )
            ],
            [InlineKeyboardButton("❌ Cancel", callback_data="discover:cancel")],
        ]
    )


def get_discovery_results_keyboard(session) -> InlineKeyboardMarkup:
    """Build keyboard with pair toggle buttons and action buttons.

    Args:
        session: A DiscoverySession instance with results and selected_pairs.
    """
    rows = []
    for i, dp in enumerate(session.results):
        checkbox = "☑" if i in session.selected_pairs else "☐"
        label = (
            f"{checkbox} {dp.pair[0]}/{dp.pair[1]} "
            f"| c={dp.correlation:.2f} | hl={dp.half_life_hours:.1f}h"
        )
        rows.append([InlineKeyboardButton(label, callback_data=f"discover:toggle:{i}")])

    # Action row
    action_row = []
    if session.selected_pairs:
        action_row.append(
            InlineKeyboardButton("✅ Use Selected", callback_data="discover:confirm")
        )
    action_row.append(
        InlineKeyboardButton("🔄 Rescan", callback_data="discover:rescan")
    )
    action_row.append(
        InlineKeyboardButton("❌ Cancel", callback_data="discover:cancel")
    )
    rows.append(action_row)

    # Auto toggle row
    auto_label = "🤖 Auto: ON" if session.auto_select else "🤖 Auto: OFF"
    rows.append(
        [InlineKeyboardButton(auto_label, callback_data="discover:auto_toggle")]
    )

    return InlineKeyboardMarkup(rows)
