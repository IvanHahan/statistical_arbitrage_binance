"""Unit tests for Telegram status helper functions."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.strategies.basket_strategy import BasketStrategy
from src.telegram_bot.handlers import (
    _format_strategy_status,
    _time_ago,
    handle_status_pairs_button,
)


class TestTimeAgo:
    """Test the _time_ago helper function."""

    def test_time_ago_none(self):
        """None timestamp returns 'never'."""
        assert _time_ago(None) == "never"

    def test_time_ago_just_now(self):
        """Very recent timestamp returns 'just now'."""
        ts = datetime.now(timezone.utc).isoformat()
        assert _time_ago(ts) == "just now"

    def test_time_ago_seconds(self):
        """Timestamp a few seconds ago returns 'Xs ago'."""
        ts = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        result = _time_ago(ts)
        assert "s ago" in result
        # Should be approximately 5.0s
        val = float(result.replace("s ago", ""))
        assert 4.5 <= val <= 5.5

    def test_time_ago_minutes(self):
        """Timestamp minutes ago returns 'Xm ago'."""
        ts = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()
        result = _time_ago(ts)
        assert "m ago" in result
        val = float(result.replace("m ago", ""))
        assert 2.9 <= val <= 3.1

    def test_time_ago_hours(self):
        """Timestamp hours ago returns 'Xh ago'."""
        ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        result = _time_ago(ts)
        assert "h ago" in result
        val = float(result.replace("h ago", ""))
        assert 1.9 <= val <= 2.1

    def test_time_ago_days(self):
        """Timestamp days ago returns 'Xd ago'."""
        ts = (datetime.now(timezone.utc) - timedelta(days=1, hours=2)).isoformat()
        result = _time_ago(ts)
        assert "d ago" in result
        val = float(result.replace("d ago", ""))
        assert 1.0 <= val <= 1.1

    def test_time_ago_z_suffix(self):
        """ISO timestamp with Z suffix is handled correctly."""
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        result = _time_ago(ts)
        assert result == "just now"

    def test_time_ago_invalid(self):
        """Invalid timestamp string returns 'unknown'."""


class TestStatusPairsButton:
    """T-037 / ADR-013 D1: the Status → Pairs button handler must
    read the live strategy's active pairs from `get_metrics()` and
    reply with the `get_pairs_keyboard(active_pairs)` inline
    keyboard. The handler is a thin delegator (the keyboard builder
    is unit-tested in test_telegram_bot_keyboards.py).
    """

    @pytest.mark.asyncio
    async def test_status_pairs_button_lists_active_pairs(self):
        """When the runner has a ``pairs_strategy`` with active
        pairs, the reply text mentions them and the inline keyboard
        is the result of `get_pairs_keyboard(active_pairs)`."""
        fake_strategy = MagicMock()
        fake_strategy.get_metrics.return_value = {
            "active_pairs": [("BTCUSDT", "ETHUSDT"), ("SOLUSDT", "ADAUSDT")],
            "expired_pairs": [],
        }
        fake_runner = MagicMock()
        fake_runner.strategies = {"pairs_strategy": fake_strategy}

        fake_message = MagicMock()
        fake_message.reply_text = AsyncMock()

        with patch("src.telegram_bot.handlers.get_runner", return_value=fake_runner):
            await handle_status_pairs_button(None, fake_message)

        fake_message.reply_text.assert_awaited_once()
        text, kwargs = (
            fake_message.reply_text.call_args.args[0],
            fake_message.reply_text.call_args.kwargs,
        )
        assert "Active: 2" in text
        assert "🚫 Invalidate" in text  # guidance text

        # The keyboard markup is the one returned by get_pairs_keyboard
        reply_markup = kwargs.get("reply_markup")
        assert reply_markup is not None
        # Cross-check: the markup renders the Invalidate buttons
        # for both pairs.
        from tests.unit.test_telegram_bot_keyboards import _callback_data

        data = _callback_data(reply_markup)
        assert "invalidate:BTCUSDT:ETHUSDT" in data
        assert "invalidate:SOLUSDT:ADAUSDT" in data

    @pytest.mark.asyncio
    async def test_status_pairs_button_handles_missing_strategy(self):
        """When ``pairs_strategy`` is not in ``runner.strategies``,
        the handler replies with a warning + the status submenu
        keyboard (not the Pairs submenu)."""
        fake_runner = MagicMock()
        # Strategies dict is non-empty (truthy) but lacks pairs_strategy
        fake_runner.strategies = {"trend_strategy": MagicMock()}

        fake_message = MagicMock()
        fake_message.reply_text = AsyncMock()

        with patch("src.telegram_bot.handlers.get_runner", return_value=fake_runner):
            await handle_status_pairs_button(None, fake_message)

        fake_message.reply_text.assert_awaited_once()
        text = fake_message.reply_text.call_args.args[0]
        assert "not configured" in text

    @pytest.mark.asyncio
    async def test_status_pairs_button_handles_no_active_pairs(self):
        """When ``pairs_strategy`` has no active pairs, the handler
        still shows the submenu with a no-op keyboard (so the
        operator sees the empty state + a Refresh button)."""
        fake_strategy = MagicMock()
        fake_strategy.get_metrics.return_value = {
            "active_pairs": [],
            "expired_pairs": [("FOOUSDT", "BARUSDT")],
        }
        fake_runner = MagicMock()
        fake_runner.strategies = {"pairs_strategy": fake_strategy}

        fake_message = MagicMock()
        fake_message.reply_text = AsyncMock()

        with patch("src.telegram_bot.handlers.get_runner", return_value=fake_runner):
            await handle_status_pairs_button(None, fake_message)

        fake_message.reply_text.assert_awaited_once()
        text = fake_message.reply_text.call_args.args[0]
        assert "Active: 0" in text
        assert "Expired (exit-only): 1" in text

        from tests.unit.test_telegram_bot_keyboards import _callback_data

        reply_markup = fake_message.reply_text.call_args.kwargs.get("reply_markup")
        # No active pairs → single noop button
        assert _callback_data(reply_markup) == ["noop"]
        assert _time_ago("not-a-timestamp") == "unknown"


class TestFormatStrategyStatus:
    """T-038 / ADR-014 D4: the ``_format_strategy_status`` helper
    must surface the current ``pause_level`` for a single strategy.

    The ``Status → Strategy`` button now shows a compact strategy
    list with inline drill-down; detailed pause-level rendering
    is delegated to ``_format_strategy_status``.
    """

    def test_format_strategy_status_shows_pause_level_full(self):
        """A strategy with ``pause_label="Full"`` shows
        ``Pause level: Full`` in the status text."""
        fake_strategy = MagicMock()
        fake_strategy.get_metrics.return_value = {
            "total_pairs": 0,
            "pairs": [],
            "active_pairs": [],
            "expired_pairs": [],
            "pause_label": "Full",
            "entries_paused": False,
            "exits_paused": False,
            "last_tick_per_symbol": {},
            "pair_history_progress": {},
        }
        fake_strategy.is_listening = True

        text = _format_strategy_status("pairs_strategy", fake_strategy)
        assert "Pause level: Full" in text
        assert "blocked" not in text

    def test_format_strategy_status_shows_pause_level_entries(self):
        """A strategy with ``pause_label="Entries paused"`` shows
        ``Pause level: Entries paused`` and ``(entries blocked)``."""
        fake_strategy = MagicMock()
        fake_strategy.get_metrics.return_value = {
            "total_pairs": 0,
            "pairs": [],
            "active_pairs": [],
            "expired_pairs": [],
            "pause_label": "Entries paused",
            "entries_paused": True,
            "exits_paused": False,
            "last_tick_per_symbol": {},
            "pair_history_progress": {},
        }
        fake_strategy.is_listening = True

        text = _format_strategy_status("pairs_strategy", fake_strategy)
        assert "Pause level: Entries paused" in text
        assert "entries blocked" in text
        assert "exits blocked" not in text

    def test_format_strategy_status_shows_pause_level_entries_and_exits(self):
        """A strategy with ``pause_label="Entries+exits paused"``
        shows both ``entries blocked`` and ``exits blocked``."""
        fake_strategy = MagicMock()
        fake_strategy.get_metrics.return_value = {
            "total_pairs": 0,
            "pairs": [],
            "active_pairs": [],
            "expired_pairs": [],
            "pause_label": "Entries+exits paused",
            "entries_paused": True,
            "exits_paused": True,
            "last_tick_per_symbol": {},
            "pair_history_progress": {},
        }
        fake_strategy.is_listening = True

        text = _format_strategy_status("pairs_strategy", fake_strategy)
        assert "Pause level: Entries+exits paused" in text
        assert "entries blocked" in text
        assert "exits blocked" in text

    def test_format_strategy_status_omits_pause_level_when_not_listening(self):
        """A strategy with ``is_listening=False`` does NOT show
        a ``Pause level:`` line."""
        fake_strategy = MagicMock()
        fake_strategy.get_metrics.return_value = {
            "total_pairs": 0,
            "pairs": [],
            "active_pairs": [],
            "expired_pairs": [],
            "pause_label": "Full",
            "entries_paused": False,
            "exits_paused": False,
            "last_tick_per_symbol": {},
            "pair_history_progress": {},
        }
        fake_strategy.is_listening = False

        text = _format_strategy_status("pairs_strategy", fake_strategy)
        assert "Pause level:" not in text
        assert "Listening: no" in text

    def test_format_strategy_status_pair_shows_history_progress(self):
        """The pair branch surfaces per-pair tick accumulation
        (``accumulated/needed``) under a ``History progress`` header."""
        fake_strategy = MagicMock()
        fake_strategy.get_metrics.return_value = {
            "total_pairs": 1,
            "pairs": [("BTCUSDT", "ETHUSDT")],
            "active_pairs": [("BTCUSDT", "ETHUSDT")],
            "expired_pairs": [],
            "pair_expiry": {},
            "pause_label": "Full",
            "entries_paused": False,
            "exits_paused": False,
            "last_tick_per_symbol": {},
            "pair_history_progress": {
                ("BTCUSDT", "ETHUSDT"): {
                    "BTCUSDT": {"accumulated": 150, "needed": 200},
                    "ETHUSDT": {"accumulated": 200, "needed": 200},
                }
            },
        }
        fake_strategy.is_listening = True

        text = _format_strategy_status("pairs_strategy", fake_strategy)
        assert "History progress:" in text
        assert "BTCUSDT/ETHUSDT:" in text
        assert "BTCUSDT 150/200" in text
        assert "ETHUSDT 200/200" in text

    def test_format_strategy_status_basket_shows_last_tick(self):
        """The basket branch surfaces per-symbol last tick time
        instead of history progress."""
        fake_strategy = MagicMock(spec=BasketStrategy)
        fake_strategy.get_metrics.return_value = {
            "active_baskets": 1,
            "basket_assets": [["BTC", "ETH", "SOL"]],
            "last_tick_per_symbol": {
                "BTC": "2026-06-28T12:00:00+00:00",
                "ETH": "2026-06-28T12:00:05+00:00",
                "SOL": None,
            },
            "pause_label": "Full",
            "entries_paused": False,
            "exits_paused": False,
        }
        fake_strategy.is_listening = True

        text = _format_strategy_status("basket_strategy", fake_strategy)
        assert "Per-symbol last tick:" in text
        assert "BTC" in text
        assert "ETH" in text
        assert "SOL — never" in text

    def test_format_strategy_status_basket_shows_expiry_remaining(self):
        """Basket branch renders remaining time until expiry per basket.

        Mirrors the pairs expiry rendering (``expires in X.Xh`` /
        ``expired (exit only)``) but keyed off ``basket_expiry``, which
        the ``BasketStrategy.get_metrics`` exposes keyed by the
        ``A/B/C`` display label.
        """
        now = datetime.now(timezone.utc)
        future = now + timedelta(hours=2, minutes=24)  # ~2.4h
        past = now - timedelta(hours=1)
        fake_strategy = MagicMock(spec=BasketStrategy)
        fake_strategy.get_metrics.return_value = {
            "active_baskets": 2,
            "basket_assets": [["BTC", "ETH", "SOL"], ["DOGE", "XRP", "ADA"]],
            "basket_expiry": {
                "BTC/ETH/SOL": future.isoformat(),
                "DOGE/XRP/ADA": past.isoformat(),
            },
            "pause_label": "Full",
            "entries_paused": False,
            "exits_paused": False,
        }
        fake_strategy.is_listening = True

        text = _format_strategy_status("basket_strategy", fake_strategy)
        assert "BTC/ETH/SOL — active (expires in 2.4h)" in text
        assert "DOGE/XRP/ADA — expired (exit only)" in text

    def test_format_strategy_status_basket_no_expiry_falls_back(self):
        """A basket missing from ``basket_expiry`` renders the safe fallback."""
        fake_strategy = MagicMock(spec=BasketStrategy)
        fake_strategy.get_metrics.return_value = {
            "active_baskets": 1,
            "basket_assets": [["BTC", "ETH", "SOL"]],
            "basket_expiry": {},
            "pause_label": "Full",
            "entries_paused": False,
            "exits_paused": False,
        }
        fake_strategy.is_listening = True

        text = _format_strategy_status("basket_strategy", fake_strategy)
        assert "BTC/ETH/SOL — active (no expiry)" in text
