"""Unit tests for ``src/telegram_bot/keyboards.py``.

Covers the ``get_strategies_keyboard`` pure function (T-022 cleanup):
the function takes a ``{strategy_name: StrategyState}`` mapping and
returns a Telegram inline keyboard. The runner service locator is
gone; the function is unit-testable without any runner setup.

T-038 expands ``get_strategies_keyboard`` to take a richer
``StrategyState(is_listening, running_mode)`` shape and adds
``get_strategy_pause_submenu`` + ``get_shutdown_confirm_keyboard``
for the per-strategy running-mode submenu and the "⏹ Shut" two-tap
confirm.
"""

from src.jobs import JobState
from src.services.scheduler_service import SchedulerJobStatus
from src.services.service import ServiceSnapshot
from src.telegram_bot.keyboards import (
    BTN_DRY_RUN_BADGE,
    BTN_JOBS,
    BTN_POSITIONS,
    BTN_SERVICES,
    BTN_STATISTICS,
    BTN_STATUS_BASKETS,
    BTN_STATUS_JOBS,
    BTN_STATUS_SERVICES,
    BTN_STRATEGIES,
    RUNNING_MODE_EXIT_ONLY,
    RUNNING_MODE_FULL,
    StrategyState,
    get_jobs_status_keyboard,
    get_main_keyboard,
    get_services_status_keyboard,
    get_shutdown_confirm_keyboard,
    get_statistics_keyboard,
    get_status_keyboard,
    get_strategy_status_keyboard,
    get_strategies_keyboard,
    get_strategy_pause_submenu,
    get_strategy_start_submenu,
    pause_level_label,
    running_mode_label,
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


def _active(mode: str = RUNNING_MODE_FULL) -> StrategyState:
    return StrategyState(is_listening=True, running_mode=mode)


def _shut() -> StrategyState:
    return StrategyState(is_listening=False, running_mode=RUNNING_MODE_FULL)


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
    that opens the start-mode submenu (callback ``start_menu:<name>``)."""
    markup = get_strategies_keyboard({"trend": _shut()})
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "start_menu:trend" in data
    assert "▶️ Start trend" in texts


def test_exit_only_strategy_renders_resume_and_change_pause():
    """A strategy in exit-only mode gets Resume + Change pause buttons."""
    markup = get_strategies_keyboard({"pairs": _active(RUNNING_MODE_EXIT_ONLY)})
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "resume:pairs" in data
    assert "pause_menu:pairs" in data
    assert "▶️ Resume pairs" in texts
    assert "🔧 Change pause pairs" in texts


def test_never_renders_bulk_start_all():
    """There is no bulk 'Start all strategies' row."""
    mappings = [
        {"pairs": _active(), "trend": _shut()},
        {"a": _shut(), "b": _shut()},
        {"a": _active(), "b": _active(RUNNING_MODE_EXIT_ONLY)},
    ]
    for mapping in mappings:
        data = _callback_data(get_strategies_keyboard(mapping))
        assert "start_all" not in data
        assert "pause_all" not in data


def test_per_strategy_buttons_in_input_order():
    """The per-strategy section has one row per strategy in
    input-iteration order. The row width is 1 for fully-shut / full-
    operation strategies, and 2 for partial-pause strategies."""
    markup = get_strategies_keyboard(
        {
            "first": _active(),
            "second": _shut(),
            "third": _active(RUNNING_MODE_EXIT_ONLY),
        }
    )
    rows = markup.inline_keyboard

    assert len(rows) == 3
    assert len(rows[0]) == 1
    assert len(rows[1]) == 1
    assert len(rows[2]) == 2  # Resume + Change pause


def test_button_text_matches_state():
    """Per-strategy button text reflects the *desired next* action
    (a user clicking it will toggle the strategy toward that state)."""
    markup = get_strategies_keyboard({"active_one": _active(), "paused_one": _shut()})
    texts = _button_texts(markup)

    assert "⏸ Pause… active_one" in texts
    assert "▶️ Start paused_one" in texts


def test_status_keyboard_includes_services_and_jobs_buttons():
    """The status submenu includes Services and Jobs buttons."""
    markup = get_status_keyboard()
    texts = [btn.text for row in markup.keyboard for btn in row]
    assert BTN_STATUS_SERVICES in texts
    assert BTN_STATUS_JOBS in texts


def test_status_keyboard_includes_baskets_button():
    """The status submenu includes the Baskets button."""
    markup = get_status_keyboard()
    texts = [btn.text for row in markup.keyboard for btn in row]
    assert BTN_STATUS_BASKETS in texts


# ---------------------------------------------------------------------------
# Strategies controls (ex Status → Strategy)
# ---------------------------------------------------------------------------


def test_strategy_status_keyboard_stopped_strategy_opens_start_submenu():
    markup = get_strategy_status_keyboard({"trend": _shut()})
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "start_menu:trend" in data
    assert "▶ Start" in texts
    assert "📊 Status" in texts
    assert "stat_status:trend" in data
    # Mode choice lives in the start submenu, not on the list row.
    assert "start_level:trend:full" not in data
    assert "start_level:trend:exit_only" not in data
    assert "strategies_status_refresh" in data
    assert "strategies_baskets" in data
    assert "📋 Baskets" in texts


def test_strategy_status_keyboard_empty_still_offers_baskets():
    markup = get_strategy_status_keyboard({})
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "No strategies" in texts
    assert "strategies_baskets" in data
    assert "strategies_status_refresh" in data


def test_strategy_status_keyboard_running_full_offers_stop_and_status():
    markup = get_strategy_status_keyboard({"pairs": _active()})
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "pause:pairs" in data
    assert "stat_status:pairs" in data
    assert "⏹ Stop" in texts
    assert "📊 Status" in texts
    # Mode switch is not on the list row (same layout as Services).
    assert "running_mode:pairs:exit_only" not in data


def test_strategy_status_keyboard_running_exit_only_offers_stop_and_status():
    markup = get_strategy_status_keyboard(
        {"pairs": _active(RUNNING_MODE_EXIT_ONLY)}
    )
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "pause:pairs" in data
    assert "stat_status:pairs" in data
    assert "🟡 pairs" in texts
    assert "running_mode:pairs:full" not in data

# ---------------------------------------------------------------------------
# Start submenu
# ---------------------------------------------------------------------------


def test_start_submenu_renders_full_and_exit_only_buttons():
    """The start submenu offers entry+exit and exit-only modes plus
    a back row."""
    markup = get_strategy_start_submenu("basket_3")
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert f"start_level:basket_3:{RUNNING_MODE_FULL}" in data
    assert f"start_level:basket_3:{RUNNING_MODE_EXIT_ONLY}" in data
    assert "stat_status_back" in data
    assert "▶️ Entries + exits (full)" in texts
    assert "▶️ Exit only (no new entries)" in texts
    assert "🔙 Back to strategies" in texts


# ---------------------------------------------------------------------------
# T-038: pause submenu + shut confirm keyboard
# ---------------------------------------------------------------------------


def test_pause_submenu_renders_current_state_header():
    """The submenu header shows the current running mode."""
    markup = get_strategy_pause_submenu("pairs", RUNNING_MODE_EXIT_ONLY)
    texts = _button_texts(markup)

    assert "Current: Exit only" in texts


def test_pause_submenu_renders_running_mode_buttons():
    """The submenu renders full / exit-only / shut options."""
    markup = get_strategy_pause_submenu("pairs")
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert f"running_mode:pairs:{RUNNING_MODE_FULL}" in data
    assert f"running_mode:pairs:{RUNNING_MODE_EXIT_ONLY}" in data
    assert "pause_shutdown:pairs" in data
    assert "resume:pairs" not in data
    assert "pause:pairs" not in data
    assert "▶️ Full (entries + exits)" in texts
    assert "⏸️ Exit only (no new entries)" in texts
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


def test_running_mode_label_known_modes():
    """Known running-mode strings map to human-readable labels."""
    assert running_mode_label(RUNNING_MODE_FULL) == "Full"
    assert running_mode_label(RUNNING_MODE_EXIT_ONLY) == "Exit only"


def test_pause_level_label_maps_legacy_strings():
    """Legacy pause-level strings still map to running-mode labels."""
    assert pause_level_label("none") == "Full"
    assert pause_level_label("entries") == "Exit only"
    assert pause_level_label("entries_and_exits") == "Exit only"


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
    """Main keyboard is Positions|Statistics / Services|Jobs / Strategies."""
    rows = _reply_rows(get_main_keyboard())
    assert rows[0] != [BTN_DRY_RUN_BADGE]
    assert BTN_DRY_RUN_BADGE not in [t for row in rows for t in row]
    assert rows == [
        [BTN_POSITIONS, BTN_STATISTICS],
        [BTN_SERVICES, BTN_JOBS],
        [BTN_STRATEGIES],
    ]


def test_main_keyboard_dry_run_true_prepends_badge_row():
    """When ``dry_run=True`` the main keyboard gets a badge row on top."""
    rows = _reply_rows(get_main_keyboard(dry_run=True))
    assert rows[0] == [BTN_DRY_RUN_BADGE]
    assert len(rows) == 4
    assert rows[1] == [BTN_POSITIONS, BTN_STATISTICS]
    assert rows[2] == [BTN_SERVICES, BTN_JOBS]
    assert rows[3] == [BTN_STRATEGIES]


def test_statistics_keyboard_is_inline_menu():
    """Statistics submenu is inline so the main reply keyboard stays put."""
    markup = get_statistics_keyboard()
    data = _callback_data(markup)
    texts = _button_texts(markup)
    assert "stats_main" in data
    assert "stats_strategy" in data
    assert "stats_symbol" in data
    assert "🏠 Main Statistics" in texts
    assert "📊 Per Strategy" in texts
    assert "📈 Per Symbol" in texts
    assert not hasattr(markup, "keyboard") or markup.__class__.__name__ == (
        "InlineKeyboardMarkup"
    )


def test_statistics_keyboard_dry_run_arg_accepted():
    """dry_run is accepted for compatibility; badge stays on main keyboard."""
    markup = get_statistics_keyboard(dry_run=True)
    assert "stats_main" in _callback_data(markup)


def test_status_keyboard_default_omits_dry_run_badge():
    """The default ``get_status_keyboard()`` (no arg) renders without badge."""
    rows = _reply_rows(get_status_keyboard())
    assert BTN_DRY_RUN_BADGE not in [t for row in rows for t in row]
    assert len(rows) == 5


def test_status_keyboard_dry_run_true_prepends_badge_row():
    """When ``dry_run=True`` the status keyboard gets the badge row
    at the top; original 4 rows preserved below.
    """
    rows = _reply_rows(get_status_keyboard(dry_run=True))
    assert rows[0] == [BTN_DRY_RUN_BADGE]
    assert len(rows) == 6


def test_services_status_keyboard_toggle_actions():
    snapshots = [
        ServiceSnapshot(
            service_id="redis",
            name="Redis",
            state="RUNNING",
            last_error=None,
            started_at=None,
            manually_started=False,
        ),
        ServiceSnapshot(
            service_id="postgres",
            name="Postgres",
            state="STOPPED",
            last_error=None,
            started_at=None,
            manually_started=False,
        ),
    ]
    markup = get_services_status_keyboard(snapshots)
    data = _callback_data(markup)
    texts = _button_texts(markup)
    assert "svc_stop:redis" in data
    assert "svc_start:postgres" in data
    assert "svc_status:redis" in data
    assert "svc_status:postgres" in data
    assert "services_status_refresh" in data
    assert "⏹ Stop" in texts
    assert "▶ Start" in texts
    assert "📊 Status" in texts
    assert "🟢 Redis" in texts
    assert "🔴 Postgres" in texts
    # Collector / Risk are ordinary services now, not a header row.
    assert "services_collector" not in data
    assert "services_risk" not in data


def test_services_keyboard_treats_custom_running_states_as_active():
    """Collector/monitor custom RUNNING_* states must show green + Stop."""
    snapshots = [
        ServiceSnapshot(
            service_id="market_collector",
            name="Market Collector",
            state="RUNNING_COLLECTING",
            last_error=None,
            started_at=None,
            manually_started=False,
        ),
        ServiceSnapshot(
            service_id="position_monitor",
            name="Position Monitor",
            state="RUNNING_MONITORING",
            last_error=None,
            started_at=None,
            manually_started=False,
        ),
    ]
    markup = get_services_status_keyboard(snapshots)
    data = _callback_data(markup)
    texts = _button_texts(markup)
    assert "svc_stop:market_collector" in data
    assert "svc_stop:position_monitor" in data
    assert "svc_start:market_collector" not in data
    assert "svc_start:position_monitor" not in data
    assert "🟢 Market Collector" in texts
    assert "🟢 Position Monitor" in texts


def test_jobs_status_keyboard_pause_resume_toggle_and_run():
    running = SchedulerJobStatus(
        job_id="basket_discovery:basket_strategy_3",
        name="discovery_3",
        interval_sec=900.0,
        enabled=True,
        state=JobState.IDLE,
        is_paused=False,
        registered=True,
        next_run_time=None,
        last_run_at=None,
    )
    paused = SchedulerJobStatus(
        job_id="position_reconciler",
        name="reconciler",
        interval_sec=60.0,
        enabled=True,
        state=JobState.PAUSED,
        is_paused=True,
        registered=False,
        next_run_time=None,
        last_run_at=None,
    )
    markup = get_jobs_status_keyboard([running, paused])
    data = _callback_data(markup)
    texts = _button_texts(markup)

    assert "job_pause:basket_discovery:basket_strategy_3" in data
    assert "job_resume:basket_discovery:basket_strategy_3" not in data
    assert "job_resume:position_reconciler" in data
    assert "job_pause:position_reconciler" not in data
    assert "job_run:basket_discovery:basket_strategy_3" in data
    assert "job_run:position_reconciler" in data
    assert "jobs_status_refresh" in data
    assert any("⏸" in t and "basket_strategy_3" in t for t in texts)
    assert any("▶" in t and "position_reconcile" in t for t in texts)


def test_job_state_emoji_mapping():
    from src.telegram_bot.keyboards import job_state_emoji

    assert job_state_emoji(JobState.IDLE) == "⚪"
    assert job_state_emoji(JobState.RUNNING) == "🟢"
    assert job_state_emoji(JobState.PAUSED) == "🟡"
    assert job_state_emoji(JobState.BLOCKED) == "🟠"
    assert job_state_emoji(JobState.BLOCKED_STRATEGY) == "🟠"
    assert job_state_emoji(JobState.BLOCKED_ACTIVE) == "🔵"
    assert job_state_emoji("paused") == "🟡"
