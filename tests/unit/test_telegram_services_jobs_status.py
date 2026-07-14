"""Unit tests for Telegram Status → Services / Jobs handlers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.scheduler import JobState, SchedulerJobStatus
from src.services.service import ServiceSnapshot
from src.telegram_bot.handlers import (
    _format_jobs_status_text,
    _format_services_status_text,
    _handle_job_pause_callback,
    _handle_service_stop_callback,
    handle_status_jobs_button,
    handle_status_services_button,
)


@pytest.fixture
def message():
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    return msg


@pytest.fixture
def callback_query():
    cq = MagicMock()
    cq.answer = AsyncMock()
    cq.edit_message_text = AsyncMock()
    return cq


def test_format_services_status_text_lists_registry_entries():
    snapshots = [
        ServiceSnapshot(
            service_id="postgres",
            name="Postgres",
            state="RUNNING",
            last_error=None,
            started_at=datetime.now(timezone.utc),
            manually_started=False,
        ),
        ServiceSnapshot(
            service_id="telegram_bot",
            name="Telegram Bot",
            state="STOPPED",
            last_error="boom",
            started_at=None,
            manually_started=False,
        ),
    ]
    text = _format_services_status_text(snapshots)
    assert "Registered Services" in text
    assert "Postgres (postgres)" in text
    assert "state: RUNNING" in text
    assert "Telegram Bot (telegram_bot)" in text
    assert "last error: boom" in text


def test_format_jobs_status_text_includes_next_and_last_run():
    now = datetime.now(timezone.utc)
    scheduler = MagicMock()
    scheduler.started = True
    scheduler.get_job_status.return_value = [
        SchedulerJobStatus(
            job_id="basket_discovery:basket_strategy_3",
            name="basket_discovery_3",
            interval_sec=900.0,
            enabled=True,
            state=JobState.IDLE,
            is_paused=False,
            registered=True,
            next_run_time=now + timedelta(minutes=5),
            last_run_at=now - timedelta(minutes=2),
        )
    ]
    text = _format_jobs_status_text(scheduler)
    assert "Scheduled Jobs" in text
    assert "basket_discovery:basket_strategy_3" in text
    assert "next run: in 4m" in text or "next run: in 5m" in text
    assert "last run: 2m ago" in text


@pytest.mark.asyncio
async def test_handle_status_services_button_warns_when_missing_registry(message):
    with patch("src.telegram_bot.handlers.get_runner", return_value=MagicMock(service_registry=None)):
        await handle_status_services_button(MagicMock(), message)

    assert "Service registry not available" in message.reply_text.await_args[0][0]


@pytest.mark.asyncio
async def test_handle_status_services_button_renders_inline_keyboard(message):
    registry = MagicMock()
    registry.get_status.return_value = [
        ServiceSnapshot(
            service_id="redis",
            name="Redis",
            state="RUNNING",
            last_error=None,
            started_at=None,
            manually_started=False,
        )
    ]
    runner = MagicMock(service_registry=registry)

    with patch("src.telegram_bot.handlers.get_runner", return_value=runner):
        await handle_status_services_button(MagicMock(), message)

    text = message.reply_text.await_args[0][0]
    markup = message.reply_text.await_args[1]["reply_markup"]
    assert "Redis (redis)" in text
    callback_data = [
        btn.callback_data for row in markup.inline_keyboard for btn in row
    ]
    assert "svc_stop:redis" in callback_data
    assert "services_status_refresh" in callback_data


@pytest.mark.asyncio
async def test_handle_status_jobs_button_renders_controls(message):
    scheduler = MagicMock()
    scheduler.started = True
    scheduler.get_job_status.return_value = [
        SchedulerJobStatus(
            job_id="position_reconciler",
            name="position_reconciler",
            interval_sec=60.0,
            enabled=True,
            state=JobState.PAUSED,
            is_paused=True,
            registered=False,
            next_run_time=None,
            last_run_at=None,
        )
    ]
    runner = MagicMock(scheduler=scheduler)

    with patch("src.telegram_bot.handlers.get_runner", return_value=runner):
        await handle_status_jobs_button(MagicMock(), message)

    markup = message.reply_text.await_args[1]["reply_markup"]
    callback_data = [
        btn.callback_data for row in markup.inline_keyboard for btn in row
    ]
    assert "job_pause:position_reconciler" in callback_data
    assert "job_resume:position_reconciler" in callback_data
    assert "job_run:position_reconciler" in callback_data


@pytest.mark.asyncio
async def test_service_stop_callback_stops_and_refreshes(callback_query):
    registry = MagicMock()
    registry.get_status.return_value = []
    registry.stop = AsyncMock()
    runner = MagicMock(service_registry=registry)

    with patch(
        "src.telegram_bot.handlers._render_services_status",
        AsyncMock(),
    ) as render:
        await _handle_service_stop_callback(
            MagicMock(),
            callback_query,
            "svc_stop:redis",
            runner,
        )

    registry.stop.assert_awaited_once_with("redis")
    render.assert_awaited_once()


@pytest.mark.asyncio
async def test_job_pause_callback_pauses_and_refreshes(callback_query):
    scheduler = MagicMock()
    scheduler.get_job_status.return_value = []
    runner = MagicMock(scheduler=scheduler)

    with patch("src.telegram_bot.handlers._render_jobs_status", AsyncMock()) as render:
        await _handle_job_pause_callback(
            MagicMock(),
            callback_query,
            "job_pause:basket_discovery:basket_strategy_3",
            runner,
        )

    scheduler.pause_job.assert_called_once_with("basket_discovery:basket_strategy_3")
    render.assert_awaited_once()
