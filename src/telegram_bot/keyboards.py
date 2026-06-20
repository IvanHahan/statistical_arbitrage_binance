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
BTN_STATUS_PAIRS = "📋 Pairs"


def get_main_keyboard() -> ReplyKeyboardMarkup:
    """Build persistent reply keyboard for main actions.

    Per ADR-011: the image's mode (testnet/live) is selected at build
    time, not at runtime. The mode indicator + runtime switch are gone
    from the keyboard. To change modes, restart the other image.
    """
    return ReplyKeyboardMarkup(
        [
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
            [
                KeyboardButton(BTN_STATUS_SCHEDULER),
                KeyboardButton(BTN_STATUS_PAIRS),
            ],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def get_pairs_keyboard(
    pairs: list[tuple[str, str]],
) -> InlineKeyboardMarkup:
    """Build the inline keyboard for the Status → Pairs submenu (T-037).

    Each currently-active pair gets a `🚫 Invalidate <X>/<Y>` button
    that opens the two-tap confirm flow (see
    :func:`get_invalidate_confirm_keyboard`). A `🔄 Refresh` row at
    the bottom lets the operator re-read the strategy's pair list
    without leaving the submenu.

    An empty ``pairs`` list renders the single "No active pairs"
    no-op button (mirrors :func:`get_strategies_keyboard`).
    """
    if not pairs:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "No active pairs", callback_data="noop"
                    )
                ],
            ]
        )

    rows = []
    for sym_1, sym_2 in pairs:
        rows.append(
            [
                InlineKeyboardButton(
                    f"🚫 Invalidate {sym_1}/{sym_2}",
                    callback_data=f"invalidate:{sym_1}:{sym_2}",
                )
            ]
        )
    rows.append(
        [InlineKeyboardButton("🔄 Refresh", callback_data="pairs_refresh")]
    )
    return InlineKeyboardMarkup(rows)


def get_invalidate_confirm_keyboard(
    sym_1: str, sym_2: str
) -> InlineKeyboardMarkup:
    """Build the two-tap confirm keyboard for pair invalidation (T-037).

    Replaces the per-pair Invalidate row with `✅ Confirm` + `❌
    Cancel` buttons. The Confirm button fires the action (which
    ends up calling ``crud.invalidate_pair`` + publishing
    ``pairs:invalidate``); Cancel restores the original list.
    """
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Confirm",
                    callback_data=f"invalidate_confirm:{sym_1}:{sym_2}",
                ),
                InlineKeyboardButton(
                    "❌ Cancel",
                    callback_data=f"invalidate_cancel:{sym_1}:{sym_2}",
                ),
            ]
        ]
    )



