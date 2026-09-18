"""Keyboard builders for Telegram bot."""

from typing import Dict, NamedTuple

from pyrogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from src.domain import Position
from src.jobs.base import JobState

# Persistent keyboard button texts (main reply keyboard)
BTN_POSITIONS = "📊 Positions"
BTN_STATISTICS = "📈 Statistics"
BTN_SERVICES = "🧩 Services"
BTN_JOBS = "⏱ Jobs"
BTN_STRATEGIES = "📋 Strategies"

# Kept for slash-command / cached-keyboard compatibility (not on main keyboard)
BTN_CLOSE_ALL = "❌ Close All"
BTN_HELP = "❓ Help"
BTN_BACK = "🔙 Back"
BTN_MAIN_STATS = "🏠 Main Statistics"
BTN_PER_STRATEGY_PNL = "📊 Per Strategy Stats"
BTN_PER_SYMBOL_PNL = "📈 Per Symbol Stats"

# Legacy Status submenu buttons (still handled if an old reply keyboard is cached)
BTN_STATUS = "📡 Status"
BTN_STATUS_COLLECTOR = "📡 Collector"
BTN_STATUS_STRATEGY = "📊 Strategy"
BTN_STATUS_RISK = "🛡 Risk"
BTN_STATUS_SCHEDULER = "⏱ Scheduler"
BTN_STATUS_SERVICES = BTN_SERVICES
BTN_STATUS_JOBS = BTN_JOBS
BTN_STATUS_BASKETS = "📋 Baskets"

# Dry-run badge — pinned as the top row of every reply keyboard when
# ``ExecutionConfig.dry_run`` is on (ADR-015 D1). Mirrors the existing
# ``_dry_run_badge`` message-text prefix in ``handlers.py`` so the
# operator sees the "🧪 DRY-RUN" indicator both above the message
# (chat scrollback) and at the top of the bottom reply keyboard
# (visible at all times while the bot is the active keyboard).
BTN_DRY_RUN_BADGE = "🧪 DRY-RUN"


# Running-mode display strings (kept in sync with
# ``src.strategies.strategy``; this module stays decoupled from
# strategy imports for the keyboard builder).
RUNNING_MODE_FULL = "full"
RUNNING_MODE_EXIT_ONLY = "exit_only"

# Backward-compatible aliases for callback strings in flight.
PAUSE_LEVEL_NONE = RUNNING_MODE_FULL
PAUSE_LEVEL_ENTRIES = RUNNING_MODE_EXIT_ONLY

_RUNNING_MODE_LABELS: Dict[str, str] = {
    RUNNING_MODE_FULL: "Full",
    RUNNING_MODE_EXIT_ONLY: "Exit only",
}


def running_mode_label(mode: str) -> str:
    """Human-readable label for a running-mode string."""
    return _RUNNING_MODE_LABELS.get(mode, str(mode))


def pause_level_label(level: str) -> str:
    """Backward-compatible alias for :func:`running_mode_label`."""
    legacy = {
        "none": RUNNING_MODE_FULL,
        "entries": RUNNING_MODE_EXIT_ONLY,
        "entries_and_exits": RUNNING_MODE_EXIT_ONLY,
    }
    return running_mode_label(legacy.get(level, level))


class StrategyState(NamedTuple):
    """Snapshot of a single strategy's lifecycle state for the keyboard."""

    is_listening: bool
    running_mode: str = RUNNING_MODE_FULL
    session_blocked: bool = False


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

    Layout (operator IA overhaul)::

        Positions | Statistics
        Services  | Jobs
        Strategies

    Per ADR-011: the image's mode (testnet/live) is selected at build
    time, not at runtime. The mode indicator + runtime switch are gone
    from the keyboard. To change modes, restart the other image.

    Per ADR-015 D1: when ``dry_run=True`` the keyboard gets a
    "🧪 DRY-RUN" header row at the top so the operator can confirm
    the mode at a glance while the bot is the active reply keyboard.

    Close All / Help / Status live off the slash commands (and residual
    handlers for cached old keyboards). Baskets parks under Strategies
    (inline); Collector / Risk park under Services (inline).
    """
    return ReplyKeyboardMarkup(
        [
            *_dry_run_header_row(dry_run),
            [KeyboardButton(BTN_POSITIONS), KeyboardButton(BTN_STATISTICS)],
            [KeyboardButton(BTN_SERVICES), KeyboardButton(BTN_JOBS)],
            [KeyboardButton(BTN_STRATEGIES)],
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

    Per-strategy start/pause/stop is handled via each strategy's own row.
    """
    if not strategy_states:
        return InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("No strategies available", callback_data="noop")],
            ]
        )

    rows = []

    for name, state in strategy_states.items():
        is_listening = bool(state.is_listening)

        if not is_listening:
            # Fully shut: "Start" opens the start-mode submenu.
            rows.append(
                [InlineKeyboardButton(
                    f"▶️ Start {name}", callback_data=f"start_menu:{name}"
                )]
            )
        elif state.running_mode == RUNNING_MODE_FULL:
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

    return InlineKeyboardMarkup(rows)


