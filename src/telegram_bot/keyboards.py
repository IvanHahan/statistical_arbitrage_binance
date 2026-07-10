"""Keyboard builders for Telegram bot."""

from typing import Dict, NamedTuple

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
BTN_MAIN_STATS = "🏠 Main Statistics"
BTN_PER_STRATEGY_PNL = "📊 Per Strategy Stats"
BTN_PER_SYMBOL_PNL = "📈 Per Symbol Stats"

# Status submenu buttons
BTN_STATUS = "📡 Status"
BTN_STATUS_COLLECTOR = "📡 Collector"
BTN_STATUS_STRATEGY = "📊 Strategy"
BTN_STATUS_RISK = "🛡 Risk"
BTN_STATUS_SCHEDULER = "⏱ Scheduler"
BTN_STATUS_BASKETS = "📋 Baskets"

# Dry-run badge — pinned as the top row of every reply keyboard when
# ``ExecutionConfig.dry_run`` is on (ADR-015 D1). Mirrors the existing
# ``_dry_run_badge`` message-text prefix in ``handlers.py`` so the
# operator sees the "🧪 DRY-RUN" indicator both above the message
# (chat scrollback) and at the top of the bottom reply keyboard
# (visible at all times while the bot is the active keyboard).
BTN_DRY_RUN_BADGE = "🧪 DRY-RUN"


# Pause-level display strings (kept in sync with src.strategies.base_strategy
# PauseLevel values; this module does not import the strategy module to keep
# the keyboard module decoupled from the strategy — see ADR-014 D4).
PAUSE_LEVEL_NONE = "none"
PAUSE_LEVEL_ENTRIES = "entries"
PAUSE_LEVEL_ENTRIES_AND_EXITS = "entries_and_exits"

_PAUSE_LEVEL_LABELS: Dict[str, str] = {
    PAUSE_LEVEL_NONE: "Full",
    PAUSE_LEVEL_ENTRIES: "Entries paused",
    PAUSE_LEVEL_ENTRIES_AND_EXITS: "Entries+exits paused",
}


def pause_level_label(level: str) -> str:
    """Human-readable label for a pause-level string.

    Falls back to the raw value for unknown levels (defensive: future
    levels added to the strategy enum flow through here without a
    crash).
    """
    return _PAUSE_LEVEL_LABELS.get(level, str(level))


class StrategyState(NamedTuple):
    """Snapshot of a single strategy's lifecycle state for the keyboard.

    Built by :func:`_strategy_states` (handlers.py) once per call
    and passed to :func:`get_strategies_keyboard`. Keeps the keyboard
    builder a pure function with no runner / strategy imports
    (T-022 + ADR-014 D4 invariant).

    Fields:
        is_listening: ``True`` if the strategy's consumer is running
            (``start_listening()`` has been called and
            ``stop_listening()`` has not). When ``False`` the strategy
            is in the "⏹ Shut" state and the only useful action is
            "Start".
        pause_level: one of ``PAUSE_LEVEL_NONE`` / ``PAUSE_LEVEL_ENTRIES``
            / ``PAUSE_LEVEL_ENTRIES_AND_EXITS``. Only meaningful when
            ``is_listening`` is ``True``; the "Shut" state has the
            consumer off and the pause level is not observable.
    """

    is_listening: bool
    pause_level: str = PAUSE_LEVEL_NONE


def _dry_run_header_row(dry_run: bool) -> list:
    """Return the badge row for the top of a reply keyboard, or ``[]``
    when dry-run is off.

    Used by all reply-keyboard builders (``get_main_keyboard`` /
    ``get_statistics_keyboard`` / ``get_status_keyboard``) so the
    "🧪 DRY-RUN" indicator stays visible at the bottom of the chat
    no matter which reply menu the operator is in. Composes with the
    existing ``_dry_run_badge`` message-text prefix in ``handlers.py``
    (one surface for the chat scrollback, one surface for the pinned
    reply keyboard).

    Return type is intentionally ``list`` (un-typed) so the result
    spreads cleanly into the reply-keyboard rows via ``[*row, ...]``
    — pyrogram accepts the union for ``ReplyKeyboardMarkup.keyboard``.
    """
    if not dry_run:
        return []
    return [[KeyboardButton(BTN_DRY_RUN_BADGE)]]


