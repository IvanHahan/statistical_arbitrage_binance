"""Unit tests for ``src/telegram_bot/keyboards.py``.

Covers the ``get_strategies_keyboard`` pure function (T-022 cleanup):
the function takes a ``{strategy_name: StrategyState}`` mapping and
returns a Telegram inline keyboard. The runner service locator is
gone; the function is unit-testable without any runner setup.

T-037 adds ``get_pairs_keyboard`` + ``get_invalidate_confirm_keyboard``
for the Status → Pairs submenu (ADR-013 D1) and the two-tap
confirm flow (ADR-013 D4).

T-038 expands ``get_strategies_keyboard`` to take a richer
``StrategyState(is_listening, pause_level)`` shape (ADR-014 D4) and
adds ``get_strategy_pause_submenu`` + ``get_shutdown_confirm_keyboard``
for the per-strategy pause submenu and the "⏹ Shut" two-tap confirm.
"""

from src.telegram_bot.keyboards import (
    BTN_DRY_RUN_BADGE,
    BTN_STATUS_PAIRS,
    BTN_STATUS_SCHEDULER,
    PAUSE_LEVEL_ENTRIES,
    PAUSE_LEVEL_ENTRIES_AND_EXITS,
    PAUSE_LEVEL_NONE,
    StrategyState,
    get_invalidate_confirm_keyboard,
    get_main_keyboard,
    get_pairs_keyboard,
    get_shutdown_confirm_keyboard,
    get_statistics_keyboard,
    get_status_keyboard,
    get_strategy_pause_submenu,
    get_strategies_keyboard,
    pause_level_label,
)


def _button_texts(markup):
    """Flatten the inline keyboard to a list of button labels."""
    return [btn.text for row in markup.inline_keyboard for btn in row]


def _callback_data(markup):
    """Flatten the inline keyboard to a list of callback_data strings."""
    return [btn.callback_data for row in markup.inline_keyboard for btn in row]


def _reply_rows(markup):
    """Return the reply keyboard's rows as a list of button-text lists.

    ReplyKeyboardMarkup exposes ``markup.keyboard`` as a list of
    rows of KeyboardButton objects; flatten to text lists so tests
    can assert on labels without depending on pyrogram internals.
    """
    return [[btn.text for btn in row] for row in markup.keyboard]


# Convenience constructors for the new StrategyState shape.


def _active(level: str = PAUSE_LEVEL_NONE) -> StrategyState:
    return StrategyState(is_listening=True, pause_level=level)


def _shut() -> StrategyState:
    return StrategyState(is_listening=False, pause_level=PAUSE_LEVEL_NONE)


def test_empty_mapping_returns_no_strategies_noop_button():
    """An empty mapping renders the single 'No strategies available'
    no-op button — preserves the pre-T-022 contract."""
    markup = get_strategies_keyboard({})
    texts = _button_texts(markup)
    data = _callback_data(markup)

    assert texts == ["No strategies available"]
    assert data == ["noop"]


def test_single_active_strategy_renders_pause_menu_button():
    """T-038 / ADR-014 D4: a single active + full-operation strategy
    gets a '⏸ Pause… <name>' button that opens the pause submenu
    (callback ``pause_menu:<name>``)."""
    markup = get_strategies_keyboard({"pairs": _active()})
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "pause_menu:pairs" in data
    assert "⏸ Pause… pairs" in texts
    # The old "pause:<name>" callback (full stop) is no longer the
    # default — the operator must go through the submenu.
    assert "pause:pairs" not in data


def test_single_paused_strategy_renders_start_button():
    """A single fully-shut strategy gets a '▶️ Start <name>' button
    with callback ``start:<name>`` (existing pre-T-038 behavior)."""
    markup = get_strategies_keyboard({"trend": _shut()})
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "start:trend" in data
    assert "▶️ Start trend" in texts


def test_entries_paused_strategy_renders_resume_and_change_pause():
    """T-038 / ADR-014 D4: a strategy in ``PauseLevel.ENTRIES`` gets
    TWO buttons: ``▶️ Resume <name>`` (callback ``resume:<name>``) and
    ``🔧 Change pause <name>`` (callback ``pause_menu:<name>``)."""
    markup = get_strategies_keyboard(
        {"pairs": _active(PAUSE_LEVEL_ENTRIES)}
    )
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "resume:pairs" in data
    assert "pause_menu:pairs" in data
    assert "▶️ Resume pairs" in texts
    assert "🔧 Change pause pairs" in texts