def get_strategy_start_submenu(strategy_name: str) -> InlineKeyboardMarkup:
    """Build the per-strategy start-mode submenu.

    Shown when the operator taps ``▶️ Start <name>`` on a fully shut
    strategy. Two explicit start modes plus a back row::

        [ ▶️ Entries + exits (full)     ]
        [ ▶️ Exit only (no new entries) ]
        [ 🔙 Back to strategies         ]

    Callbacks:

    - ``start_level:<name>:full`` — full operation (entries + exits)
    - ``start_level:<name>:exit_only`` — exit-only (no new entries)
    """
    rows = [
        [
            InlineKeyboardButton(
                "▶️ Entries + exits (full)",
                callback_data=f"start_level:{strategy_name}:{RUNNING_MODE_FULL}",
            )
        ],
        [
            InlineKeyboardButton(
                "▶️ Exit only (no new entries)",
                callback_data=f"start_level:{strategy_name}:{RUNNING_MODE_EXIT_ONLY}",
            )
        ],
        [
            InlineKeyboardButton(
                "🔙 Back to strategies",
                callback_data="stat_status_back",
            )
        ],
    ]
    return InlineKeyboardMarkup(rows)


def get_strategy_pause_submenu(
    strategy_name: str,
    current_mode: str = RUNNING_MODE_FULL,
) -> InlineKeyboardMarkup:
    """Build the per-strategy running-mode submenu."""
    rows = [
        [
            InlineKeyboardButton(
                f"Current: {running_mode_label(current_mode)}",
                callback_data="noop",
            )
        ],
        [
            InlineKeyboardButton(
                "▶️ Full (entries + exits)",
                callback_data=f"running_mode:{strategy_name}:{RUNNING_MODE_FULL}",
            )
        ],
        [
            InlineKeyboardButton(
                "⏸️ Exit only (no new entries)",
                callback_data=(
                    f"running_mode:{strategy_name}:{RUNNING_MODE_EXIT_ONLY}"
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
                callback_data="stat_status_back",
            )
        ],
    ]
    return InlineKeyboardMarkup(rows)


def get_statistics_keyboard(dry_run: bool = False) -> InlineKeyboardMarkup:
    """Inline keyboard for Statistics — main reply keyboard stays put.

    ``dry_run`` is accepted for call-site compatibility; the dry-run
    badge lives on the persistent main reply keyboard (ADR-015 D1).
    """
    del dry_run  # unused — badge is on the main reply keyboard
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "🏠 Main Statistics",
                    callback_data="stats_main",
                )
            ],
            [
                InlineKeyboardButton(
                    "📊 Per Strategy",
                    callback_data="stats_strategy",
                ),
                InlineKeyboardButton(
                    "📈 Per Symbol",
                    callback_data="stats_symbol",
                ),
            ],
        ]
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

    # Refresh re-opens the same strategy view (not the selection menu).
    rows.append(
        [
            InlineKeyboardButton(
                "🔄 Refresh",
                callback_data=f"pos_strategy:{strategy_name}",
            )
        ]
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
                KeyboardButton(BTN_STATUS_SERVICES),
                KeyboardButton(BTN_STATUS_JOBS),
            ],
            [KeyboardButton(BTN_STATUS_BASKETS)],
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
    :meth:`Strategy.stop_listening` + pauses the basket-discovery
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
    strategy_states: Dict[str, StrategyState],
) -> InlineKeyboardMarkup:
    """Inline keyboard for Strategies — same shape as Services.

    Each strategy gets a label row plus an action row::

        🟢 basket_strategy_3
        [⏹ Stop] [📊 Status]
        🔴 pairs
        [▶ Start] [📊 Status]
        ...
        [📋 Baskets] [🔄 Refresh]

    Stopped → ``▶ Start`` opens :func:`get_strategy_start_submenu`
    (full vs exit-only). Running → ``⏹ Stop``. Status drills into
    per-strategy detail.
    """
    rows: list[list[InlineKeyboardButton]] = []
    if not strategy_states:
        rows.append(
            [InlineKeyboardButton("No strategies", callback_data="noop")]
        )
    else:
        for name, state in sorted(strategy_states.items()):
            is_listening = bool(state.is_listening)
            if is_listening and state.session_blocked:
                emoji = "🟠"
                label = f"{emoji} {name} (market hours)"
            elif is_listening and state.running_mode == RUNNING_MODE_EXIT_ONLY:
                emoji = "🟡"
                label = f"{emoji} {name}"
            else:
                emoji = "🟢" if is_listening else "🔴"
                label = f"{emoji} {name}"

            rows.append(
                [
                    InlineKeyboardButton(
                        label,
                        callback_data=f"stat_status:{name}",
                    )
                ]
            )
            if is_listening:
                action = InlineKeyboardButton(
                    "⏹ Stop",
                    callback_data=f"pause:{name}",
                )
            else:
                action = InlineKeyboardButton(
                    "▶ Start",
                    callback_data=f"start_menu:{name}",
                )
            rows.append(
                [
                    action,
                    InlineKeyboardButton(
                        "📊 Status",
                        callback_data=f"stat_status:{name}",
                    ),
                ]
            )

    rows.append(
        [
            InlineKeyboardButton(
                "📋 Baskets",
                callback_data="strategies_baskets",
            ),
            InlineKeyboardButton(
                "🔄 Refresh",
                callback_data="strategies_status_refresh",
            ),
        ]
    )
    return InlineKeyboardMarkup(rows)


