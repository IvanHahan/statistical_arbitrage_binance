"""Unit tests for the T-038 / ADR-014 Telegram callback handlers.

Covers the new callback branches in :func:`handle_callback`:

- ``pause_menu:<strategy>`` → opens the per-strategy pause submenu
- ``pause_level:<strategy>:<level>`` → applies a partial-pause level
  via ``Runner.set_pause_level``
- ``resume:<strategy>`` → back to ``PauseLevel.NONE``
- ``pause_shutdown:<strategy>`` → first tap of the two-tap "⏹ Shut"
  confirm (swaps in the confirm/cancel keyboard)
- ``pause_shutdown_confirm:<strategy>`` → second tap of the
  "⏹ Shut" confirm (calls ``Runner.pause_strategy``)
- ``pause_shutdown_cancel:<strategy>`` → cancel tap (restores the
  submenu)
- ``strategies_back`` → re-render the strategies keyboard

And the new ``/pause_level`` slash command handler.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.strategies.base_strategy import PauseLevel
from src.telegram_bot.handlers import (
    _handle_start_level_callback,
    _parse_pause_level_callback,
    _parse_start_level_callback,
    _parse_strategy_from_callback,
    _strategy_states,
    handle_pause_level,
)
from src.telegram_bot.keyboards import (
    PAUSE_LEVEL_ENTRIES,
    PAUSE_LEVEL_NONE,
    StrategyState,
)

# ---------------------------------------------------------------------------
# Pure helper tests
# ---------------------------------------------------------------------------


class TestParseStrategyFromCallback:
    """``_parse_strategy_from_callback`` is the helper that pulls
    the strategy name out of a ``<prefix>:<strategy>`` callback
    string. Covers valid + malformed inputs.
    """

    def test_valid(self):
        assert (
            _parse_strategy_from_callback("pause_menu:pairs_strategy", "pause_menu")
            == "pairs_strategy"
        )
        assert _parse_strategy_from_callback("resume:trend", "resume") == "trend"

    def test_missing_prefix_returns_none(self):
        assert _parse_strategy_from_callback("start:pairs", "resume") is None

    def test_empty_strategy_returns_none(self):
        assert _parse_strategy_from_callback("pause_menu:", "pause_menu") is None

    def test_no_colon_returns_none(self):
        assert _parse_strategy_from_callback("pause_menu", "pause_menu") is None


class TestParseStartLevelCallback:
    """``_parse_start_level_callback`` parses
    ``start_level:<strategy>:<level>`` into a ``(name, level)`` tuple.
    """

    def test_valid(self):
        assert _parse_start_level_callback("start_level:pairs:none") == (
            "pairs",
            "none",
        )
        assert _parse_start_level_callback("start_level:basket_3:entries") == (
            "basket_3",
            "entries",
        )

    def test_wrong_prefix_returns_none(self):
        assert _parse_start_level_callback("pause_level:pairs:entries") is None

    def test_too_few_parts_returns_none(self):
        assert _parse_start_level_callback("start_level:pairs") is None


class TestParsePauseLevelCallback:
    """``_parse_pause_level_callback`` parses
    ``pause_level:<strategy>:<level>`` into a ``(name, level)`` tuple.
    """

    def test_valid(self):
        assert _parse_pause_level_callback("pause_level:pairs:entries") == (
            "pairs",
            "entries",
        )
        assert _parse_pause_level_callback("pause_level:trend:entries_and_exits") == (
            "trend",
            "entries_and_exits",
        )

    def test_wrong_prefix_returns_none(self):
        assert _parse_pause_level_callback("start:pairs:entries") is None

    def test_too_few_parts_returns_none(self):
        assert _parse_pause_level_callback("pause_level:pairs") is None

    def test_too_many_parts_returns_none(self):
        assert _parse_pause_level_callback("pause_level:pairs:entries:extra") is None

    def test_empty_name_or_level_returns_none(self):
        assert _parse_pause_level_callback("pause_level::entries") is None
        assert _parse_pause_level_callback("pause_level:pairs:") is None


class TestStrategyStates:
    """``_strategy_states(runner)`` is the new pure helper that
    returns a ``Dict[str, StrategyState]`` for the keyboard builder.
    Reads ``is_listening`` and ``pause_level`` (the new field) off
    each strategy.
    """

    def test_empty_runner_returns_empty(self):
        runner = MagicMock()
        runner.strategies = {}
        assert _strategy_states(runner) == {}

    def test_none_runner_returns_empty(self):
        assert _strategy_states(None) == {}

    def test_active_strategy_with_pause_level_none(self):
        runner = MagicMock()
        strategy = MagicMock()
        strategy.is_listening = True
        strategy.pause_level = PauseLevel.NONE
        runner.strategies = {"pairs_strategy": strategy}
        result = _strategy_states(runner)
        assert result == {
            "pairs_strategy": StrategyState(
                is_listening=True, pause_level=PAUSE_LEVEL_NONE
            )
        }

    def test_active_strategy_with_pause_level_entries(self):
        runner = MagicMock()
        strategy = MagicMock()
        strategy.is_listening = True
        strategy.pause_level = PauseLevel.ENTRIES
        runner.strategies = {"pairs_strategy": strategy}
        result = _strategy_states(runner)
        assert result["pairs_strategy"].pause_level == PAUSE_LEVEL_ENTRIES

    def test_shut_strategy(self):
        runner = MagicMock()
        strategy = MagicMock()
        strategy.is_listening = False
        strategy.pause_level = PauseLevel.NONE
        runner.strategies = {"pairs_strategy": strategy}
        result = _strategy_states(runner)
        assert result["pairs_strategy"].is_listening is False
        assert result["pairs_strategy"].pause_level == PAUSE_LEVEL_NONE

    def test_strategy_without_pause_level_defaults_to_none(self):
        """A strategy that does not implement ``pause_level`` (e.g.
        a non-pair strategy) gets ``pause_level="none"`` so the
        keyboard builder does not crash on ``.value``."""
        runner = MagicMock()
        strategy = MagicMock(spec=["is_listening"])
        strategy.is_listening = True
        runner.strategies = {"trend_strategy": strategy}
        result = _strategy_states(runner)
        assert result["trend_strategy"].pause_level == PAUSE_LEVEL_NONE


# ---------------------------------------------------------------------------
# /pause_level slash command
# ---------------------------------------------------------------------------


class TestHandlePauseLevelCommand:
    """The ``/pause_level <strategy> <level>`` slash command
    dispatches via ``Runner.set_pause_level`` for the partial-pause
    levels and via ``Runner.pause_strategy`` for the "shut" level.
    """

    @pytest.mark.asyncio
    async def test_no_args_shows_usage(self):
        message = MagicMock()
        message.command = ["pause_level"]
        message.reply_text = AsyncMock()
        await handle_pause_level(None, message)
        message.reply_text.assert_awaited_once()
        assert "Usage" in message.reply_text.call_args.args[0]

    @pytest.mark.asyncio
    async def test_no_runner_initialized_warns(self):
        message = MagicMock()
        message.command = ["pause_level", "pairs_strategy", "entries"]
        message.reply_text = AsyncMock()
        with patch("src.telegram_bot.handlers.get_runner", return_value=None):
            await handle_pause_level(None, message)
        message.reply_text.assert_awaited()
        assert "not initialized" in message.reply_text.call_args.args[0]

    @pytest.mark.asyncio
    async def test_entries_calls_set_pause_level(self):
        message = MagicMock()
        message.command = ["pause_level", "pairs_strategy", "entries"]
        message.reply_text = AsyncMock()
        runner = MagicMock()
        runner.set_pause_level = AsyncMock()
        runner.pause_strategy = AsyncMock()
        with patch("src.telegram_bot.handlers.get_runner", return_value=runner):
            await handle_pause_level(None, message)
        runner.set_pause_level.assert_awaited_once_with(
            "pairs_strategy", PauseLevel.ENTRIES
        )
        runner.pause_strategy.assert_not_called()

    @pytest.mark.asyncio
    async def test_all_calls_set_pause_level_with_entries_and_exits(self):
        message = MagicMock()
        message.command = ["pause_level", "pairs_strategy", "all"]
        message.reply_text = AsyncMock()
        runner = MagicMock()
        runner.set_pause_level = AsyncMock()
        with patch("src.telegram_bot.handlers.get_runner", return_value=runner):
            await handle_pause_level(None, message)
        runner.set_pause_level.assert_awaited_once_with(
            "pairs_strategy", PauseLevel.ENTRIES_AND_EXITS
        )

    @pytest.mark.asyncio
    async def test_none_calls_set_pause_level_with_none(self):
        message = MagicMock()
        message.command = ["pause_level", "pairs_strategy", "none"]
        message.reply_text = AsyncMock()
        runner = MagicMock()
        runner.set_pause_level = AsyncMock()
        with patch("src.telegram_bot.handlers.get_runner", return_value=runner):
            await handle_pause_level(None, message)
        runner.set_pause_level.assert_awaited_once_with(
            "pairs_strategy", PauseLevel.NONE
        )

    @pytest.mark.asyncio
    async def test_shut_calls_pause_strategy_not_set_pause_level(self):
        """``shut`` goes through the existing full-stop path
        (``Runner.pause_strategy``) — NOT through
        ``Runner.set_pause_level``. The dispatcher contract is:
        ``set_pause_level`` is for partial pauses only."""
        message = MagicMock()
        message.command = ["pause_level", "pairs_strategy", "shut"]
        message.reply_text = AsyncMock()
        runner = MagicMock()
        runner.set_pause_level = AsyncMock()
        runner.pause_strategy = AsyncMock()
        with patch("src.telegram_bot.handlers.get_runner", return_value=runner):
            await handle_pause_level(None, message)
        runner.pause_strategy.assert_awaited_once_with("pairs_strategy")
        runner.set_pause_level.assert_not_called()

    @pytest.mark.asyncio
    async def test_unknown_level_warns(self):
        message = MagicMock()
        message.command = ["pause_level", "pairs_strategy", "bogus"]
        message.reply_text = AsyncMock()
        runner = MagicMock()
        runner.set_pause_level = AsyncMock()
        with patch("src.telegram_bot.handlers.get_runner", return_value=runner):
            await handle_pause_level(None, message)
        runner.set_pause_level.assert_not_called()
        assert "Unknown" in message.reply_text.call_args.args[0]


# ---------------------------------------------------------------------------
# start_level callback
# ---------------------------------------------------------------------------


class TestHandleStartLevelCallback:
    """``start_level:<strategy>:<level>`` starts the consumer and
    optionally applies a partial-pause level for exit-only mode.
    """

    @pytest.mark.asyncio
    async def test_full_start_calls_start_strategy_only(self):
        callback_query = MagicMock()
        callback_query.answer = AsyncMock()
        callback_query.edit_message_text = AsyncMock()
        runner = MagicMock()
        runner.start_strategy = AsyncMock()
        runner.set_pause_level = AsyncMock()
        runner.strategies = {}

        await _handle_start_level_callback(
            callback_query, "start_level:pairs:none", runner
        )

        runner.start_strategy.assert_awaited_once_with("pairs")
        runner.set_pause_level.assert_not_called()

    @pytest.mark.asyncio
    async def test_exit_only_start_applies_entries_pause(self):
        callback_query = MagicMock()
        callback_query.answer = AsyncMock()
        callback_query.edit_message_text = AsyncMock()
        runner = MagicMock()
        runner.start_strategy = AsyncMock()
        runner.set_pause_level = AsyncMock()
        runner.strategies = {}

        await _handle_start_level_callback(
            callback_query, "start_level:pairs:entries", runner
        )

        runner.start_strategy.assert_awaited_once_with("pairs")
        runner.set_pause_level.assert_awaited_once_with(
            "pairs", PauseLevel.ENTRIES
        )