def get_main_keyboard(dry_run: bool = False) -> ReplyKeyboardMarkup:
    """Build persistent reply keyboard for main actions.

    Per ADR-011: the image's mode (testnet/live) is selected at build
    time, not at runtime. The mode indicator + runtime switch are gone
    from the keyboard. To change modes, restart the other image.

    Per ADR-015 D1: when ``dry_run=True`` the keyboard gets a
    "🧪 DRY-RUN" header row at the top so the operator can confirm
    the mode at a glance while the bot is the active reply keyboard.
    """
    return ReplyKeyboardMarkup(
        [
            *_dry_run_header_row(dry_run),
            [KeyboardButton(BTN_POSITIONS), KeyboardButton(BTN_STRATEGIES)],
            [KeyboardButton(BTN_STATISTICS)],
            [KeyboardButton(BTN_STATUS), KeyboardButton(BTN_START_ALL)],
            [KeyboardButton(BTN_PAUSE_ALL), KeyboardButton(BTN_CLOSE_ALL)],
            [KeyboardButton(BTN_HELP)],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def get_strategies_keyboard(
    strategy_states: "Dict[str, StrategyState]",
) -> InlineKeyboardMarkup:
    """Build inline keyboard with Start / Pause / Resume buttons per strategy.

    Pure function — takes the strategy state mapping as an argument and
    does not reach into the runner. An empty mapping yields a single
    "No strategies available" no-op button.

    The caller (``telegram_bot/handlers.py``) reads ``runner.strategies``
    once and passes the mapping in (T-022 cleanup). The mapping value
    is a :class:`StrategyState` carrying both ``is_listening`` and the
    new ``pause_level`` (ADR-014 D4).

    Per-strategy button logic (ADR-014 D4):

    - ``is_listening=False`` → ``▶️ Start <name>`` (opens the
      :func:`get_strategy_start_submenu` via ``start_menu:<name>``;
      the operator picks entry+exit or exit-only before the consumer
      comes up).
    - ``is_listening=True, pause_level=NONE`` → ``⏸ Pause… <name>``
      (new ``pause_menu:<name>`` callback; opens the
      :func:`get_strategy_pause_submenu` submenu).
    - ``is_listening=True, pause_level=ENTRIES`` or
      ``ENTRIES_AND_EXITS`` → two buttons in one row: ``▶️ Resume
      <name>`` (new ``resume:<name>`` callback; sets
      ``pause_level=NONE``) and ``🔧 Change pause <name>`` (reopens
      the submenu).

    The bulk row at the bottom keeps its existing semantic
    ("Start all" / "Pause all" = full start / full stop) and is
    unchanged by ADR-014. Future work could expand the bulk row
    to a submenu; out of scope for T-038.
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

    for name, state in strategy_states.items():
        is_listening = bool(state.is_listening)
        any_active = any_active or is_listening
        any_paused = any_paused or (not is_listening)

        if not is_listening:
            # Fully shut: "Start" opens the start-mode submenu.
            rows.append(
                [InlineKeyboardButton(
                    f"▶️ Start {name}", callback_data=f"start_menu:{name}"
                )]
            )
        elif state.pause_level == PAUSE_LEVEL_NONE:
            # Consumer running, full operation: "Pause…" opens the submenu.
            rows.append(
                [
                    InlineKeyboardButton(
                        f"⏸ Pause… {name}", callback_data=f"pause_menu:{name}"
                    )
                ]
            )
        else:
            # Partial pause (ENTRIES or ENTRIES_AND_EXITS): show
            # "Resume" (back to NONE) and "Change pause" (reopen submenu).
            rows.append(
                [
                    InlineKeyboardButton(
                        f"▶️ Resume {name}", callback_data=f"resume:{name}"
                    ),
                    InlineKeyboardButton(
                        f"🔧 Change pause {name}",
                        callback_data=f"pause_menu:{name}",
                    ),
                ]
            )

    # Bulk row: unchanged from pre-T-038 (full start / full stop).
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


def get_strategy_start_submenu(strategy_name: str) -> InlineKeyboardMarkup:
    """Build the per-strategy start-mode submenu.

    Shown when the operator taps ``▶️ Start <name>`` on a fully shut
    strategy. Two explicit start modes plus a back row::

        [ ▶️ Entries + exits (full)     ]
        [ ▶️ Exit only (no new entries) ]
        [ 🔙 Back to strategies         ]

    Callbacks:

    - ``start_level:<name>:none`` — full operation (``PauseLevel.NONE``)
    - ``start_level:<name>:entries`` — exit-only (``PauseLevel.ENTRIES``)
    """
    rows = [
        [
            InlineKeyboardButton(
                "▶️ Entries + exits (full)",
                callback_data=f"start_level:{strategy_name}:{PAUSE_LEVEL_NONE}",
            )
        ],
        [
            InlineKeyboardButton(
                "▶️ Exit only (no new entries)",
                callback_data=f"start_level:{strategy_name}:{PAUSE_LEVEL_ENTRIES}",
            )
        ],
        [
            InlineKeyboardButton(
                "🔙 Back to strategies",
                callback_data="strategies_back",
            )
        ],
    ]
    return InlineKeyboardMarkup(rows)


def get_strategy_pause_submenu(
    strategy_name: str,
    current_level: str = PAUSE_LEVEL_NONE,
) -> InlineKeyboardMarkup:
    """Build the per-strategy pause submenu (ADR-014 D4).

    Three explicit pause options + a back row. There is no "Full" /
    "Resume" row in the submenu (operator's review: "there's no need
    in full. full is basically shutting"); the per-strategy "Resume"
    button in :func:`get_strategies_keyboard` is the natural "back to
    Full" surface.

    Layout::

        Current: <label>
        ─────────────────
        [ ⏸️ Pause new entries            ]
        [ ⏸️ Pause entries+exits           ]
        [ ⏹  Shut (stop consumer)         ]   ← two-tap confirm
        [ 🔙 Back                         ]

    The header always shows the current state so the operator can see
    where they are. The "Shut" row uses the two-tap confirm pattern
    (matches ``_handle_invalidate_confirm_callback`` and
    ``_handle_close_position_callback``; first tap swaps in a
    Confirm/Cancel row, second tap fires the action via the existing
    ``pause:<name>`` callback which is bound to
    :meth:`Runner.pause_strategy`).
    """
    rows = [
        [
            InlineKeyboardButton(
                f"Current: {pause_level_label(current_level)}",
                callback_data="noop",
            )
        ],
        [
            InlineKeyboardButton(
                "⏸️ Pause new entries",
                callback_data=f"pause_level:{strategy_name}:{PAUSE_LEVEL_ENTRIES}",
            )
        ],
        [
            InlineKeyboardButton(
                "⏸️ Pause entries+exits",
                callback_data=(
                    f"pause_level:{strategy_name}:{PAUSE_LEVEL_ENTRIES_AND_EXITS}"
                ),
            )
        ],
        [
            InlineKeyboardButton(
                "⏹  Shut (stop consumer)",
                callback_data=f"pause_shutdown:{strategy_name}",
            )
        ],
        [
            InlineKeyboardButton(
                "🔙 Back to strategies",
                callback_data="strategies_back",
            )
        ],
    ]
    return InlineKeyboardMarkup(rows)


def get_statistics_keyboard(dry_run: bool = False) -> ReplyKeyboardMarkup:
    """Build reply keyboard for statistics submenu.

    When ``dry_run=True`` the keyboard gets the "🧪 DRY-RUN" header
    row (ADR-015 D1) so the badge stays visible in the statistics
    submenu.
    """
    return ReplyKeyboardMarkup(
        [
            *_dry_run_header_row(dry_run),
            # Add your statistics buttons here
            [KeyboardButton(BTN_BACK)],
            [KeyboardButton(BTN_MAIN_STATS)],
            [KeyboardButton(BTN_PER_STRATEGY_PNL), KeyboardButton(BTN_PER_SYMBOL_PNL)],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def get_positions_keyboard(
    positions: list[Position], show_back: bool = False, strategy_name: str = "all"
) -> InlineKeyboardMarkup:
    """Build inline keyboard with close buttons for each position.

    When ``show_back=True`` an extra ``🔙 Back to strategies`` row
    is appended (used by the per-strategy and all-positions
    drill-down views). ``strategy_name`` is encoded in the bulk
    close callbacks so the confirmation/cancel handlers can
    restore the same view.
    """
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
                "❌ Close All Positions",
                callback_data=f"close_all_positions:{strategy_name}",
            )
        )
        # Check if any positions are profitable
        if any(pos.total_unrealized_pnl > 0 for pos in positions):
            bulk_rows.append(
                InlineKeyboardButton(
                    "💰 Close Profitable",
                    callback_data=f"close_profitable_positions:{strategy_name}",
                )
            )
        rows.append(bulk_rows)

    # Add a refresh button
    rows.append(
        [InlineKeyboardButton("🔄 Refresh", callback_data="get_positions_menu")]
    )

    if show_back:
        rows.append(
            [
                InlineKeyboardButton(
                    "🔙 Back to strategies", callback_data="pos_strategy_back"
                )
            ]
        )

    return InlineKeyboardMarkup(rows)


def get_positions_strategy_keyboard(strategies: list[str]) -> InlineKeyboardMarkup:
    """Build inline keyboard for the Positions submenu — per-strategy drill-down.

    One button per strategy with active positions, plus an ``All
    Positions`` shortcut and a ``Close All`` bulk action.
    """
    if not strategies:
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton("No active positions", callback_data="noop")]]
        )
    rows = []
    for name in sorted(strategies):
        rows.append(
            [InlineKeyboardButton(f"📊 {name}", callback_data=f"pos_strategy:{name}")]
        )
    rows.append(
        [InlineKeyboardButton("📋 All Positions", callback_data="pos_strategy:all")]
    )
    rows.append(
        [InlineKeyboardButton("❌ Close All", callback_data="close_all_positions:all")]
    )
    return InlineKeyboardMarkup(rows)


def get_close_all_confirm_keyboard(strategy_name: str = "all") -> InlineKeyboardMarkup:
    """Build the two-tap confirm keyboard for the "Close All Positions" action.

    First tap on the bulk "Close All Positions" button in the
    positions window swaps the message in for this confirm/cancel
    keyboard; the second tap (Confirm) fires ``TradeManager.close_all_positions``.
    """
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Confirm",
                    callback_data=f"close_all_positions_confirm:{strategy_name}",
                ),
                InlineKeyboardButton(
                    "❌ Cancel",
                    callback_data=f"close_all_positions_cancel:{strategy_name}",
                ),
            ]
        ]
    )


def get_close_profitable_confirm_keyboard(
    strategy_name: str = "all",
) -> InlineKeyboardMarkup:
    """Build the two-tap confirm keyboard for the "Close Profitable" action.

    First tap on the "💰 Close Profitable" button swaps the message
    in for this confirm/cancel keyboard; the second tap (Confirm) fires
    ``TradeManager.close_profitable_positions``.
    """
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Confirm",
                    callback_data=f"close_profitable_positions_confirm:{strategy_name}",
                ),
                InlineKeyboardButton(
                    "❌ Cancel",
                    callback_data=f"close_profitable_positions_cancel:{strategy_name}",
                ),
            ]
        ]
    )


def get_close_position_confirm_keyboard(position_id: str) -> InlineKeyboardMarkup:
    """Build the two-tap confirm keyboard for a single-position close.

    First tap on a per-position "❌ Close ..." button swaps the
    message in for this confirm/cancel keyboard; the second tap
    (Confirm) fires ``TradeManager.close_position(position_id)``.
    """
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Confirm",
                    callback_data=f"close_pos_confirm:{position_id}",
                ),
                InlineKeyboardButton(
                    "❌ Cancel",
                    callback_data=f"close_pos_cancel:{position_id}",
                ),
            ]
        ]
    )


def get_status_keyboard(dry_run: bool = False) -> ReplyKeyboardMarkup:
    """Build reply keyboard for status submenu.

    When ``dry_run=True`` the keyboard gets the "🧪 DRY-RUN" header
    row (ADR-015 D1) so the badge stays visible in the status
    submenu.
    """
    return ReplyKeyboardMarkup(
        [
            *_dry_run_header_row(dry_run),
            [KeyboardButton(BTN_BACK)],
            [KeyboardButton(BTN_STATUS_COLLECTOR)],
            [KeyboardButton(BTN_STATUS_STRATEGY), KeyboardButton(BTN_STATUS_RISK)],
            [
                KeyboardButton(BTN_STATUS_SCHEDULER),
                KeyboardButton(BTN_STATUS_BASKETS),
            ],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def get_shutdown_confirm_keyboard(strategy_name: str) -> InlineKeyboardMarkup:
    """Build the two-tap confirm keyboard for the "⏹ Shut" action (ADR-014 D4).

    First tap on "⏹ Shut (stop consumer)" in the
    :func:`get_strategy_pause_submenu` swaps the row in for this
    confirm keyboard; second tap (Confirm) fires
    :meth:`Runner.pause_strategy` which calls
    :meth:`BaseStrategy.stop_listening` + pauses the basket-discovery
    job. Cancel restores the original pause submenu.
    """
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Confirm shut",
                    callback_data=f"pause_shutdown_confirm:{strategy_name}",
                ),
                InlineKeyboardButton(
                    "❌ Cancel",
                    callback_data=f"pause_shutdown_cancel:{strategy_name}",
                ),
            ]
        ]
    )


def get_strategy_status_keyboard(
    strategies: dict,
) -> InlineKeyboardMarkup:
    """Build inline keyboard for Status > Strategy submenu.

    One button per strategy with a green/red emoji prefix. Tapping a
    strategy shows its detailed status via ``stat_status:<name>``
    callback.
    """
    if not strategies:
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton("No strategies", callback_data="noop")]]
        )
    rows = []
    for name, strat in sorted(strategies.items()):
        is_listening = bool(getattr(strat, "is_listening", False))
        emoji = "🟢" if is_listening else "🔴"
        rows.append(
            [
                InlineKeyboardButton(
                    f"{emoji} {name}", callback_data=f"stat_status:{name}"
                )
            ]
        )
    return InlineKeyboardMarkup(rows)


def get_strategy_status_back_keyboard() -> InlineKeyboardMarkup:
    """Inline keyboard with a single 'Back to strategies' button."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "🔙 Back to strategies", callback_data="stat_status_back"
                )
            ]
        ]
    )


def get_baskets_status_keyboard(has_active_baskets: bool) -> InlineKeyboardMarkup:
    """Inline keyboard for Status → Baskets submenu.

    When ``has_active_baskets`` is False the invalidate button is omitted
    so the operator cannot fire a no-op invalidation.
    """
    rows: list[list[InlineKeyboardButton]] = []
    if has_active_baskets:
        rows.append(
            [
                InlineKeyboardButton(
                    "🚫 Invalidate All Baskets",
                    callback_data="invalidate_all_baskets",
                )
            ]
        )
    rows.append(
        [InlineKeyboardButton("🔄 Refresh", callback_data="baskets_status_refresh")]
    )
    return InlineKeyboardMarkup(rows)


def get_invalidate_all_baskets_confirm_keyboard() -> InlineKeyboardMarkup:
    """Two-tap confirm keyboard for invalidating all active baskets."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Confirm invalidate all",
                    callback_data="invalidate_all_baskets_confirm",
                ),
                InlineKeyboardButton(
                    "❌ Cancel",
                    callback_data="invalidate_all_baskets_cancel",
                ),
            ]
        ]
    )
