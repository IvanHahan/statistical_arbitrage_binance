"""Unit tests for Telegram running-mode callback handlers."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.services.basket_strategy_service import BasketStrategyService
from src.strategies.strategy import RUNNING_MODE_EXIT_ONLY, RUNNING_MODE_FULL
from src.telegram_bot.handlers import (
    _handle_start_level_callback,
    _parse_running_mode_callback,
    _parse_start_level_callback,
    _parse_strategy_from_callback,
    _pause_all_strategies,
    _pause_strategy,
    _set_running_mode,
    _start_strategy,
    _strategy_states,
    handle_pause_level,
)
from src.telegram_bot.keyboards import (
    RUNNING_MODE_EXIT_ONLY as KB_EXIT_ONLY,
)
from src.telegram_bot.keyboards import (
    RUNNING_MODE_FULL as KB_FULL,
)
from src.telegram_bot.keyboards import (
    StrategyState,
)

# ---------------------------------------------------------------------------
# Pure helper tests
# ---------------------------------------------------------------------------


class TestParseStrategyFromCallback:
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
    def test_valid(self):
        assert _parse_start_level_callback("start_level:pairs:full") == (
            "pairs",
            "full",
        )
        assert _parse_start_level_callback("start_level:basket_3:exit_only") == (
            "basket_3",
            "exit_only",
        )

    def test_wrong_prefix_returns_none(self):
        assert _parse_start_level_callback("running_mode:pairs:exit_only") is None

    def test_too_few_parts_returns_none(self):
        assert _parse_start_level_callback("start_level:pairs") is None


class TestParseRunningModeCallback:
    def test_valid(self):
        assert _parse_running_mode_callback("running_mode:pairs:exit_only") == (
            "pairs",
            RUNNING_MODE_EXIT_ONLY,
        )
        assert _parse_running_mode_callback("running_mode:trend:full") == (
            "trend",
            RUNNING_MODE_FULL,
        )

    def test_legacy_pause_level_callbacks_normalize(self):
        assert _parse_running_mode_callback("pause_level:pairs:entries") == (
            "pairs",
            RUNNING_MODE_EXIT_ONLY,
        )
        assert _parse_running_mode_callback("pause_level:pairs:none") == (
            "pairs",
            RUNNING_MODE_FULL,
        )

    def test_wrong_prefix_returns_none(self):
        assert _parse_running_mode_callback("start:pairs:full") is None

    def test_too_few_parts_returns_none(self):
        assert _parse_running_mode_callback("running_mode:pairs") is None

    def test_too_many_parts_returns_none(self):
        assert _parse_running_mode_callback("running_mode:pairs:full:extra") is None

    def test_empty_name_or_mode_returns_none(self):
        assert _parse_running_mode_callback("running_mode::full") is None
        assert _parse_running_mode_callback("running_mode:pairs:") is None


class TestStrategyStates:
    @patch("src.telegram_bot.handlers._iter_registry_strategies", return_value={})
    def test_no_strategies_returns_empty(self, _mock_iter):
        assert _strategy_states() == {}

    @patch("src.telegram_bot.handlers._iter_registry_strategies")
    def test_active_strategy_with_full_mode(self, mock_iter):
        strategy = MagicMock()
        strategy.is_running = True
        strategy.running_mode = RUNNING_MODE_FULL
        mock_iter.return_value = {"pairs_strategy": strategy}
        result = _strategy_states()
        assert result == {
            "pairs_strategy": StrategyState(is_listening=True, running_mode=KB_FULL)
        }

    @patch("src.telegram_bot.handlers._iter_registry_strategies")
    def test_active_strategy_with_exit_only_mode(self, mock_iter):
        strategy = MagicMock()
        strategy.is_running = True
        strategy.running_mode = RUNNING_MODE_EXIT_ONLY
        mock_iter.return_value = {"pairs_strategy": strategy}
        result = _strategy_states()
        assert result["pairs_strategy"].running_mode == KB_EXIT_ONLY

    @patch("src.telegram_bot.handlers._iter_registry_strategies")
    def test_shut_strategy(self, mock_iter):
        strategy = MagicMock()
        strategy.is_running = False
        strategy.running_mode = RUNNING_MODE_FULL
        mock_iter.return_value = {"pairs_strategy": strategy}
        result = _strategy_states()
        assert result["pairs_strategy"].is_listening is False
        assert result["pairs_strategy"].running_mode == KB_FULL

    @patch("src.telegram_bot.handlers._iter_registry_strategies")
    def test_strategy_without_running_mode_defaults_to_full(self, mock_iter):
        strategy = MagicMock(spec=["is_running"])
        strategy.is_running = True
        mock_iter.return_value = {"trend_strategy": strategy}
        result = _strategy_states()
        assert result["trend_strategy"].running_mode == KB_FULL


# ---------------------------------------------------------------------------
# /pause_level slash command (alias for /running_mode)
# ---------------------------------------------------------------------------


class TestHandlePauseLevelCommand:
    @pytest.mark.asyncio
    async def test_no_args_shows_usage(self):
        message = MagicMock()
        message.command = ["pause_level"]
        message.reply_text = AsyncMock()
        await handle_pause_level(None, message)
        message.reply_text.assert_awaited_once()
        assert "Usage" in message.reply_text.call_args.args[0]

    @pytest.mark.asyncio
    async def test_strategy_not_found_warns(self):
        message = MagicMock()
        message.command = ["pause_level", "pairs_strategy", "exit_only"]
        message.reply_text = AsyncMock()
        with patch("src.telegram_bot.handlers._strategy", return_value=None):
            await handle_pause_level(None, message)
        message.reply_text.assert_awaited()
        assert "not found" in message.reply_text.call_args.args[0]

    @pytest.mark.asyncio
    async def test_exit_only_calls_set_running_mode(self):
        message = MagicMock()
        message.command = ["pause_level", "pairs_strategy", "exit_only"]
        message.reply_text = AsyncMock()
        strategy = MagicMock()
        with (
            patch("src.telegram_bot.handlers._strategy", return_value=strategy),
            patch("src.telegram_bot.handlers._set_running_mode") as set_mode,
            patch(
                "src.telegram_bot.handlers._pause_strategy", new_callable=AsyncMock
            ) as pause,
        ):
            await handle_pause_level(None, message)
        set_mode.assert_called_once_with("pairs_strategy", RUNNING_MODE_EXIT_ONLY)
        pause.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_full_calls_set_running_mode(self):
        message = MagicMock()
        message.command = ["pause_level", "pairs_strategy", "full"]
        message.reply_text = AsyncMock()
        strategy = MagicMock()
        with (
            patch("src.telegram_bot.handlers._strategy", return_value=strategy),
            patch("src.telegram_bot.handlers._set_running_mode") as set_mode,
        ):
            await handle_pause_level(None, message)
        set_mode.assert_called_once_with("pairs_strategy", RUNNING_MODE_FULL)

    @pytest.mark.asyncio
    async def test_shut_calls_pause_strategy_not_set_running_mode(self):
        message = MagicMock()
        message.command = ["pause_level", "pairs_strategy", "shut"]
        message.reply_text = AsyncMock()
        strategy = MagicMock()
        with (
            patch("src.telegram_bot.handlers._strategy", return_value=strategy),
            patch("src.telegram_bot.handlers._set_running_mode") as set_mode,
            patch(
                "src.telegram_bot.handlers._pause_strategy", new_callable=AsyncMock
            ) as pause,
        ):
            await handle_pause_level(None, message)
        pause.assert_awaited_once_with("pairs_strategy")
        set_mode.assert_not_called()

    @pytest.mark.asyncio
    async def test_unknown_level_warns(self):
        message = MagicMock()
        message.command = ["pause_level", "pairs_strategy", "bogus"]
        message.reply_text = AsyncMock()
        strategy = MagicMock()
        with (
            patch("src.telegram_bot.handlers._strategy", return_value=strategy),
            patch("src.telegram_bot.handlers._set_running_mode") as set_mode,
        ):
            await handle_pause_level(None, message)
        set_mode.assert_not_called()
        assert "Unknown" in message.reply_text.call_args.args[0]


# ---------------------------------------------------------------------------
# start_level callback
# ---------------------------------------------------------------------------


class TestHandleStartLevelCallback:
    @pytest.mark.asyncio
    async def test_full_start_calls_start_strategy_only(self):
        callback_query = MagicMock()
        callback_query.answer = AsyncMock()
        callback_query.edit_message_text = AsyncMock()

        with (
            patch(
                "src.telegram_bot.handlers._start_strategy",
                new_callable=AsyncMock,
                return_value=True,
            ) as start,
            patch("src.telegram_bot.handlers._set_running_mode") as set_mode,
            patch("src.telegram_bot.handlers._strategy_states", return_value={}),
        ):
            await _handle_start_level_callback(callback_query, "start_level:pairs:full")

        start.assert_awaited_once_with("pairs")
        set_mode.assert_not_called()

    @pytest.mark.asyncio
    async def test_exit_only_start_applies_exit_only_mode(self):
        callback_query = MagicMock()
        callback_query.answer = AsyncMock()
        callback_query.edit_message_text = AsyncMock()

        with (
            patch(
                "src.telegram_bot.handlers._start_strategy",
                new_callable=AsyncMock,
                return_value=True,
            ) as start,
            patch("src.telegram_bot.handlers._set_running_mode") as set_mode,
            patch("src.telegram_bot.handlers._strategy_states", return_value={}),
        ):
            await _handle_start_level_callback(
                callback_query, "start_level:pairs:exit_only"
            )

        start.assert_awaited_once_with("pairs")
        set_mode.assert_called_once_with("pairs", RUNNING_MODE_EXIT_ONLY)


# ---------------------------------------------------------------------------
# Registry-based strategy lifecycle helpers
# ---------------------------------------------------------------------------


class TestRegistryStrategyLifecycle:
    @pytest.mark.asyncio
    async def test_start_non_basket_calls_start_listening(self):
        strategy = MagicMock()
        strategy.is_running = True
        with patch("src.telegram_bot.handlers._strategy", return_value=strategy):
            assert await _start_strategy("trend_strategy") is True
        strategy.start_listening.assert_called_once()

    @pytest.mark.asyncio
    async def test_start_basket_arms_without_scheduler_touch(self):
        strategy = object.__new__(BasketStrategyService)
        strategy._state = BasketStrategyService.State.RUNNING_FULL
        strategy.arm_and_start = AsyncMock()
        with patch("src.telegram_bot.handlers._strategy", return_value=strategy):
            assert await _start_strategy("basket_strategy_3") is True
        strategy.arm_and_start.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_pause_basket_disarms_without_scheduler_touch(self):
        strategy = object.__new__(BasketStrategyService)
        strategy.disarm_and_stop = AsyncMock()
        with patch("src.telegram_bot.handlers._strategy", return_value=strategy):
            assert await _pause_strategy("basket_strategy_3") is True
        strategy.disarm_and_stop.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_pause_all_iterates_registered_strategies(self):
        with (
            patch(
                "src.telegram_bot.handlers._iter_registry_strategies",
                return_value={"a": MagicMock(), "b": MagicMock()},
            ),
            patch(
                "src.telegram_bot.handlers._pause_strategy", new_callable=AsyncMock
            ) as pause,
        ):
            await _pause_all_strategies()
        assert pause.await_count == 2
        pause.assert_any_await("a")
        pause.assert_any_await("b")

    def test_set_running_mode_full_and_exit_only(self):
        strategy = MagicMock()
        with patch("src.telegram_bot.handlers._strategy", return_value=strategy):
            assert _set_running_mode("pairs", RUNNING_MODE_FULL) is True
            assert _set_running_mode("pairs", RUNNING_MODE_EXIT_ONLY) is True
        strategy.run_full.assert_called_once()
        strategy.run_exit_only.assert_called_once()

    @pytest.mark.asyncio
    async def test_start_missing_strategy_returns_false(self):
        with patch("src.telegram_bot.handlers._strategy", return_value=None):
            assert await _start_strategy("missing") is False