def test_entries_and_exits_paused_strategy_renders_resume_and_change_pause():
    """T-038 / ADR-014 D4: a strategy in
    ``PauseLevel.ENTRIES_AND_EXITS`` also gets the Resume + Change
    pause row (the operator can switch from passive to close-only
    without first resuming to full)."""
    markup = get_strategies_keyboard(
        {"pairs": _active(PAUSE_LEVEL_ENTRIES_AND_EXITS)}
    )
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "resume:pairs" in data
    assert "pause_menu:pairs" in data
    assert "▶️ Resume pairs" in texts
    assert "🔧 Change pause pairs" in texts


def test_mixed_active_and_paused_renders_bulk_pause_and_start():
    """When at least one strategy is active and at least one is shut,
    the bulk row contains both 'Start all' and 'Pause all' buttons
    (unchanged from pre-T-038)."""
    markup = get_strategies_keyboard(
        {"pairs": _active(), "trend": _shut(), "llm": _active()}
    )
    data = _callback_data(markup)

    assert "start_all" in data
    assert "pause_all" in data


def test_all_paused_renders_only_start_all():
    """If every strategy is fully shut, the bulk row offers only
    'Start all' (no 'Pause all' button — would be a no-op)."""
    markup = get_strategies_keyboard({"a": _shut(), "b": _shut()})
    data = _callback_data(markup)

    assert "start_all" in data
    assert "pause_all" not in data


def test_all_active_renders_only_pause_all():
    """If every strategy is active (any pause level), the bulk row
    offers only 'Pause all' (full stop — unchanged from pre-T-038)."""
    markup = get_strategies_keyboard(
        {"a": _active(), "b": _active(PAUSE_LEVEL_ENTRIES)}
    )
    data = _callback_data(markup)

    assert "pause_all" in data
    assert "start_all" not in data


def test_per_strategy_buttons_in_input_order():
    """The per-strategy section has one row per strategy in
    input-iteration order. The row width is 1 for fully-shut / full-
    operation strategies, and 2 for partial-pause strategies."""
    markup = get_strategies_keyboard(
        {
            "first": _active(),
            "second": _shut(),
            "third": _active(PAUSE_LEVEL_ENTRIES),
        }
    )
    rows = markup.inline_keyboard

    # Last row is the bulk row (Start all / Pause all). The first
    # three rows are per-strategy.
    per_strategy_rows = rows[:-1]
    assert len(per_strategy_rows) == 3
    assert len(per_strategy_rows[0]) == 1
    assert len(per_strategy_rows[1]) == 1
    assert len(per_strategy_rows[2]) == 2  # Resume + Change pause


def test_button_text_matches_state():
    """Per-strategy button text reflects the *desired next* action
    (a user clicking it will toggle the strategy toward that state)."""
    markup = get_strategies_keyboard(
        {"active_one": _active(), "paused_one": _shut()}
    )
    texts = _button_texts(markup)

    assert "⏸ Pause… active_one" in texts
    assert "▶️ Start paused_one" in texts


def test_status_keyboard_includes_scheduler_button():
    """The status submenu includes the new Scheduler button."""
    markup = get_status_keyboard()
    texts = [btn.text for row in markup.keyboard for btn in row]
    assert BTN_STATUS_SCHEDULER in texts


def test_status_keyboard_includes_pairs_button():
    """T-037 / ADR-013 D1: the status submenu includes the new
    `📋 Pairs` button next to Scheduler so the operator can
    manage pair lifecycle from the same submenu."""
    markup = get_status_keyboard()
    texts = [btn.text for row in markup.keyboard for btn in row]
    assert BTN_STATUS_PAIRS in texts


def test_pairs_keyboard_renders_invalidate_button_per_pair():
    """Each active pair gets a `🚫 Invalidate` button with
    callback_data `invalidate:<sym1>:<sym2>`."""
    pairs = [
        ("BTCUSDT", "ETHUSDT"),
        ("SOLUSDT", "ADAUSDT"),
    ]
    markup = get_pairs_keyboard(pairs)
    data = _callback_data(markup)
    texts = _button_texts(markup)
    assert "invalidate:BTCUSDT:ETHUSDT" in data
    assert "invalidate:SOLUSDT:ADAUSDT" in data
    assert "🚫 Invalidate BTCUSDT/ETHUSDT" in texts
    assert "🚫 Invalidate SOLUSDT/ADAUSDT" in texts


def test_pairs_keyboard_renders_refresh_row():
    """A `🔄 Refresh` row is appended so the operator can re-read
    the strategy's pair list without leaving the submenu."""
    pairs = [("BTCUSDT", "ETHUSDT")]
    markup = get_pairs_keyboard(pairs)
    data = _callback_data(markup)
    assert "pairs_refresh" in data


