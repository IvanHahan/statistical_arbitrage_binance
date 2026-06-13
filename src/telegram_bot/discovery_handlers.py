"""Command and callback handlers for the pair discovery flow."""

from pyrogram import Client
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from src.pair_discovery import get_top_symbols_by_volume
from src.pair_discovery.job import PairDiscoveryJob
from src.runner import get_runner
from src.utils.logging import logger

from .discovery_state import DiscoverySession, DiscoveryState
from .keyboards import (
    get_discovery_results_keyboard,
    get_discovery_universe_keyboard,
    get_main_keyboard,
)


# =============================================================================
# Command / Button Entry Points
# =============================================================================


async def handle_discover_pairs(client: Client, message: Message) -> None:
    """Handle /discover_pairs command."""
    chat_id = message.chat.id
    session = DiscoveryState.create(chat_id)
    session.step = "universe"

    await message.reply_text(
        "🔍 Pair Discovery\n\n" "Select a universe of symbols to scan:",
        reply_markup=get_discovery_universe_keyboard(),
    )


async def handle_discover_pairs_button(client: Client, message: Message) -> None:
    """Handle the persistent keyboard 'Discover Pairs' button."""
    await handle_discover_pairs(client, message)


# =============================================================================
# Callback Router
# =============================================================================


async def handle_discovery_callback(callback_query: CallbackQuery) -> None:
    """Route discovery-related callback queries to the appropriate handler."""
    data = (callback_query.data or "").strip()
    chat_id = callback_query.message.chat.id

    if data == "discover:cancel":
        await _handle_cancel_discovery(callback_query)
        return

    session = DiscoveryState.get(chat_id)
    if not session:
        await callback_query.answer(
            "Discovery session expired. Start again with /discover_pairs"
        )
        return

    if data.startswith("discover:universe:"):
        await _handle_universe_selection(callback_query, data, session)
    elif data.startswith("discover:toggle:"):
        await _handle_pair_toggle(callback_query, data, session)
    elif data == "discover:confirm":
        await _handle_confirm_pairs(callback_query, session)
    elif data == "discover:rescan":
        await _handle_rescan(callback_query, session)
    elif data == "discover:auto_toggle":
        await _handle_auto_toggle(callback_query, session)
    else:
        await callback_query.answer("Unknown discovery action.")


# =============================================================================
# Flow Step Handlers
# =============================================================================


async def _handle_universe_selection(
    callback_query: CallbackQuery, data: str, session: DiscoverySession
) -> None:
    """Process universe selection and start discovery immediately."""
    await callback_query.answer()

    universe_type = data.split(":", 2)[2]
    runner = get_runner()

    if universe_type == "current":
        session.universe = list(runner.config.market_collector.symbols)
    elif universe_type == "top20":
        session.universe = await _get_top_k_universe(runner, 20)
    elif universe_type == "top50":
        session.universe = await _get_top_k_universe(runner, 50)
    elif universe_type == "top100":
        session.universe = await _get_top_k_universe(runner, 100)
    else:
        await callback_query.answer("Unknown universe type.", show_alert=True)
        return

    if not session.universe or len(session.universe) < 2:
        await callback_query.edit_message_text(
            "⚠️ Not enough symbols in the selected universe.\n"
            "Please choose a different option or add more symbols to the config.",
            reply_markup=get_discovery_universe_keyboard(),
        )
        return

    session.step = "scanning"
    await callback_query.edit_message_text(
        f"🔍 Scanning {len(session.universe)} symbols "
        f"({len(session.universe) * (len(session.universe) - 1) // 2} pairs)\n\n"
        "⏳ This may take 30-60 seconds..."
    )

    await _run_discovery(callback_query, session)


async def _run_discovery(
    callback_query: CallbackQuery, session: DiscoverySession
) -> None:
    """Execute pair discovery and display results."""
    runner = get_runner()

    # Read lookback from strategy config (fixed, not user-selected)
    strategy = runner.strategies.get(session.strategy_name)
    if strategy and hasattr(strategy.config, "pair_source"):
        lookback_days = strategy.config.pair_source.lookback_days
    else:
        lookback_days = 30  # fallback default

    try:
        results = await runner.discover_pairs(
            universe=session.universe,
            lookback_days=lookback_days,
        )
    except Exception as e:
        logger.error(f"Pair discovery failed: {e}")
        await callback_query.edit_message_text(
            f"⚠️ Discovery failed:\n{e}\n\n"
            "You can try again or choose different parameters.",
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🔄 Retry", callback_data="discover:rescan")],
                    [
                        InlineKeyboardButton(
                            "❌ Cancel", callback_data="discover:cancel"
                        )
                    ],
                ]
            ),
        )
        return

    session.results = results
    session.step = "selecting"

    if session.auto_select and results:
        session.selected_pairs = set(range(len(results)))

    text = _format_results_text(session)
    await callback_query.edit_message_text(
        text,
        reply_markup=get_discovery_results_keyboard(session),
    )


def _format_results_text(session: DiscoverySession) -> str:
    """Build the results display message."""
    total_pairs = len(session.universe) * (len(session.universe) - 1) // 2

    if not session.results:
        return (
            f"❌ No valid pairs found.\n"
            f"Scanned {total_pairs} pairs from {len(session.universe)} symbols.\n\n"
            "Try a larger universe."
        )

    lines = [
        f"Discovered {len(session.results)} valid pairs "
        f"(scanned {total_pairs} pairs):\n",
    ]

    for i, dp in enumerate(session.results):
        checkbox = "☑" if i in session.selected_pairs else "☐"
        z_sign = "+" if dp.current_zscore >= 0 else ""
        lines.append(
            f"{checkbox} {dp.pair[0]}/{dp.pair[1]}  "
            f"| c={dp.correlation:.2f}  "
            f"| hl={dp.half_life_hours:.1f}h  "
            f"| z={z_sign}{dp.current_zscore:.2f}"
        )

    if session.selected_pairs:
        lines.append(f"\nSelected: {len(session.selected_pairs)} pair(s)")

    return "\n".join(lines)


