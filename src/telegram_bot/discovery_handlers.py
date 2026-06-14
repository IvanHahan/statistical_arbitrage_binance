"""Command and callback handlers for the pair discovery flow.

The manual flow is a one-shot trigger: pressing the keyboard button or
``/discover_pairs`` schedules an immediate run of the singleton
:class:`src.pair_discovery.job.PairDiscoveryJob` via
:meth:`src.scheduler.scheduler.Scheduler.run_job_now`. The job's own
DB gate + lock decide whether to do work; the operator is notified when
the ``discovery:completed`` stream event fires. There is no in-chat
pair-selection step — that responsibility lives with the strategy's
``update_pairs`` keep/obsolete policy on the ``pairs:updated`` event
(ADR-009 D2).
"""

from pyrogram import Client
from pyrogram.types import Message

from src.runner import get_runner
from src.utils.logging import logger


JOB_ID = "pair_discovery"


async def _trigger_discovery_now(message: Message) -> None:
    """Fire the singleton :class:`PairDiscoveryJob` immediately.

    Resolves the runner, validates the job is configured, and calls
    :meth:`Scheduler.run_job_now` on the same path the runner uses when
    ``start_strategy("pairs_strategy")`` enables discovery. Reply
    text is a one-shot status message; the operator learns the outcome
    from the ``discovery:completed`` alert that the job publishes.
    """
    runner = get_runner()
    scheduler = getattr(runner, "scheduler", None)
    if scheduler is None:
        await message.reply_text(
            "⚠️ Scheduler is not initialised yet. "
            "Start the bot with /start before triggering discovery."
        )
        return

    try:
        scheduler.run_job_now(JOB_ID)
    except KeyError:
        await message.reply_text(
            "⚠️ Pair discovery job is not configured. "
            "Check that the runner wired the pair_discovery job."
        )
        return
    except RuntimeError as e:
        logger.error("Failed to trigger pair discovery: %s", e)
        await message.reply_text(f"⚠️ Failed to trigger pair discovery:\n{e}")
        return

    await message.reply_text(
        "🔍 Pair Discovery Triggered\n\n"
        "The pair_discovery job is now running. "
        "You will be notified when it completes."
    )


async def handle_discover_pairs(client: Client, message: Message) -> None:
    """Handle /discover_pairs command."""
    await _trigger_discovery_now(message)


async def handle_discover_pairs_button(client: Client, message: Message) -> None:
    """Handle the persistent keyboard 'Discover Pairs' button."""
    await _trigger_discovery_now(message)