def test_pairs_keyboard_empty_list_renders_noop():
    """An empty pair list renders a single no-op button so the
    submenu never shows a blank keyboard (matches the
    ``get_strategies_keyboard`` empty-mapping contract)."""
    markup = get_pairs_keyboard([])
    data = _callback_data(markup)
    texts = _button_texts(markup)
    assert data == ["noop"]
    assert texts == ["No active pairs"]


def test_invalidate_confirm_keyboard_renders_confirm_and_cancel():
    """T-037 D4: the two-tap confirm keyboard has `✅ Confirm`
    (callback `invalidate_confirm:<X>:<Y>`) + `❌ Cancel`
    (callback `invalidate_cancel:<X>:<Y>`)."""
    markup = get_invalidate_confirm_keyboard("BTCUSDT", "ETHUSDT")
    data = _callback_data(markup)
    texts = _button_texts(markup)
    assert "invalidate_confirm:BTCUSDT:ETHUSDT" in data
    assert "invalidate_cancel:BTCUSDT:ETHUSDT" in data
    assert "✅ Confirm" in texts
    assert "❌ Cancel" in texts


# ---------------------------------------------------------------------------
# T-038: pause submenu + shut confirm keyboard
# ---------------------------------------------------------------------------


def test_pause_submenu_renders_current_state_header():
    """The submenu header always shows the current pause level so
    the operator can see where they are (ADR-014 D4)."""
    markup = get_strategy_pause_submenu("pairs", PAUSE_LEVEL_ENTRIES)
    texts = _button_texts(markup)

    assert "Current: Entries paused" in texts


def test_pause_submenu_renders_three_explicit_pause_buttons():
    """The submenu renders the three explicit pause options:
    pause entries / pause entries+exits / shut. No "Full" / "Resume"
    row in the submenu (operator's review; the per-strategy Resume
    button in the strategies keyboard is the "back to Full" surface)."""
    markup = get_strategy_pause_submenu("pairs")
    data = _callback_data(markup)
    texts = _button_texts(markup)

    # The two partial-pause buttons + the shut button.
    assert f"pause_level:pairs:{PAUSE_LEVEL_ENTRIES}" in data
    assert f"pause_level:pairs:{PAUSE_LEVEL_ENTRIES_AND_EXITS}" in data
    assert "pause_shutdown:pairs" in data
    # No "Resume" / "Full" row in the submenu.
    assert "resume:pairs" not in data
    assert "pause:pairs" not in data  # The old "shut" callback is gated by the confirm keyboard.
    # Button labels.
    assert "⏸️ Pause new entries" in texts
    assert "⏸️ Pause entries+exits" in texts
    assert "⏹  Shut (stop consumer)" in texts
    assert "🔙 Back to strategies" in texts


def test_pause_submenu_default_current_level_is_full():
    """When the submenu is opened without an explicit current level
    (e.g. a fresh strategy), the header shows 'Full'."""
    markup = get_strategy_pause_submenu("pairs")
    texts = _button_texts(markup)

    assert "Current: Full" in texts


def test_shutdown_confirm_keyboard_renders_confirm_and_cancel():
    """The two-tap "Shut" confirm keyboard has `✅ Confirm shut`
    (callback ``pause_shutdown_confirm:<name>``) + `❌ Cancel`
    (callback ``pause_shutdown_cancel:<name>``)."""
    markup = get_shutdown_confirm_keyboard("pairs")
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "pause_shutdown_confirm:pairs" in data
    assert "pause_shutdown_cancel:pairs" in data
    assert "✅ Confirm shut" in texts
    assert "❌ Cancel" in texts


def test_pause_level_label_known_levels():
    """Known pause-level strings map to human-readable labels."""
    assert pause_level_label(PAUSE_LEVEL_NONE) == "Full"
    assert pause_level_label(PAUSE_LEVEL_ENTRIES) == "Entries paused"
    assert (
        pause_level_label(PAUSE_LEVEL_ENTRIES_AND_EXITS) == "Entries+exits paused"
    )


def test_pause_level_label_unknown_level_returns_raw_value():
    """An unknown pause-level string is returned as-is (defensive:
    a future level added to the strategy enum flows through here
    without a crash)."""
    assert pause_level_label("future_level") == "future_level"


