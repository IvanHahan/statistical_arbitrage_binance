"""Unit tests for Telegram status helper functions."""

from datetime import datetime, timedelta, timezone

import pytest

from src.telegram_bot.handlers import _time_ago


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
        assert _time_ago("not-a-timestamp") == "unknown"
