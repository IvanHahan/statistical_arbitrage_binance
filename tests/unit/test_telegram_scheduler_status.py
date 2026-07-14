"""Unit tests for the Telegram scheduler status handler."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.scheduler import JobState, SchedulerJobStatus
from src.telegram_bot.handlers import handle_status_scheduler_button


@pytest.fixture
def message():
    """Return a mocked Telegram message with an async reply_text."""
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    return msg


@pytest.mark.asyncio
async def test_handle_status_scheduler_button_warns_when_missing(message):
    """If the runner has no scheduler, the handler warns the operator."""
    with patch("src.telegram_bot.handlers.get_runner", return_value=None):
        await handle_status_scheduler_button(MagicMock(), message)

    message.reply_text.assert_awaited_once()
    text = message.reply_text.await_args[0][0]
    assert "Scheduler not available" in text


@pytest.mark.asyncio
async def test_handle_status_scheduler_button_renders_jobs(message):
    """The handler formats scheduler state and per-job status."""
    now = datetime.now(timezone.utc)
    next_run = now + timedelta(minutes=2, seconds=15)
    last_run = now - timedelta(minutes=3)

    scheduler = MagicMock()
    scheduler.started = True
    scheduler.get_job_status.return_value = [
        SchedulerJobStatus(
            job_id="market_collector_restart",
            name="market_collector_restart",
            interval_sec=300.0,
            enabled=True,
            state=JobState.IDLE,
            is_paused=False,
            registered=True,
            next_run_time=next_run,
            last_run_at=last_run,
        ),
        SchedulerJobStatus(
            job_id="disabled_job",
            name="disabled_job",
            interval_sec=900.0,
            enabled=False,
            state=JobState.IDLE,
            is_paused=False,
            registered=False,
            next_run_time=None,
            last_run_at=None,
        ),
    ]

    runner = MagicMock()
    runner.scheduler = scheduler

    with patch("src.telegram_bot.handlers.get_runner", return_value=runner):
        await handle_status_scheduler_button(MagicMock(), message)

    text = message.reply_text.await_args[0][0]
    assert "Scheduler Status" in text
    assert "Started" in text
    assert "market_collector_restart" in text
    assert "interval: 300s" in text
    assert "next run: in 2m" in text
    assert "last run: 3m ago" in text
    assert "disabled_job" in text
    assert "enabled: no" in text
    assert "registered: no" in text
    assert "next run: n/a" in text
    assert "last run: never" in text


@pytest.mark.asyncio
async def test_handle_status_scheduler_button_shows_empty_state(message):
    """The handler renders a friendly message when no jobs are configured."""
    scheduler = MagicMock()
    scheduler.started = False
    scheduler.get_job_status.return_value = []

    runner = MagicMock()
    runner.scheduler = scheduler

    with patch("src.telegram_bot.handlers.get_runner", return_value=runner):
        await handle_status_scheduler_button(MagicMock(), message)

    text = message.reply_text.await_args[0][0]
    assert "Stopped" in text
    assert "No jobs configured" in text


@pytest.mark.asyncio
async def test_handle_status_scheduler_button_formats_edge_cases(message):
    """The handler formats naive datetimes and overdue next-run times."""
    now = datetime.now(timezone.utc)
    naive_overdue = now - timedelta(seconds=30)
    # Strip timezone to exercise the tzinfo None branch.
    naive_overdue = naive_overdue.replace(tzinfo=None)

    scheduler = MagicMock()
    scheduler.started = True
    scheduler.get_job_status.return_value = [
        SchedulerJobStatus(
            job_id="edge_job",
            name="edge_job",
            interval_sec=60.0,
            enabled=True,
            state=JobState.IDLE,
            is_paused=False,
            registered=True,
            next_run_time=naive_overdue,
            last_run_at=None,
        ),
    ]

    runner = MagicMock()
    runner.scheduler = scheduler

    with patch("src.telegram_bot.handlers.get_runner", return_value=runner):
        await handle_status_scheduler_button(MagicMock(), message)

    text = message.reply_text.await_args[0][0]
    assert "edge_job" in text
    assert "next run: overdue" in text