def get_strategy_status_back_keyboard() -> InlineKeyboardMarkup:
    """Inline keyboard with a single 'Back to strategy list' button."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "🔙 Back to strategy list",
                    callback_data="stat_status_back",
                )
            ]
        ]
    )


def get_baskets_status_keyboard(has_active_baskets: bool) -> InlineKeyboardMarkup:
    """Inline keyboard for Strategies → Baskets submenu.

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
        [
            InlineKeyboardButton(
                "🔙 Back to strategies",
                callback_data="stat_status_back",
            ),
            InlineKeyboardButton(
                "🔄 Refresh",
                callback_data="baskets_status_refresh",
            ),
        ]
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


def _service_is_running(state: str) -> bool:
    """True for any live lifecycle state, including custom ``RUNNING_*`` modes."""
    return state == "STARTING" or state.startswith("RUNNING")


def get_services_status_keyboard(snapshots) -> InlineKeyboardMarkup:
    """Inline keyboard for Services — main reply keyboard stays put.

    Each registered service gets a label row plus an action row::

        🟢 Redis
        [⏹ Stop] [📊 Status]
        🔴 Postgres
        [▶ Start] [📊 Status]
        ...
        [🔄 Refresh]

    Start / Stop is one button that flips with the current state; Status
    drills into that service's detail view.
    """
    rows: list[list[InlineKeyboardButton]] = []
    for snap in snapshots:
        running = _service_is_running(snap.state)
        emoji = "🟢" if running else "🔴"
        rows.append(
            [
                InlineKeyboardButton(
                    f"{emoji} {snap.name}",
                    callback_data=f"svc_status:{snap.service_id}",
                )
            ]
        )
        if running:
            action = InlineKeyboardButton(
                "⏹ Stop",
                callback_data=f"svc_stop:{snap.service_id}",
            )
        else:
            action = InlineKeyboardButton(
                "▶ Start",
                callback_data=f"svc_start:{snap.service_id}",
            )
        rows.append(
            [
                action,
                InlineKeyboardButton(
                    "📊 Status",
                    callback_data=f"svc_status:{snap.service_id}",
                ),
            ]
        )
    if not snapshots:
        rows.append(
            [InlineKeyboardButton("No services registered", callback_data="noop")]
        )
    rows.append(
        [InlineKeyboardButton("🔄 Refresh", callback_data="services_status_refresh")]
    )
    return InlineKeyboardMarkup(rows)


def get_services_detail_back_keyboard() -> InlineKeyboardMarkup:
    """Inline keyboard to return from a per-service detail to Services."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "🔙 Back to services",
                    callback_data="services_status_refresh",
                )
            ]
        ]
    )


def _job_short_label(job_id: str) -> str:
    if ":" in job_id:
        return job_id.split(":", 1)[1][:18]
    return job_id[:18]


_JOB_STATE_EMOJI: Dict[JobState, str] = {
    JobState.IDLE: "⚪",
    JobState.RUNNING: "🟢",
    JobState.PAUSED: "🟡",
    JobState.BLOCKED: "🟠",
    JobState.BLOCKED_STRATEGY: "🟠",
    JobState.BLOCKED_ACTIVE: "🔵",
    JobState.BLOCKED_MARKET_HOURS: "🟤",
}


def job_state_emoji(state: JobState | str) -> str:
    """Emoji for a scheduler job lifecycle state."""
    if isinstance(state, JobState):
        return _JOB_STATE_EMOJI.get(state, "⚪")
    try:
        return _JOB_STATE_EMOJI.get(JobState(state), "⚪")
    except ValueError:
        return "⚪"


def get_jobs_status_keyboard(jobs) -> InlineKeyboardMarkup:
    """Inline keyboard for Jobs: pause/resume toggle + run-now per job."""
    rows: list[list[InlineKeyboardButton]] = []
    for job in jobs:
        emoji = job_state_emoji(job.state)
        label = _job_short_label(job.job_id)
        if job.is_paused:
            toggle = InlineKeyboardButton(
                f"{emoji} ▶ {label}",
                callback_data=f"job_resume:{job.job_id}",
            )
        else:
            toggle = InlineKeyboardButton(
                f"{emoji} ⏸ {label}",
                callback_data=f"job_pause:{job.job_id}",
            )
        rows.append(
            [
                toggle,
                InlineKeyboardButton(
                    "⚡",
                    callback_data=f"job_run:{job.job_id}",
                ),
            ]
        )
    rows.append(
        [InlineKeyboardButton("🔄 Refresh", callback_data="jobs_status_refresh")]
    )
    return InlineKeyboardMarkup(rows)
