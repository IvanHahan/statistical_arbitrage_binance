"""Unit tests for ``src/telegram_bot/keyboards.py``.

Covers the ``get_strategies_keyboard`` pure function (T-022 cleanup):
the function takes a ``{strategy_name: is_listening}`` mapping and
returns a Telegram inline keyboard. The runner service locator is
gone; the function is unit-testable without any runner setup.

T-037 adds ``get_pairs_keyboard`` + ``get_invalidate_confirm_keyboard``
for the Status → Pairs submenu (ADR-013 D1) and the two-tap
confirm flow (ADR-013 D4).
"""

from src.telegram_bot.keyboards import (
    BTN_STATUS_PAIRS,
    BTN_STATUS_SCHEDULER,
    get_invalidate_confirm_keyboard,
    get_pairs_keyboard,
    get_status_keyboard,
    get_strategies_keyboard,
)


def _button_texts(markup):
    """Flatten the inline keyboard to a list of button labels."""
    return [btn.text for row in markup.inline_keyboard for btn in row]


def _callback_data(markup):
    """Flatten the inline keyboard to a list of callback_data strings."""
    return [btn.callback_data for row in markup.inline_keyboard for btn in row]


def test_empty_mapping_returns_no_strategies_noop_button():
    """An empty mapping renders the single 'No strategies available'
    no-op button — preserves the pre-T-022 contract."""
    markup = get_strategies_keyboard({})
    texts = _button_texts(markup)
    data = _callback_data(markup)

    assert texts == ["No strategies available"]
    assert data == ["noop"]


def test_single_active_strategy_renders_pause_button():
    """A single active strategy gets a 'Pause <name>' button with
    callback 'pause:<name>'."""
    markup = get_strategies_keyboard({"pairs": True})
    data = _callback_data(markup)

    assert "pause:pairs" in data


def test_single_paused_strategy_renders_start_button():
    """A single paused strategy gets a 'Start <name>' button with
    callback 'start:<name>'."""
    markup = get_strategies_keyboard({"trend": False})
    data = _callback_data(markup)

    assert "start:trend" in data


def test_mixed_active_and_paused_renders_bulk_pause_and_start():
    """When at least one strategy is active and at least one is paused,
    the bulk row contains both 'Start all' and 'Pause all' buttons."""
    markup = get_strategies_keyboard({"pairs": True, "trend": False, "llm": True})
    data = _callback_data(markup)

    assert "start_all" in data
    assert "pause_all" in data


def test_all_paused_renders_only_start_all():
    """If every strategy is paused, the bulk row offers only
    'Start all' (no 'Pause all' button — would be a no-op)."""
    markup = get_strategies_keyboard({"a": False, "b": False})
    data = _callback_data(markup)

    assert "start_all" in data
    assert "pause_all" not in data


def test_all_active_renders_only_pause_all():
    """If every strategy is active, the bulk row offers only
    'Pause all'."""
    markup = get_strategies_keyboard({"a": True, "b": True})
    data = _callback_data(markup)

    assert "pause_all" in data
    assert "start_all" not in data


def test_per_strategy_buttons_one_per_strategy():
    """The per-strategy section has one row per strategy with one
    button per row, in input-iteration order."""
    markup = get_strategies_keyboard({"first": True, "second": False, "third": True})
    rows = markup.inline_keyboard

    per_strategy_rows = rows[:-1] if len(rows) > 1 else rows
    assert len(per_strategy_rows) == 3
    assert all(len(row) == 1 for row in per_strategy_rows)


def test_button_text_matches_state():
    """Per-strategy button text is 'Pause <name>' for active, 'Start
    <name>' for paused. The label reflects the *desired next* action
    (a user clicking it will toggle the strategy)."""
    markup = get_strategies_keyboard({"active_one": True, "paused_one": False})
    texts = _button_texts(markup)

    assert "Pause active_one" in texts
    assert "Start paused_one" in texts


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