async def _handle_pair_toggle(
    callback_query: CallbackQuery, data: str, session: DiscoverySession
) -> None:
    """Toggle selection of a discovered pair."""
    await callback_query.answer()

    idx_str = data.split(":", 2)[2]
    try:
        idx = int(idx_str)
    except ValueError:
        return

    if idx in session.selected_pairs:
        session.selected_pairs.discard(idx)
    else:
        session.selected_pairs.add(idx)

    text = _format_results_text(session)
    await callback_query.edit_message_text(
        text,
        reply_markup=get_discovery_results_keyboard(session),
    )


async def _handle_confirm_pairs(
    callback_query: CallbackQuery, session: DiscoverySession
) -> None:
    """Confirm selected pairs and update the strategy."""
    await callback_query.answer()

    if not session.selected_pairs:
        await callback_query.answer("No pairs selected.", show_alert=True)
        return

    selected = [session.results[i] for i in sorted(session.selected_pairs)]
    runner = get_runner()

    await callback_query.edit_message_text(
        f"⏳ Updating strategy '{session.strategy_name}' "
        f"with {len(selected)} pair(s)..."
    )

    try:
        strategy = runner.strategies.get(session.strategy_name)
        if not strategy:
            raise ValueError(f"Strategy '{session.strategy_name}' not found")

        # T-026 / ADR-009: the manual discovery job no longer takes a
        # ``strategy=`` arg — the job is decoupled from the strategy.
        # ``publish_results`` persists + publishes the ``pairs:updated``
        # + ``discovery:completed`` events; the strategy (which is
        # already in ``runner.strategies`` and registered as a
        # ``pairs:updated`` consumer) handles the keep/obsolete
        # decision in ``update_pairs``.
        job = PairDiscoveryJob(
            strategy_name=session.strategy_name,
            exchange_client=runner.exchange_client,
            publisher=runner.publisher,
            db_pool=runner.db,
            process_pool=runner.process_pool,
            crud=runner.discovered_pair_crud,
            fallback_symbols=runner.config.market_collector.symbols,
            discovery_config=runner.config.discovery_engine,
        )
        selected_dicts = [dp.to_dict() for dp in selected]
        await job.publish_results(selected_dicts)
    except Exception as e:
        logger.error(f"Failed to update strategy pairs: {e}")
        await callback_query.edit_message_text(
            f"⚠️ Failed to update strategy:\n{e}\n\n"
            "Please try again or check the strategy configuration.",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "🔄 Retry", callback_data="discover:confirm"
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            "❌ Cancel", callback_data="discover:cancel"
                        )
                    ],
                ]
            ),
        )
        return

    session.step = "done"
    pairs_str = ", ".join(f"{dp.pair[0]}/{dp.pair[1]}" for dp in selected)
    await callback_query.edit_message_text(
        f"✅ Strategy '{session.strategy_name}' updated!\n\n"
        f"Pairs: {pairs_str}\n\n"
        "Use /discover_pairs to run discovery again.",
        reply_markup=get_main_keyboard(),
    )
    DiscoveryState.clear(session.chat_id)


async def _handle_rescan(
    callback_query: CallbackQuery, session: DiscoverySession
) -> None:
    """Re-run discovery with the same parameters."""
    await callback_query.answer()

    session.results = []
    session.selected_pairs = set()
    session.step = "scanning"

    await callback_query.edit_message_text(
        f"🔍 Rescanning {len(session.universe)} symbols "
        f"({len(session.universe) * (len(session.universe) - 1) // 2} pairs)\n\n"
        "⏳ This may take 30-60 seconds..."
    )

    await _run_discovery(callback_query, session)


async def _handle_cancel_discovery(callback_query: CallbackQuery) -> None:
    """Cancel the discovery flow and clear session state."""
    await callback_query.answer("Discovery cancelled.")

    chat_id = callback_query.message.chat.id
    DiscoveryState.clear(chat_id)

    await callback_query.edit_message_text(
        "❌ Discovery cancelled.\n\nUse /discover_pairs to start again.",
        reply_markup=get_main_keyboard(),
    )


async def _handle_auto_toggle(
    callback_query: CallbackQuery, session: DiscoverySession
) -> None:
    """Toggle auto-select all discovered pairs."""
    await callback_query.answer()

    session.auto_select = not session.auto_select

    if session.auto_select:
        session.selected_pairs = set(range(len(session.results)))
    else:
        session.selected_pairs = set()

    text = _format_results_text(session)
    await callback_query.edit_message_text(
        text,
        reply_markup=get_discovery_results_keyboard(session),
    )


# =============================================================================
# Helpers
# =============================================================================


async def _get_top_k_universe(runner, k: int) -> list:
    """Fetch top K USDT pairs by 24h quote volume."""
    try:
        symbols = await get_top_symbols_by_volume(runner.exchange_client, k=k)
        if not symbols:
            logger.warning(
                f"Volume-based top-{k} returned empty; falling back to config symbols"
            )
            return list(runner.config.market_collector.symbols)[:k]
        return symbols
    except Exception as e:
        logger.error(f"Failed to get top-k universe: {e}")
        config_symbols = list(runner.config.market_collector.symbols)
        return config_symbols[:k]