def test_function_does_not_import_runner():
    """Static guard: the keyboard module must not import ``src.runner``.

    The T-022 cleanup shrinks the ``telegram_bot → runner`` import edge
    by making ``get_strategies_keyboard`` a pure function. A future
    change that re-introduces the service-locator pattern would break
    this invariant and is caught by this test.
    """
    import src.telegram_bot.keyboards as keyboards

    runner_names = {"get_runner", "Runner", "runner"}
    public = {n for n in dir(keyboards) if not n.startswith("_")}
    assert not (
        runner_names & public
    ), f"keyboards module re-exports runner symbols: {runner_names & public}"


def test_keyboards_module_does_not_import_pair_strategy():
    """Static guard: the keyboard module must not import the strategy
    module. The pause-level strings are kept in sync by a comment
    and by ``test_pause_level_label_known_levels``; reaching into
    the strategy module would couple the keyboard to the strategy
    and break the pure-function contract (ADR-014 D4 invariant).
    """
    import src.telegram_bot.keyboards as keyboards

    src = open(keyboards.__file__).read()
    assert "from src.strategies" not in src
    assert "import src.strategies" not in src


# ---------------------------------------------------------------------------
# Dry-run badge row (T-039; ADR-015 D1)
# ---------------------------------------------------------------------------
#
# ``get_main_keyboard`` / ``get_statistics_keyboard`` / ``get_status_keyboard``
# accept a ``dry_run: bool = False`` flag. When ``True`` the keyboard
# gets a top row with the ``BTN_DRY_RUN_BADGE`` label ("🧪 DRY-RUN")
# so the operator can see the mode at a glance while the bot is the
# active reply keyboard (chat-bottom). When ``False`` (default) the
# keyboard is unchanged — the badge is purely additive.


def test_dry_run_badge_constant_is_known_label():
    """The badge label is the canonical "🧪 DRY-RUN" string used by
    both the keyboard row and the message-text prefix in
    ``handlers._dry_run_badge``. Pinning the constant here keeps the
    two surfaces in sync.
    """
    assert BTN_DRY_RUN_BADGE == "🧪 DRY-RUN"


def test_main_keyboard_default_omits_dry_run_badge():
    """The default ``get_main_keyboard()`` (no arg) renders the
    pre-T-039 layout: no badge row, original 5 rows of action
    buttons (Positions/Strategies, Discover Pairs/Statistics,
    Status/Start All, Pause All/Close All, Help).
    """
    rows = _reply_rows(get_main_keyboard())
    assert rows[0] != [BTN_DRY_RUN_BADGE]
    assert BTN_DRY_RUN_BADGE not in [t for row in rows for t in row]
    # Sanity: the original 5 rows are still there.
    assert len(rows) == 5


def test_main_keyboard_dry_run_true_prepends_badge_row():
    """When ``dry_run=True`` the main keyboard gets a single-cell
    top row with the badge label. The original 5 rows are preserved
    below it.
    """
    rows = _reply_rows(get_main_keyboard(dry_run=True))
    assert rows[0] == [BTN_DRY_RUN_BADGE]
    # Original 5 rows + 1 badge row.
    assert len(rows) == 6
    # The "📊 Positions" / "📋 Strategies" pair (was the first row
    # pre-T-039) is now the second row.
    assert rows[1] == ["📊 Positions", "📋 Strategies"]


def test_statistics_keyboard_default_omits_dry_run_badge():
    """The default ``get_statistics_keyboard()`` (no arg) renders the
    pre-T-039 layout: no badge row, original 3 rows (Back, Main
    Stats, Per Strategy/Per Symbol PnL).
    """
    rows = _reply_rows(get_statistics_keyboard())
    assert BTN_DRY_RUN_BADGE not in [t for row in rows for t in row]
    assert len(rows) == 3


def test_statistics_keyboard_dry_run_true_prepends_badge_row():
    """When ``dry_run=True`` the statistics keyboard gets the badge
    row at the top; original 3 rows preserved below.
    """
    rows = _reply_rows(get_statistics_keyboard(dry_run=True))
    assert rows[0] == [BTN_DRY_RUN_BADGE]
    assert len(rows) == 4


def test_status_keyboard_default_omits_dry_run_badge():
    """The default ``get_status_keyboard()`` (no arg) renders the
    pre-T-039 layout: no badge row, original 4 rows.
    """
    rows = _reply_rows(get_status_keyboard())
    assert BTN_DRY_RUN_BADGE not in [t for row in rows for t in row]
    assert len(rows) == 4


def test_status_keyboard_dry_run_true_prepends_badge_row():
    """When ``dry_run=True`` the status keyboard gets the badge row
    at the top; original 4 rows preserved below.
    """
    rows = _reply_rows(get_status_keyboard(dry_run=True))
    assert rows[0] == [BTN_DRY_RUN_BADGE]
    assert len(rows) == 5
