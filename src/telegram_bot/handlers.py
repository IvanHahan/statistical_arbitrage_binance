"""Message and callback handlers for Telegram bot."""

from datetime import datetime, timezone
from typing import Any, Optional

from loguru import logger
from pyrogram import Client
from pyrogram.types import CallbackQuery, Message

from src.domain import Position
from src.position_manager import get_position_manager
from src.runner import get_runner
from src.strategies.basket_strategy import BasketStrategy
from src.telegram_bot.utils import TELEGRAM_MAX_MESSAGE_LENGTH, split_message
from src.trade_manager import get_trade_manager
from src.utils.visualization import draw_bar_chart, draw_pie_chart

from .keyboards import (
    PAUSE_LEVEL_ENTRIES,
    PAUSE_LEVEL_ENTRIES_AND_EXITS,
    PAUSE_LEVEL_NONE,
    StrategyState,
    get_invalidate_confirm_keyboard,
    get_main_keyboard,
    get_pairs_keyboard,
    get_positions_keyboard,
    get_positions_strategy_keyboard,
    get_shutdown_confirm_keyboard,
    get_status_keyboard,
    get_strategies_keyboard,
    get_strategy_pause_submenu,
    get_strategy_status_back_keyboard,
    get_strategy_status_keyboard,
    pause_level_label,
)


async def _safe_edit_or_send(
    client: Client,
    callback_query: CallbackQuery,
    text: str,
    reply_markup: Any = None,
) -> None:
    """Edit callback message, or send chunked if text exceeds the limit."""
    if len(text) <= TELEGRAM_MAX_MESSAGE_LENGTH:
        await callback_query.edit_message_text(text, reply_markup=reply_markup)
    else:
        await callback_query.answer()
        chat_id = callback_query.message.chat.id
        await callback_query.message.delete()
        for chunk in split_message(text):
            await client.send_message(
                chat_id=chat_id,
                text=chunk,
                reply_markup=reply_markup,
            )
            reply_markup = None


async def _safe_reply(message: Message, text: str, reply_markup: Any = None) -> None:
    """Reply with *text*, splitting into multiple messages if too long."""
    chunks = split_message(text)
    for i, chunk in enumerate(chunks):
        kwargs = {"reply_markup": reply_markup} if i == 0 else {}
        await message.reply_text(chunk, **kwargs)


def _strategy_states(runner: Any) -> dict[str, StrategyState]:
    """Build the ``{strategy_name: StrategyState}`` mapping for the
    strategies keyboard.

    Reads the live ``runner.strategies`` dict exactly once per call and
    returns a snapshot of each strategy's ``is_listening`` flag and
    ``pause_level`` (the new ADR-014 D1/D4 fields). Empty when
    ``runner`` is None or has no strategies.

    Strategies that do not implement ``set_pause_level`` (i.e. not
    ``PairsStrategy``) get ``pause_level="none"`` and a normal
    ``is_listening`` snapshot — the new 3-way button logic
    (Pause… / Resume / Change pause) only appears for strategies
    that opted into the pause-level contract.

    Used by all ``get_strategies_keyboard`` call sites in this module
    to keep the keyboard builder pure (T-022 cleanup + ADR-014 D4
    invariant).
    """
    strategies = getattr(runner, "strategies", None) or {}
    result: dict[str, StrategyState] = {}
    for name, strat in strategies.items():
        is_listening = bool(getattr(strat, "is_listening", False))
        pause_level = getattr(strat, "pause_level", PAUSE_LEVEL_NONE)
        # PauseLevel is a str Enum; .value is the string form.
        pause_value = (
            pause_level.value if hasattr(pause_level, "value") else str(pause_level)
        )
        result[name] = StrategyState(is_listening=is_listening, pause_level=pause_value)
    return result


def _is_dry_run_active() -> bool:
    """Read the global ``ExecutionConfig.dry_run`` flag with a safe
    default of ``False`` when the runner is not initialised
    (ADR-015 D1 / D5).

    Used by both the chat-text ``_dry_run_badge`` prefix and the
    reply-keyboard builders (``get_main_keyboard`` /
    ``get_statistics_keyboard`` / ``get_status_keyboard``) so both
    surfaces see the same value via one helper. The flag is
    structurally immutable at runtime — there is no setter, no
    dispatcher, no Telegram UI; the only way to change it is to
    edit the env file and restart the container.
    """
    runner = get_runner()
    if runner is None:
        return False
    try:
        return bool(runner.config.execution.dry_run)
    except AttributeError:
        return False


def _dry_run_badge() -> str:
    """Return a short prefix string for the main menu when the
    ``ExecutionConfig.dry_run`` flag is on (ADR-015 D1 / D5).

    The flag is structurally immutable at runtime — there is no
    setter on any component, no Telegram UI, no flip-ON guard. The
    bot only reads the value via ``Runner.config.execution.dry_run``
    and surfaces it in operator-facing text. When the runner is
    not initialised or the flag is off, the prefix is empty so the
    main menu copy is unchanged.
    """
    return "🧪 DRY-RUN\n" if _is_dry_run_active() else ""


def _read_pause_level(runner: Any, strategy_name: str) -> str:
    """Read the current ``pause_level`` value for a strategy, with a
    safe default of ``PAUSE_LEVEL_NONE`` if the strategy is missing
    or does not implement pause levels.

    Kept as a module-local helper so the submenu-rendering call sites
    do not duplicate the ``getattr + .value + str()`` chain.
    """
    strategies = getattr(runner, "strategies", None) or {}
    strat = strategies.get(strategy_name)
    if strat is None:
        return PAUSE_LEVEL_NONE
    level = getattr(strat, "pause_level", PAUSE_LEVEL_NONE)
    if hasattr(level, "value"):
        return str(level.value)
    return str(level)


def format_position_message(position: Position) -> str:
    """Format a position as a readable message, open or closed."""
    is_open = position.status.lower() == "open"
    status_emoji = "🟢" if is_open else "🔴"

    # Determine profit emoji
    if is_open:
        pnl = position.total_unrealized_pnl
    else:
        pnl = position.total_realized_pnl

    if pnl > 0:
        profit_emoji = "💰"
    elif pnl < 0:
        profit_emoji = "🔻"
    else:
        profit_emoji = "⚪️"

    legs_info = "\n".join(
        f"  {leg.symbol}: {leg.side} ({leg.status}), "
        f"qty={leg.quantity}, entry={leg.entry_price}"
        for leg in position.legs
    )

    if is_open:
        return (
            f"{status_emoji} Open Position {profit_emoji}\n"
            f"ID: {position.id}\n"
            f"Strategy: {position.strategy_type}\n"
            f"Status: {position.status}\n"
            f"Unrealized PnL: {position.total_unrealized_pnl:.2f}\n"
            f"Expected PnL: {position.total_expected_pnl:.2f}\n"
            f"Entry Time: {position.entry_time}\n"
            f"Reason: {position.metadata.get('reason', 'N/A')}\n"
            f"Legs:\n{legs_info}"
        )
    else:
        partial_warning = ""
        if position.metadata.get("partial_close"):
            partial_warning = "\n⚠️ PARTIALLY CLOSED — some legs did not fill\n"
        return (
            f"{status_emoji} Closed Position {profit_emoji}"
            f"{partial_warning}"
            f"\nID: {position.id}\n"
            f"Strategy: {position.strategy_type}\n"
            f"Status: {position.status}\n"
            f"Realized PnL: {position.total_realized_pnl:.2f}\n"
            f"Expected PnL: {position.total_expected_pnl:.2f}\n"
            f"Closed Time: {position.close_time}\n"
            f"Reason: {position.metadata.get('reason', 'N/A')}\n"
            f"Legs:\n{legs_info}"
        )


def _time_ago(iso_timestamp: str | None) -> str:
    """Format a timestamp as human-readable 'X ago' string.

    Args:
        iso_timestamp: ISO format timestamp string, or None.

    Returns:
        Human-readable string like '1.2s ago' or 'never'.
    """
    if iso_timestamp is None:
        return "never"
    try:
        dt = datetime.fromisoformat(iso_timestamp.replace("Z", "+00:00"))
        delta = datetime.now(timezone.utc) - dt
        seconds = delta.total_seconds()
        if seconds < 1:
            return "just now"
        elif seconds < 60:
            return f"{seconds:.1f}s ago"
        elif seconds < 3600:
            return f"{seconds / 60:.1f}m ago"
        elif seconds < 86400:
            return f"{seconds / 3600:.1f}h ago"
        else:
            return f"{seconds / 86400:.1f}d ago"
    except Exception:
        return "unknown"


def _time_ago_dt(dt: Optional[datetime]) -> str:
    """Format a timezone-aware datetime as a human-readable 'X ago' string."""
    if dt is None:
        return "never"
    try:
        delta = datetime.now(timezone.utc) - dt
        seconds = delta.total_seconds()
        if seconds < 1:
            return "just now"
        elif seconds < 60:
            return f"{seconds:.0f}s ago"
        elif seconds < 3600:
            return f"{seconds / 60:.0f}m ago"
        elif seconds < 86400:
            return f"{seconds / 3600:.0f}h ago"
        else:
            return f"{seconds / 86400:.0f}d ago"
    except Exception:
        return "unknown"


def _humanize_seconds(seconds: float) -> str:
    """Format a positive duration as 'Xm Ys', 'Xh Ym', etc."""
    seconds = max(0.0, float(seconds))
    if seconds < 60:
        return f"{seconds:.0f}s"
    if seconds < 3600:
        minutes = int(seconds // 60)
        secs = int(seconds % 60)
        return f"{minutes}m {secs}s"
    if seconds < 86400:
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        return f"{hours}h {minutes}m"
    days = int(seconds // 86400)
    hours = int((seconds % 86400) // 3600)
    return f"{days}d {hours}h"


def format_position_concise(position: Position) -> str:
    """One-line compact position summary for the All Positions view."""
    is_open = position.status.lower() == "open"
    emoji = "🟢" if is_open else "🔴"
    pnl = position.total_unrealized_pnl if is_open else position.total_realized_pnl
    pnl_str = f"{pnl:+.2f}"
    legs = ", ".join(f"{leg.symbol} {leg.side}" for leg in position.legs)
    return (
        f"{emoji} [{position.strategy_type}] {position.id[:8]} PnL {pnl_str} | {legs}"
    )


def _format_strategy_status(name: str, strategy: Any) -> str:
    """Format status text for a single strategy."""
    is_listening = bool(getattr(strategy, "is_listening", False))
    status_emoji = "🟢" if is_listening else "🔴"
    lines: list[str] = [f"{status_emoji} {name}"]

    if hasattr(strategy, "get_metrics"):
        metrics = strategy.get_metrics()
        pause_label = metrics.get("pause_label", "Full")
        entries_paused = metrics.get("entries_paused", False)
        exits_paused = metrics.get("exits_paused", False)
        is_basket = isinstance(strategy, BasketStrategy)

        lines.append(f"  Listening: {'yes' if is_listening else 'no'}")
        if is_listening:
            lines.append(f"  Pause level: {pause_label}")
            if entries_paused or exits_paused:
                flags: list[str] = []
                if entries_paused:
                    flags.append("entries blocked")
                if exits_paused:
                    flags.append("exits blocked")
                lines.append(f"  ({', '.join(flags)})")

        if is_basket:
            total = metrics.get("active_baskets", 0)
            basket_assets = metrics.get("basket_assets", [])
            basket_expiry = metrics.get("basket_expiry", {})
            lines.append(f"  Baskets: {total}")
            if basket_assets:
                lines.append("")
                lines.append("  Baskets:")
                for assets in basket_assets:
                    label = "/".join(assets)
                    expiry_str = basket_expiry.get(label, "")
                    if expiry_str:
                        try:
                            expiry_dt = datetime.fromisoformat(
                                expiry_str.replace("Z", "+00:00")
                            )
                            remaining = expiry_dt - datetime.now(timezone.utc)
                            if remaining.total_seconds() > 0:
                                hours = remaining.total_seconds() / 3600
                                lines.append(
                                    f"    • {label} — active "
                                    f"(expires in {hours:.1f}h)"
                                )
                            else:
                                lines.append(
                                    f"    • {label} — expired (exit only)"
                                )
                        except Exception:
                            lines.append(f"    • {label} — active")
                    else:
                        lines.append(f"    • {label} — active (no expiry)")

            last_ticks = metrics.get("last_tick_per_symbol", {})
            if last_ticks:
                lines.append("")
                lines.append("  Per-symbol last tick:")
                for sym, ts in sorted(last_ticks.items()):
                    lines.append(f"    • {sym} — {_time_ago(ts)}")
        else:
            total_pairs = metrics.get("total_pairs", 0)
            pairs = metrics.get("pairs", [])
            active_pairs = metrics.get("active_pairs", [])
            lines.append(f"  Pairs: {total_pairs}")

            if pairs:
                lines.append("  ")
                lines.append("  Pairs:")
                for pair in pairs:
                    pair_str = f"{pair[0]}/{pair[1]}"
                    if pair in active_pairs:
                        pair_expiry = metrics.get("pair_expiry", {})
                        expiry_str = pair_expiry.get(pair_str, "")
                        if expiry_str:
                            try:
                                expiry_dt = datetime.fromisoformat(
                                    expiry_str.replace("Z", "+00:00")
                                )
                                remaining = expiry_dt - datetime.now(timezone.utc)
                                if remaining.total_seconds() > 0:
                                    hours = remaining.total_seconds() / 3600
                                    lines.append(
                                        f"    • {pair_str} — active "
                                        f"(expires in {hours:.1f}h)"
                                    )
                                else:
                                    lines.append(
                                        f"    • {pair_str} — expired (exit only)"
                                    )
                            except Exception:
                                lines.append(f"    • {pair_str} — active")
                        else:
                            lines.append(f"    • {pair_str} — active (no expiry)")
                    else:
                        lines.append(f"    • {pair_str} — expired (exit only)")

            history_progress = metrics.get("pair_history_progress", {})
            if history_progress:
                lines.append("  ")
                lines.append("  History progress:")
                for pair in pairs:
                    progress = history_progress.get(pair, {})
                    sym1, sym2 = pair
                    p1 = progress.get(sym1, {})
                    p2 = progress.get(sym2, {})
                    acc1 = p1.get("accumulated", 0)
                    need1 = p1.get("needed", 0)
                    acc2 = p2.get("accumulated", 0)
                    need2 = p2.get("needed", 0)
                    lines.append(
                        f"    • {sym1}/{sym2}: "
                        f"{sym1} {acc1}/{need1}, {sym2} {acc2}/{need2}"
                    )

            last_ticks = metrics.get("last_tick_per_symbol", {})
            if last_ticks:
                lines.append("  ")
                lines.append("  Per-symbol last tick:")
                for sym, ts in sorted(last_ticks.items()):
                    lines.append(f"    • {sym} — {_time_ago(ts)}")
    else:
        extra_info = None
        if hasattr(strategy, "pair"):
            extra_info = f"pair={getattr(strategy, 'pair')}"
        elif hasattr(strategy, "assets"):
            extra_info = f"assets={getattr(strategy, 'assets')}"
        lines.append(f"  Status: {'Active' if is_listening else 'Paused'}")
        if extra_info:
            lines.append(f"  {extra_info}")

    return "\n".join(lines)


# =============================================================================
# Command Handlers
# =============================================================================


async def handle_ping(client: Client, message: Message) -> None:
    """Handle ping command to check bot responsiveness."""
    await message.reply_text("Pong")


async def handle_open(client: Client, message: Message) -> None:
    """Open a position for a given symbol via manual trade signal.

    Usage: /open BTCUSDT [LONG|SHORT]
    Defaults to LONG if direction is not specified.
    """
    if len(message.command) < 2:
        await message.reply_text(
            "Usage: /open <symbol> [LONG|SHORT]\n"
            "Examples:\n"
            "  /open BTCUSDT (defaults to LONG)\n"
            "  /open BTCUSDT LONG\n"
            "  /open BTCUSDT SHORT"
        )
        return

    symbol = message.command[1].upper()
    direction = message.command[2].upper() if len(message.command) > 2 else "LONG"

    # Validate direction
    if direction not in ("LONG", "SHORT"):
        await message.reply_text(
            f"⚠️ Invalid direction: {direction}\nValid options: LONG, SHORT"
        )
        return

    try:
        trade_manager = get_trade_manager()
        signal = await trade_manager.open_position(symbol, direction)

        await message.reply_text(
            f"✅ {direction} position opening signal sent for {symbol}.\n"
            f"Signal ID: {signal.id}"
        )
    except Exception as e:
        logger.error(f"Failed to open position for {symbol}: {e}")
        await message.reply_text(f"⚠️ Failed to open position: {e}")


async def get_chat_id(client: Client, message: Message) -> None:
    """Reply with the current chat ID."""
    await message.reply_text(f"Chat ID: {message.chat.id}")


async def handle_close_all(client: Client, message: Message) -> None:
    """Close all active trading positions."""
    active_positions = await get_position_manager().get_all_active_positions()

    if not active_positions:
        await message.reply_text("No active positions to close.")
        return

    await message.reply_text("Closing all positions...")
    await get_trade_manager().close_all_positions()
    await message.reply_text("All positions have been closed.")


async def handle_pause_all(client: Client, message: Message) -> None:
    """Pause all trading strategies."""
    await message.reply_text("Pausing trading...")
    runner = get_runner()
    if runner is not None:
        await runner.pause_all_strategies()
    await message.reply_text("Trading paused.")


async def handle_start_strategy(client: Client, message: Message) -> None:
    """Start a specific trading strategy."""
    if len(message.command) < 2:
        await message.reply_text("Usage: /start_strategy <strategy_name>")
        return

    strategy_name = message.command[1]
    await message.reply_text(f"Starting strategy '{strategy_name}'...")
    runner = get_runner()
    if runner is not None:
        await runner.start_strategy(strategy_name)
    await message.reply_text(f"Strategy '{strategy_name}' started.")


async def handle_pause_strategy(client: Client, message: Message) -> None:
    """Pause a specific trading strategy."""
    if len(message.command) < 2:
        await message.reply_text("Usage: /pause_strategy <strategy_name>")
        return

    strategy_name = message.command[1]
    await message.reply_text(f"Pausing strategy '{strategy_name}'...")
    runner = get_runner()
    if runner is not None:
        await runner.pause_strategy(strategy_name)
    await message.reply_text(f"Strategy '{strategy_name}' paused.")


async def handle_pause_level(client: Client, message: Message) -> None:
    """Set the pause level on a strategy (T-038 / ADR-014 D4).

    Usage: ``/pause_level <strategy_name> <level>`` where
    ``<level>`` is one of:

    - ``entries`` — block new positions; exits + accumulation
    - ``all`` (alias for ``entries_and_exits``) — block both;
      accumulation only
    - ``shut`` — fully stop the strategy (same as
      ``/pause_strategy <name>``)
    - ``none`` — back to full operation (alias for ``/start_strategy <name>``)

    The consumer keeps running in ``entries`` and ``all`` modes, so
    the price trackers keep accumulating. The risk manager stays
    armed in all levels. See ADR-014 for the binding decisions.
    """
    if len(message.command) < 3:
        await message.reply_text(
            "Usage: /pause_level <strategy_name> <level>\n"
            "Levels: entries | all | none | shut"
        )
        return

    strategy_name = message.command[1]
    raw_level = message.command[2].lower()

    runner = get_runner()
    if runner is None:
        await message.reply_text("⚠️ Runner is not initialized.")
        return

    if raw_level == "shut":
        # The "⏹ Shut" path goes through the existing
        # pause_strategy dispatcher (full stop + pair-discovery
        # job pause). The new set_pause_level dispatcher is for
        # the partial-pause levels only.
        await message.reply_text(f"Shutting '{strategy_name}'...")
        await runner.pause_strategy(strategy_name)
        await message.reply_text(f"⏹ '{strategy_name}' is now fully shut.")
        return

    if raw_level == "none":
        from src.strategies.base_strategy import PauseLevel

        await message.reply_text(f"Resuming '{strategy_name}' to full operation...")
        await runner.set_pause_level(strategy_name, PauseLevel.NONE)
        await message.reply_text(f"▶️ '{strategy_name}' resumed to full operation.")
        return

    if raw_level == "entries":
        from src.strategies.base_strategy import PauseLevel

        await message.reply_text(f"Pausing new entries on '{strategy_name}'...")
        await runner.set_pause_level(strategy_name, PauseLevel.ENTRIES)
        await message.reply_text(
            f"⏸ '{strategy_name}': new entries blocked; exits + "
            f"accumulation still running."
        )
        return

    if raw_level in ("all", "entries_and_exits", "entries-and-exits"):
        from src.strategies.base_strategy import PauseLevel

        await message.reply_text(f"Pausing entries+exits on '{strategy_name}'...")
        await runner.set_pause_level(strategy_name, PauseLevel.ENTRIES_AND_EXITS)
        await message.reply_text(
            f"⏸ '{strategy_name}': entries + exits blocked; "
            f"accumulation still running."
        )
        return

    await message.reply_text(
        f"⚠️ Unknown pause level: {raw_level}\n"
        f"Valid levels: entries | all | none | shut"
    )


async def handle_start_all(client: Client, message: Message) -> None:
    """Start all trading strategies."""
    await message.reply_text("Starting trading...")
    runner = get_runner()
    if runner is not None:
        await runner.start_all_strategies()
    await message.reply_text("Trading started.")


async def handle_stop(client: Client, message: Message) -> None:
    """Stop the trading bot and all its components."""
    await message.reply_text("Stopping bot...")
    runner = get_runner()
    if runner is not None:
        await runner.stop()
    await message.reply_text("Bot stopped.")


async def handle_help(client: Client, message: Message) -> None:
    """Display help message with available commands."""
    help_text = (
        "Available commands:\n"
        "/ping - Check if the bot is responsive\n"
        "/open <symbol> [LONG|SHORT] - Open a position (defaults to LONG)\n"
        "  Examples: /open BTCUSDT, /open BTCUSDT SHORT\n"
        "/close_all - Close all active positions\n"
        "/pause_all_strategies - Pause all trading strategies\n"
        "/start_strategy <strategy_name> - Start a specific trading strategy\n"
        "/pause_strategy <strategy_name> - Fully shut a specific trading strategy\n"
        "/pause_level <strategy_name> <level> - Set a partial pause level\n"
        "  Levels: entries (no new positions) | all (no decisions) | "
        "none (back to full) | shut (fully stop)\n"
        "/start_all_strategies - Start all trading strategies\n"
        "/start - Start the trading bot\n"
        "/stop - Stop the trading bot\n"
        "/help - Show this help message\n"
        "/menu - Show a keyboard to start/pause strategies\n"
        "/strategies - List available strategies and status\n"
        "/get_positions - Show all active positions"
    )
    await message.reply_text(help_text)


async def handle_menu(client: Client, message: Message) -> None:
    """Show persistent keyboard for main actions."""
    await message.reply_text(
        f"{_dry_run_badge()}Main menu:",
        reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
    )


async def handle_list_strategies(client: Client, message: Message) -> None:
    """List all available strategies with their current status."""
    runner = get_runner()

    if not runner or not getattr(runner, "strategies", None):
        await message.reply_text("No strategies configured or runner not initialized.")
        return

    lines = ["Available strategies:"]
    for name, strat in runner.strategies.items():
        status = "Active" if getattr(strat, "is_listening", False) else "Paused"

        # Add strategy-specific details
        extra_info = None
        if hasattr(strat, "pair"):
            extra_info = f"pair={getattr(strat, 'pair')}"
        elif hasattr(strat, "assets"):
            extra_info = f"assets={getattr(strat, 'assets')}"

        line = f"- {name}: {status}"
        if extra_info:
            line += f" ({extra_info})"
        lines.append(line)

    await message.reply_text("\n".join(lines))


async def handle_get_positions(client: Client, message: Message) -> None:
    """Show positions submenu — select a strategy or view all."""
    positions = await get_position_manager().get_all_active_positions()
    if not positions:
        await message.reply_text("No active positions.")
        return

    strategies = sorted(set(p.strategy_type for p in positions))
    lines = ["📊 Positions — select a strategy:", ""]
    for name in strategies:
        count = sum(1 for p in positions if p.strategy_type == name)
        lines.append(f"• {name} ({count})")
    lines.append("")
    lines.append(
        f"Total: {len(positions)} positions across {len(strategies)} strategies"
    )

    await _safe_reply(
        message,
        "\n".join(lines),
        reply_markup=get_positions_strategy_keyboard(strategies),
    )


# =============================================================================
# Persistent Keyboard Button Handlers
# =============================================================================


async def handle_positions_button(client: Client, message: Message) -> None:
    """Handle Positions button — show the per-strategy submenu.

    Renders an inline keyboard with one button per strategy that has
    active positions, plus an ``All Positions`` shortcut. The drill-down
    (per-strategy positions with close buttons, or all positions in
    concise form) is handled by the inline ``pos_strategy:`` callbacks
    in :func:`_handle_positions_strategy_callback`.
    """
    await handle_get_positions(client, message)


async def handle_strategies_button(client: Client, message: Message) -> None:
    """Handle Strategies button - show strategies with inline control buttons."""
    runner = get_runner()
    if not runner or not getattr(runner, "strategies", None):
        await message.reply_text("No strategies configured or runner not initialized.")
        return

    lines = ["📋 Available strategies:"]
    for name, strat in runner.strategies.items():
        status = "🟢 Active" if getattr(strat, "is_listening", False) else "🔴 Paused"
        extra_info = None
        if hasattr(strat, "pair"):
            extra_info = f"pair={getattr(strat, 'pair')}"
        elif hasattr(strat, "assets"):
            extra_info = f"assets={getattr(strat, 'assets')}"

        line = f"• {name}: {status}"
        if extra_info:
            line += f" ({extra_info})"
        lines.append(line)

    await _safe_reply(
        message,
        "\n".join(lines),
        reply_markup=get_strategies_keyboard(_strategy_states(runner)),
    )


async def handle_start_all_button(client: Client, message: Message) -> None:
    """Handle Start All button from persistent keyboard."""
    await message.reply_text("Starting all strategies...")
    try:
        runner = get_runner()
        if runner is not None:
            await runner.start_all_strategies()
        await message.reply_text("✅ All strategies started.")
    except Exception as e:
        logger.error(f"Failed to start all strategies: {e}")
        await message.reply_text(f"⚠️ Failed to start all strategies: {e}")


async def handle_pause_all_button(client: Client, message: Message) -> None:
    """Handle Pause All button from persistent keyboard."""
    await message.reply_text("Pausing all strategies...")
    try:
        runner = get_runner()
        if runner is not None:
            await runner.pause_all_strategies()
        await message.reply_text("🛑 All strategies paused.")
    except Exception as e:
        logger.error(f"Failed to pause all strategies: {e}")
        await message.reply_text(f"⚠️ Failed to pause all strategies: {e}")


async def handle_close_all_button(client: Client, message: Message) -> None:
    """Handle Close All button from persistent keyboard."""
    active_positions = await get_position_manager().get_all_active_positions()
    if not active_positions:
        await message.reply_text("No active positions to close.")
        return

    await message.reply_text(f"Closing {len(active_positions)} position(s)...")
    try:
        await get_trade_manager().close_all_positions()
        await message.reply_text("✅ All positions have been closed.")
    except Exception as e:
        logger.error(f"Failed to close all positions: {e}")
        await message.reply_text(f"⚠️ Failed to close positions: {e}")


async def handle_help_button(client: Client, message: Message) -> None:
    """Handle Help button from persistent keyboard."""
    await handle_help(client, message)


async def handle_statistics_button(client: Client, message: Message) -> None:
    """Handle Statistics button from persistent keyboard."""
    from .keyboards import get_statistics_keyboard

    await message.reply_text(
        "📈 Statistics Menu\n\nSelect an option:",
        reply_markup=get_statistics_keyboard(dry_run=_is_dry_run_active()),
    )


async def handle_status_button(client: Client, message: Message) -> None:
    """Handle Status button — show status submenu."""
    await message.reply_text(
        "📡 Status Menu\n\nSelect a component:",
        reply_markup=get_status_keyboard(dry_run=_is_dry_run_active()),
    )


async def handle_status_collector_button(client: Client, message: Message) -> None:
    """Handle Collector status button — show market collector metrics."""
    runner = get_runner()
    if runner is None or runner.market_collector is None:
        await message.reply_text(
            "⚠️ Market collector not available.",
            reply_markup=get_status_keyboard(dry_run=_is_dry_run_active()),
        )
        return

    metrics = runner.market_collector.get_metrics()

    running = metrics.get("running", False)
    connection = metrics.get("connection_state", "unknown")
    status_emoji = "🟢" if running else "🔴"
    conn_emoji = (
        "🟢"
        if connection == "connected"
        else "🟡" if connection == "connecting" else "🔴"
    )

    lines = [
        "📡 Market Collector Status",
        f"{status_emoji} {'Running' if running else 'Stopped'} | "
        f"{conn_emoji} {connection.title()}",
        f"Symbols: {len(metrics.get('symbols', []))}",
    ]

    last_update_ms = metrics.get("last_update_ms")
    if last_update_ms is not None:
        lines.append(f"Last update: {last_update_ms}ms ago")

    # Per-symbol last tick times
    last_ticks = metrics.get("last_tick_per_symbol", {})
    if last_ticks:
        lines.append("")
        lines.append("Per-symbol last tick:")
        for sym, ts in sorted(last_ticks.items()):
            lines.append(f"  • {sym} — {_time_ago(ts)}")

    await _safe_reply(
        message,
        "\n".join(lines),
        reply_markup=get_status_keyboard(dry_run=_is_dry_run_active()),
    )


async def handle_status_strategy_button(client: Client, message: Message) -> None:
    """Handle Strategy status button — show strategy list with inline drill-down."""
    runner = get_runner()
    if not runner or not getattr(runner, "strategies", None):
        await message.reply_text(
            "⚠️ No strategies available.",
            reply_markup=get_status_keyboard(dry_run=_is_dry_run_active()),
        )
        return

    lines = ["📊 Strategy Status — select a strategy:"]
    for name, strategy in runner.strategies.items():
        is_listening = getattr(strategy, "is_listening", False)
        status_emoji = "🟢" if is_listening else "🔴"
        lines.append(f"{status_emoji} {name}")

    await _safe_reply(
        message,
        "\n".join(lines),
        reply_markup=get_strategy_status_keyboard(runner.strategies),
    )


async def handle_status_risk_button(client: Client, message: Message) -> None:
    """Handle Risk Manager status button — show risk manager metrics."""
    runner = get_runner()
    if runner is None or runner.risk_manager is None:
        await message.reply_text(
            "⚠️ Risk manager not available.",
            reply_markup=get_status_keyboard(dry_run=_is_dry_run_active()),
        )
        return

    metrics = runner.risk_manager.get_metrics()

    is_listening = metrics.get("is_listening", False)
    enabled = metrics.get("enabled", False)
    status_emoji = "🟢" if is_listening else "🔴"

    lines = [
        "🛡 Risk Manager Status",
        f"{status_emoji} {'Listening' if is_listening else 'Stopped'}",
        f"Enabled: {'yes' if enabled else 'no'}",
        f"Stop-loss mode: {metrics.get('stop_loss_mode', 'unknown')}",
        f"Symbols: {metrics.get('total_symbols', 0)}",
    ]

    # Per-symbol last tick times
    last_ticks = metrics.get("last_tick_per_symbol", {})
    if last_ticks:
        lines.append("")
        lines.append("Per-symbol last tick:")
        for sym, ts in sorted(last_ticks.items()):
            lines.append(f"  • {sym} — {_time_ago(ts)}")

    await _safe_reply(
        message,
        "\n".join(lines),
        reply_markup=get_status_keyboard(dry_run=_is_dry_run_active()),
    )


async def handle_status_scheduler_button(client: Client, message: Message) -> None:
    """Handle Scheduler status button — show scheduled jobs and run times."""
    runner = get_runner()
    if not runner or not getattr(runner, "scheduler", None):
        await message.reply_text(
            "⚠️ Scheduler not available.",
            reply_markup=get_status_keyboard(dry_run=_is_dry_run_active()),
        )
        return

    scheduler = runner.scheduler
    status_emoji = "🟢" if scheduler.started else "🔴"
    status_label = "Started" if scheduler.started else "Stopped"
    lines = [
        "⏱ Scheduler Status",
        f"{status_emoji} {status_label}",
        "",
        "Jobs:",
    ]

    statuses = scheduler.get_job_status()
    if not statuses:
        lines.append("  No jobs configured.")

    now = datetime.now(timezone.utc)
    for status in statuses:
        lines.append(f"• {status.job_id}")
        lines.append(
            f"  interval: {status.interval_sec:.0f}s | "
            f"enabled: {'yes' if status.enabled else 'no'} | "
            f"registered: {'yes' if status.registered else 'no'}"
        )

        if status.registered and status.next_run_time is not None:
            try:
                next_run = status.next_run_time
                if next_run.tzinfo is None:
                    next_run = next_run.replace(tzinfo=timezone.utc)
                delta = (next_run - now).total_seconds()
                if delta < 0:
                    next_text = "overdue"
                else:
                    next_text = f"in {_humanize_seconds(delta)}"
            except Exception:
                next_text = "unknown"
        else:
            next_text = "n/a"
        lines.append(f"  next run: {next_text}")

        lines.append(f"  last run: {_time_ago_dt(status.last_run_at)}")

    await _safe_reply(
        message,
        "\n".join(lines),
        reply_markup=get_status_keyboard(dry_run=_is_dry_run_active()),
    )


async def handle_status_pairs_button(client: Client, message: Message) -> None:
    """Handle Status → Pairs button (T-037; ADR-013 D1).

    Lists the ``pairs_strategy`` strategy's currently-active pairs
    each with a `🚫 Invalidate` inline button (two-tap confirm
    flow per ADR-013 D4). The list is read from the strategy's
    in-memory ``_pairs`` via ``get_metrics()`` so the operator
    sees exactly what the strategy is tracking right now.
    """
    runner = get_runner()
    if not runner or not getattr(runner, "strategies", None):
        await message.reply_text(
            "⚠️ No strategies available.",
            reply_markup=get_status_keyboard(dry_run=_is_dry_run_active()),
        )
        return

    strategy = runner.strategies.get("pairs_strategy")
    if strategy is None:
        await message.reply_text(
            "⚠️ pairs_strategy is not configured.",
            reply_markup=get_status_keyboard(dry_run=_is_dry_run_active()),
        )
        return

    metrics = strategy.get_metrics() if hasattr(strategy, "get_metrics") else {}
    active_pairs = metrics.get("active_pairs", []) or []
    expired_pairs = metrics.get("expired_pairs", []) or []

    lines = [
        "📋 Active Pairs",
        "",
        f"Active: {len(active_pairs)}",
        f"Expired (exit-only): {len(expired_pairs)}",
        "",
    ]
    if active_pairs:
        lines.append(
            "Tap 🚫 Invalidate to mark a pair as exit-only " "(two-tap confirm)."
        )
    else:
        lines.append("No active pairs to invalidate.")

    text = "\n".join(lines)
    await message.reply_text(
        text,
        reply_markup=get_pairs_keyboard(active_pairs),
    )


async def handle_back_button(client: Client, message: Message) -> None:
    """Handle Back button to return to main keyboard."""
    await message.reply_text(
        f"{_dry_run_badge()}Main Menu",
        reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
    )


async def handle_main_stats_button(client: Client, message: Message) -> None:
    """Handle Main Statistics button."""
    from .keyboards import get_statistics_keyboard

    runner = get_runner()
    if runner is None or runner.portfolio_manager is None:
        await message.reply_text("⚠️ Portfolio manager not available.")
        return

    portfolio_manager = runner.portfolio_manager
    stats = await portfolio_manager.get_statistics()

    # Format and display main statistics
    stats_text = (
        "🏠 Main Statistics\n\n"
        f"• Exchange Unrealized PnL: {stats['exchange_unrealized_profit']:.2f}\n"
        f"• Computed Unrealized PnL: {stats['total_unrealized_pnl']:.2f}\n"
        f"• Total Realized PnL: {stats['total_realized_pnl']:.2f}\n"
        f"• Total Realized Profit: {stats['total_realized_profit']:.2f}\n"
        f"• Total Realized Loss: {stats['total_realized_loss']:.2f}"
    )

    chart_image = draw_pie_chart(
        {
            "Profit": stats["total_realized_profit"],
            "Loss": abs(stats["total_realized_loss"]),
        },
        title="Realized Profit/Loss Distribution",
    )

    if chart_image is not None:
        await message.reply_photo(photo=chart_image, caption="📉 Realized Profit/Loss")
    else:
        await message.reply_text("📉 No realized PnL data yet — chart unavailable.")

    await message.reply_text(
        stats_text,
        reply_markup=get_statistics_keyboard(dry_run=_is_dry_run_active()),
    )


async def handler_per_strategy_stats_button(client: Client, message: Message) -> None:
    """Handle Per Strategy Statistics button."""
    from .keyboards import get_statistics_keyboard

    runner = get_runner()
    if runner is None or runner.portfolio_manager is None:
        await message.reply_text("⚠️ Portfolio manager not available.")
        return

    portfolio_manager = runner.portfolio_manager
    stats = await portfolio_manager.get_statistics()

    # Format and display per-strategy statistics
    lines = ["📊 Per Strategy Statistics\n"]
    for strategy, strat_stats in stats["per_strategy"].items():
        lines.append(
            f"• {strategy}:\n"
            f"    - Unrealized PnL: {strat_stats['unrealized_pnl']:.2f}\n"
            f"    - Realized PnL: {strat_stats['realized_pnl']:.2f}\n"
            f"    - Realized Profit: {strat_stats['realized_profit']:.2f}\n"
            f"    - Realized Loss: {strat_stats['realized_loss']:.2f}"
        )

    # Prepare data for per-strategy PnL bar chart
    strategy_names = []
    total_pnls = []
    for strategy, strat_stats in stats["per_strategy"].items():
        strategy_names.append(strategy)
        # Total PnL = Realized + Unrealized
        total_pnl = strat_stats["realized_pnl"] + strat_stats["unrealized_pnl"]
        total_pnls.append(total_pnl)

    # Draw horizontal bar chart for total PnL per strategy
    chart_image = draw_bar_chart(
        {strategy: pnl for strategy, pnl in zip(strategy_names, total_pnls)},
        title="Total PnL per Strategy",
        xlabel="PnL",
        ylabel="Strategy",
    )

    if chart_image is not None:
        await message.reply_photo(photo=chart_image, caption="📊 Per Strategy PnL")
    else:
        await message.reply_text("📊 No strategy PnL data yet — chart unavailable.")

    await _safe_reply(
        message,
        "\n".join(lines),
        reply_markup=get_statistics_keyboard(dry_run=_is_dry_run_active()),
    )


async def handler_per_symbol_stats_button(client: Client, message: Message) -> None:
    """Handle Per Symbol Statistics button."""
    from .keyboards import get_statistics_keyboard

    runner = get_runner()
    if runner is None or runner.portfolio_manager is None:
        await message.reply_text("⚠️ Portfolio manager not available.")
        return

    portfolio_manager = runner.portfolio_manager
    stats = await portfolio_manager.get_statistics()

    # Format and display per-symbol statistics
    lines = ["📈 Per Symbol Statistics\n"]
    for symbol, sym_stats in stats["per_symbol"].items():
        lines.append(
            f"• {symbol}:\n"
            f"    - Unrealized PnL: {sym_stats['unrealized_pnl']:.2f}\n"
            f"    - Realized PnL: {sym_stats['realized_pnl']:.2f}\n"
            f"    - Realized Profit: {sym_stats['realized_profit']:.2f}\n"
            f"    - Realized Loss: {sym_stats['realized_loss']:.2f}"
        )

    # Prepare data for per-symbol PnL bar chart
    symbol_names = []
    total_pnls = []
    for symbol, sym_stats in stats["per_symbol"].items():
        symbol_names.append(symbol)
        # Total PnL = Realized + Unrealized
        total_pnl = sym_stats["realized_pnl"] + sym_stats["unrealized_pnl"]
        total_pnls.append(total_pnl)

    # Draw horizontal bar chart for total PnL per symbol
    chart_image = draw_bar_chart(
        {symbol: pnl for symbol, pnl in zip(symbol_names, total_pnls)},
        title="Total PnL per Symbol",
        xlabel="PnL",
        ylabel="Symbol",
    )

    if chart_image is not None:
        await message.reply_photo(photo=chart_image, caption="📈 Per Symbol PnL")
    else:
        await message.reply_text("📈 No symbol PnL data yet — chart unavailable.")

    await _safe_reply(
        message,
        "\n".join(lines),
        reply_markup=get_statistics_keyboard(dry_run=_is_dry_run_active()),
    )


# =============================================================================
# Callback Query Handlers
# =============================================================================


async def handle_callback(client: Client, callback_query: CallbackQuery) -> None:
    """Handle inline keyboard callback queries for strategy controls."""
    raw_data = callback_query.data or b""
    data = (
        raw_data.decode("utf-8", errors="ignore").strip()
        if isinstance(raw_data, bytes)
        else str(raw_data).strip()
    )

    if not data:
        await callback_query.answer("No action specified.")
        return

    runner = get_runner()
    if not runner:
        await callback_query.answer("Runner is not initialized.")
        return

    # Route to appropriate handler
    if data.startswith("start:"):
        await _handle_start_strategy_callback(callback_query, data, runner)
    elif data.startswith("pause_menu:"):
        # T-038 / ADR-014 D4: open the per-strategy pause submenu.
        await _handle_pause_menu_callback(callback_query, data, runner)
    elif data.startswith("pause_level:"):
        # T-038 / ADR-014 D4: apply a partial-pause level
        # (entries / entries+exits).
        await _handle_pause_level_callback(callback_query, data, runner)
    elif data.startswith("resume:"):
        # T-038 / ADR-014 D4: back to PauseLevel.NONE (full operation).
        await _handle_resume_callback(callback_query, data, runner)
    elif data.startswith("pause_shutdown_confirm:"):
        # T-038 / ADR-014 D4: second tap on the "⏹ Shut" action.
        await _handle_pause_shutdown_confirm_callback(callback_query, data, runner)
    elif data.startswith("pause_shutdown_cancel:"):
        # T-038 / ADR-014 D4: cancel the "⏹ Shut" confirm; restore
        # the submenu.
        await _handle_pause_shutdown_cancel_callback(callback_query, data, runner)
    elif data.startswith("pause_shutdown:"):
        # T-038 / ADR-014 D4: first tap on "⏹ Shut"; swap in the
        # confirm/cancel keyboard.
        await _handle_pause_shutdown_callback(callback_query, data, runner)
    elif data == "strategies_back":
        # T-038 / ADR-014 D4: submenu back button; re-render the
        # strategies keyboard from the live state.
        await _handle_strategies_back_callback(callback_query, runner)
    elif data.startswith("pause:"):
        # Pre-T-038 path: the bulk "Pause all" callback or any
        # legacy ``pause:<name>`` caller (preserves muscle-memory
        # for the "/pause_strategy" slash command and any external
        # script that still issues the old callback).
        await _handle_pause_strategy_callback(callback_query, data, runner)
    elif data == "start_all":
        await _handle_start_all_callback(callback_query, runner)
    elif data == "pause_all":
        await _handle_pause_all_callback(callback_query, runner)
    elif data == "noop":
        await callback_query.answer("No strategies available.")
    elif data == "get_positions_menu":
        await _handle_get_positions_callback(callback_query)
    elif data.startswith("pos_strategy:"):
        await _handle_positions_strategy_callback(client, callback_query, data)
    elif data == "pos_strategy_back":
        await _handle_positions_back_callback(callback_query)
    elif data.startswith("close_pos:"):
        await _handle_close_position_callback(callback_query, data)
    elif data == "close_all_positions":
        await _handle_close_all_positions_callback(callback_query)
    elif data == "close_profitable_positions":
        await _handle_close_profitable_positions_callback(callback_query)
    elif (
        data.startswith("invalidate:")
        and not data.startswith("invalidate_confirm:")
        and not data.startswith("invalidate_cancel:")
    ):
        # `invalidate:X:Y` (first tap): show the two-tap confirm
        # keyboard. Distinguished from confirm/cancel by the prefix
        # not being `invalidate_confirm:` or `invalidate_cancel:`.
        await _handle_invalidate_callback(callback_query, data)
    elif data.startswith("invalidate_confirm:"):
        await _handle_invalidate_confirm_callback(callback_query, data)
    elif data.startswith("invalidate_cancel:"):
        await _handle_invalidate_cancel_callback(callback_query, data)
    elif data == "pairs_refresh":
        # Re-render the Pairs submenu from the live strategy state.
        await _handle_pairs_refresh_callback(callback_query, runner)
    elif data.startswith("stat_status:"):
        # Status → Strategy drill-down — show per-strategy detail.
        await _handle_stat_status_detail_callback(client, callback_query, data, runner)
    elif data == "stat_status_back":
        # Status → Strategy back — re-render the strategy list.
        await _handle_stat_status_back_callback(callback_query, runner)
    else:
        await callback_query.answer("Unknown action")


async def _handle_close_position_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Handle callback to close a single position."""
    position_id = data.split(":", 1)[1]
    await callback_query.answer(f"Closing position {position_id[:8]}...")

    try:
        # Close the specific position
        await get_trade_manager().close_position(position_id)

        # Refresh — go back to strategy selection
        positions = await get_position_manager().get_all_active_positions()
        await _render_positions_strategy_list(callback_query, positions)
    except Exception as e:
        logger.error(f"Failed to close position '{position_id}': {e}")
        await callback_query.answer(
            f"⚠️ Failed to close position: {e}", show_alert=True
        )


async def _handle_close_all_positions_callback(
    callback_query: CallbackQuery,
) -> None:
    """Handle callback to close all positions."""
    await callback_query.answer("Closing all positions...")

    try:
        await get_trade_manager().close_all_positions()

        await callback_query.edit_message_text(
            "✅ All positions have been closed.",
            reply_markup=get_strategies_keyboard(_strategy_states(get_runner())),
        )
    except Exception as e:
        logger.error(f"Failed to close all positions: {e}")
        await callback_query.answer(
            f"⚠️ Failed to close all positions: {e}", show_alert=True
        )


async def _handle_close_profitable_positions_callback(
    callback_query: CallbackQuery,
) -> None:
    """Handle callback to close all profitable positions."""
    await callback_query.answer("Closing profitable positions...")

    try:
        count = await get_trade_manager().close_profitable_positions()

        if count == 0:
            await callback_query.answer("No profitable positions to close.")
            return

        # Refresh — go back to strategy selection
        positions = await get_position_manager().get_all_active_positions()
        await _render_positions_strategy_list(callback_query, positions)
    except Exception as e:
        logger.error(f"Failed to close profitable positions: {e}")
        await callback_query.answer(
            f"⚠️ Failed to close profitable positions: {e}", show_alert=True
        )


async def _handle_get_positions_callback(callback_query: CallbackQuery) -> None:
    """Refresh — re-render the strategy-selection submenu."""
    positions = await get_position_manager().get_all_active_positions()

    await callback_query.answer()

    if not positions:
        try:
            await callback_query.edit_message_text(
                "No active positions.",
                reply_markup=get_strategies_keyboard(_strategy_states(get_runner())),
            )
        except Exception as e:
            logger.error(f"[PositionsCallback] edit_message_text failed: {e}")
        return

    strategies = sorted(set(p.strategy_type for p in positions))
    lines = ["📊 Positions — select a strategy:", ""]
    for name in strategies:
        count = sum(1 for p in positions if p.strategy_type == name)
        lines.append(f"• {name} ({count})")
    lines.append("")
    lines.append(
        f"Total: {len(positions)} positions across {len(strategies)} strategies"
    )

    try:
        await callback_query.edit_message_text(
            "\n".join(lines),
            reply_markup=get_positions_strategy_keyboard(strategies),
        )
    except Exception as e:
        logger.error(f"[PositionsCallback] edit_message_text failed: {e}")


async def _render_positions_strategy_list(
    callback_query: CallbackQuery, positions: list[Position]
) -> None:
    """Render the strategy-selection view for the Positions submenu."""
    if not positions:
        try:
            await callback_query.edit_message_text(
                "No active positions.",
                reply_markup=get_strategies_keyboard(_strategy_states(get_runner())),
            )
        except Exception as e:
            logger.error(f"[Positions] edit_message_text failed: {e}")
        return

    strategies = sorted(set(p.strategy_type for p in positions))
    lines = ["📊 Positions — select a strategy:", ""]
    for name in strategies:
        count = sum(1 for p in positions if p.strategy_type == name)
        lines.append(f"• {name} ({count})")
    lines.append("")
    lines.append(
        f"Total: {len(positions)} positions across {len(strategies)} strategies"
    )

    try:
        await callback_query.edit_message_text(
            "\n".join(lines),
            reply_markup=get_positions_strategy_keyboard(strategies),
        )
    except Exception as e:
        logger.error(f"[Positions] edit_message_text failed: {e}")


async def _handle_positions_strategy_callback(
    client: Client, callback_query: CallbackQuery, data: str
) -> None:
    """Show positions for a single strategy (verbose) or all (concise)."""
    positions = await get_position_manager().get_all_active_positions()
    if not positions:
        await callback_query.answer("No active positions.")
        return

    strategy = data.split(":", 1)[1]

    await callback_query.answer()

    if strategy == "all":
        lines = ["📋 All Positions:", ""]
        lines.extend(format_position_concise(p) for p in positions)
        await _safe_edit_or_send(
            client,
            callback_query,
            "\n".join(lines),
            reply_markup=get_positions_keyboard(positions, show_back=True),
        )
    else:
        filtered = [p for p in positions if p.strategy_type == strategy]
        if not filtered:
            await callback_query.answer(f"No active positions for '{strategy}'.")
            return
        lines = [f"📊 {strategy} — {len(filtered)} position(s):", ""]
        lines.extend(format_position_message(p) for p in filtered)
        await _safe_edit_or_send(
            client,
            callback_query,
            "\n".join(lines),
            reply_markup=get_positions_keyboard(filtered, show_back=True),
        )


async def _handle_positions_back_callback(callback_query: CallbackQuery) -> None:
    """Go back to the strategy-selection view."""
    positions = await get_position_manager().get_all_active_positions()
    await callback_query.answer()
    await _render_positions_strategy_list(callback_query, positions)


async def _handle_start_strategy_callback(
    callback_query: CallbackQuery, data: str, runner: Any
) -> None:
    """Handle callback to start a single strategy."""
    name = data.split(":", 1)[1]
    await callback_query.answer(f"Starting {name}...")

    try:
        await runner.start_strategy(name)
        await callback_query.edit_message_text(
            f"✅ Strategy '{name}' started.",
            reply_markup=get_strategies_keyboard(_strategy_states(runner)),
        )
    except Exception as e:
        logger.error(f"Failed to start strategy '{name}': {e}")
        await callback_query.edit_message_text(
            f"⚠️ Failed to start '{name}': {e}",
            reply_markup=get_strategies_keyboard(_strategy_states(runner)),
        )


async def _handle_pause_strategy_callback(
    callback_query: CallbackQuery, data: str, runner: Any
) -> None:
    """Handle callback to pause a single strategy."""
    name = data.split(":", 1)[1]
    await callback_query.answer(f"Pausing {name}...")

    try:
        await runner.pause_strategy(name)
        await callback_query.edit_message_text(
            f"🛑 Strategy '{name}' paused.",
            reply_markup=get_strategies_keyboard(_strategy_states(runner)),
        )
    except Exception as e:
        logger.error(f"Failed to pause strategy '{name}': {e}")
        await callback_query.edit_message_text(
            f"⚠️ Failed to pause '{name}': {e}",
            reply_markup=get_strategies_keyboard(_strategy_states(runner)),
        )


async def _handle_start_all_callback(
    callback_query: CallbackQuery, runner: Any
) -> None:
    """Handle callback to start all strategies."""
    await callback_query.answer("Starting all strategies...")

    try:
        await runner.start_all_strategies()
        await callback_query.edit_message_text(
            "✅ All strategies started.",
            reply_markup=get_strategies_keyboard(_strategy_states(runner)),
        )
    except Exception as e:
        logger.error(f"Failed to start all strategies: {e}")
        await callback_query.edit_message_text(
            f"⚠️ Failed to start all strategies: {e}",
            reply_markup=get_strategies_keyboard(_strategy_states(runner)),
        )


async def _handle_pause_all_callback(
    callback_query: CallbackQuery, runner: Any
) -> None:
    """Handle callback to pause all strategies."""
    await callback_query.answer("Pausing all strategies...")

    try:
        await runner.pause_all_strategies()
        await callback_query.edit_message_text(
            "🛑 All strategies paused.",
            reply_markup=get_strategies_keyboard(_strategy_states(runner)),
        )
    except Exception as e:
        logger.error(f"Failed to pause all strategies: {e}")
        await callback_query.edit_message_text(
            f"⚠️ Failed to pause all strategies: {e}",
            reply_markup=get_strategies_keyboard(_strategy_states(runner)),
        )


# ============================================================================
# T-038 / ADR-014 D4: pause submenu + level + resume + shut callbacks
# ============================================================================


def _parse_strategy_from_callback(data: str, prefix: str) -> Optional[str]:
    """Parse the strategy name out of a ``<prefix>:<strategy>``
    callback string. Returns ``None`` on format mismatch.

    The strategy name may contain alphanumerics + ``_`` (matches
    ``PairsStrategy`` / ``BasketStrategy`` naming).
    """
    if not data.startswith(prefix + ":"):
        return None
    rest = data[len(prefix) + 1 :]
    if not rest:
        return None
    return rest


def _parse_pause_level_callback(
    data: str,
) -> Optional[tuple[str, str]]:
    """Parse ``pause_level:<strategy>:<level>`` callback data into a
    ``(strategy_name, level)`` tuple. Returns ``None`` on format
    mismatch.
    """
    parts = data.split(":")
    if len(parts) != 3:
        return None
    prefix, name, level = parts
    if prefix != "pause_level" or not name or not level:
        return None
    return (name, level)


async def _edit_message_with_strategies_keyboard(
    callback_query: CallbackQuery, runner: Any, text: str
) -> None:
    """Edit the callback message to ``text`` + the live strategies
    keyboard. Centralizes the "edit + show strategies" pattern for
    the T-038 callbacks.
    """
    try:
        await callback_query.edit_message_text(
            text,
            reply_markup=get_strategies_keyboard(_strategy_states(runner)),
        )
    except Exception as e:
        # Telegram rejects repeated edits with the same markup. This
        # is benign (the operator just retapped).
        logger.debug(f"edit_message_text noop: {e}")


async def _handle_pause_menu_callback(
    callback_query: CallbackQuery, data: str, runner: Any
) -> None:
    """Open the per-strategy pause submenu (ADR-014 D4).

    Callback format: ``pause_menu:<strategy>``. Replaces the
    message text with a short instruction and the submenu keyboard
    built from the live ``pause_level`` snapshot.
    """
    strategy_name = _parse_strategy_from_callback(data, "pause_menu")
    if strategy_name is None:
        await callback_query.answer("Invalid strategy.")
        return

    await callback_query.answer()
    current_level = _read_pause_level(runner, strategy_name)
    text = (
        f"⏸ Pause options for `{strategy_name}`\n\n"
        f"The consumer keeps running in all options below — your "
        f"accumulated prices are preserved. The risk manager still "
        f"force-closes on SL / TP / timeout in every option."
    )
    try:
        await callback_query.edit_message_text(
            text,
            reply_markup=get_strategy_pause_submenu(strategy_name, current_level),
        )
    except Exception as e:
        logger.debug(f"edit_message_text noop on pause menu: {e}")


async def _handle_pause_level_callback(
    callback_query: CallbackQuery, data: str, runner
) -> None:
    """Apply a partial-pause level (entries / entries+exits).

    Callback format: ``pause_level:<strategy>:<level>``. Goes
    through :meth:`Runner.set_pause_level` (the single dispatcher
    per ADR-014 D3); the handler never reaches into
    ``strategy.pause_level`` directly.
    """
    parsed = _parse_pause_level_callback(data)
    if parsed is None:
        await callback_query.answer("Invalid pause-level data.")
        return
    strategy_name, level = parsed

    # Validate the level (defensive: a stale callback with an
    # unknown level should not crash the bot).
    if level not in (
        PAUSE_LEVEL_ENTRIES,
        PAUSE_LEVEL_ENTRIES_AND_EXITS,
    ):
        await callback_query.answer(f"Unknown pause level: {level}")
        return

    # Lazy import the enum class to avoid a top-level cycle between
    # this module and the strategy module.
    from src.strategies.pair_strategy import PauseLevel

    level_enum = PauseLevel(level)
    await callback_query.answer(f"Pausing {strategy_name} → {pause_level_label(level)}")
    try:
        await runner.set_pause_level(strategy_name, level_enum)
        await _edit_message_with_strategies_keyboard(
            callback_query,
            runner,
            f"⏸ `{strategy_name}` → {pause_level_label(level)}\n"
            f"Consumer keeps running; accumulated prices preserved. "
            f"Risk manager stays armed.",
        )
    except Exception as e:
        logger.error(f"Failed to set pause level on '{strategy_name}': {e}")
        await _edit_message_with_strategies_keyboard(
            callback_query,
            runner,
            f"⚠️ Failed to pause `{strategy_name}`: {e}",
        )


async def _handle_resume_callback(
    callback_query: CallbackQuery, data: str, runner
) -> None:
    """Back to ``PauseLevel.NONE`` (full operation).

    Callback format: ``resume:<strategy>``. Same dispatcher as the
    pause-level callbacks; the level is fixed to ``NONE``.
    """
    strategy_name = _parse_strategy_from_callback(data, "resume")
    if strategy_name is None:
        await callback_query.answer("Invalid strategy.")
        return

    from src.strategies.pair_strategy import PauseLevel

    await callback_query.answer(f"Resuming {strategy_name}...")
    try:
        await runner.set_pause_level(strategy_name, PauseLevel.NONE)
        await _edit_message_with_strategies_keyboard(
            callback_query,
            runner,
            f"▶️ `{strategy_name}` resumed to full operation.",
        )
    except Exception as e:
        logger.error(f"Failed to resume '{strategy_name}': {e}")
        await _edit_message_with_strategies_keyboard(
            callback_query,
            runner,
            f"⚠️ Failed to resume `{strategy_name}`: {e}",
        )


async def _handle_pause_shutdown_callback(
    callback_query: CallbackQuery, data: str, runner
) -> None:
    """First tap on "⏹ Shut"; swap the submenu row in for the
    Confirm/Cancel keyboard (two-tap pattern, ADR-014 D4).

    Callback format: ``pause_shutdown:<strategy>``.
    """
    strategy_name = _parse_strategy_from_callback(data, "pause_shutdown")
    if strategy_name is None:
        await callback_query.answer("Invalid strategy.")
        return

    await callback_query.answer()
    try:
        await callback_query.edit_message_reply_markup(
            get_shutdown_confirm_keyboard(strategy_name)
        )
    except Exception as e:
        logger.debug(f"edit_message_reply_markup noop on shut: {e}")


async def _handle_pause_shutdown_confirm_callback(
    callback_query: CallbackQuery, data: str, runner
) -> None:
    """Second tap on "⏹ Shut" — fully stop the strategy.

    Goes through :meth:`Runner.pause_strategy` (the existing
    full-stop path). Mirrors ``_handle_invalidate_confirm_callback``
    in shape (two-tap, then edit the message with the live
    strategies keyboard).
    """
    strategy_name = _parse_strategy_from_callback(data, "pause_shutdown_confirm")
    if strategy_name is None:
        await callback_query.answer("Invalid strategy.")
        return

    await callback_query.answer(f"Shutting {strategy_name}...")
    try:
        await runner.pause_strategy(strategy_name)
        await _edit_message_with_strategies_keyboard(
            callback_query,
            runner,
            f"⏹ `{strategy_name}` is now fully shut. "
            f"Use Start to bring it back to full operation.",
        )
    except Exception as e:
        logger.error(f"Failed to shut '{strategy_name}': {e}")
        await _edit_message_with_strategies_keyboard(
            callback_query,
            runner,
            f"⚠️ Failed to shut `{strategy_name}`: {e}",
        )


async def _handle_pause_shutdown_cancel_callback(
    callback_query: CallbackQuery, data: str, runner
) -> None:
    """Cancel tap on the "⏹ Shut" confirm; restore the submenu.

    Callback format: ``pause_shutdown_cancel:<strategy>``.
    """
    strategy_name = _parse_strategy_from_callback(data, "pause_shutdown_cancel")
    if strategy_name is None:
        await callback_query.answer("Invalid strategy.")
        return

    await callback_query.answer(f"Cancelled shut of {strategy_name}")
    current_level = _read_pause_level(runner, strategy_name)
    try:
        await callback_query.edit_message_reply_markup(
            get_strategy_pause_submenu(strategy_name, current_level)
        )
    except Exception as e:
        logger.debug(f"edit_message_reply_markup noop on shut cancel: {e}")


async def _handle_strategies_back_callback(
    callback_query: CallbackQuery, runner
) -> None:
    """Submenu back button: re-render the strategies keyboard."""
    await callback_query.answer("Back to strategies")
    await _edit_message_with_strategies_keyboard(
        callback_query,
        runner,
        "📋 Available strategies:",
    )


# ============================================================================
# T-037 / ADR-013 D1+D4: pair invalidation callbacks (two-tap confirm)
# ============================================================================


def _parse_pair_from_callback(data: str) -> Optional[tuple[str, str]]:
    """Parse the (sym1, sym2) tuple out of a callback-data string.

    Expected format: ``<prefix>:sym1:sym2`` (e.g. ``invalidate:BTCUSDT:ETHUSDT``
    or ``invalidate_confirm:BTCUSDT:ETHUSDT``). The symbols may
    contain any non-colon characters (Binance symbols are uppercase
    alphanumeric + ``USDT``/``BUSD`` style quote assets). Returns
    ``None`` if the format is wrong.
    """
    parts = data.split(":")
    if len(parts) != 3:
        return None
    sym1, sym2 = parts[1], parts[2]
    if not sym1 or not sym2:
        return None
    return (sym1, sym2)


async def _handle_invalidate_callback(callback_query: CallbackQuery, data: str) -> None:
    """First tap: replace the Invalidate row with Confirm/Cancel (T-037 D4).

    The callback-data format is ``invalidate:sym1:sym2``. We
    answer the callback to clear the loading state, then edit the
    message to show the two-tap confirm keyboard.
    """
    pair = _parse_pair_from_callback(data)
    if pair is None:
        await callback_query.answer("Invalid pair data.")
        return

    sym_1, sym_2 = pair
    await callback_query.answer()
    try:
        await callback_query.edit_message_reply_markup(
            get_invalidate_confirm_keyboard(sym_1, sym_2)
        )
    except Exception as e:
        # Telegram rejects repeated edits with the same markup.
        # This is benign (the operator just retapped).
        logger.debug(f"edit_message_reply_markup noop: {e}")


async def _handle_invalidate_confirm_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Second tap: publish the pair invalidate event (T-037 D3 propagation).

    The callback-data format is ``invalidate_confirm:sym1:sym2``.
    The Telegram bot is a pure publisher: it publishes
    ``pairs:invalidate`` on the Redis stream and the strategy owns
    the DB write (sets ``expires_at = now()``) and in-memory cleanup
    via :meth:`PairsStrategy.on_pairs_invalidated`.

    The handler never calls ``crud.invalidate_pair`` or
    ``crud.delete_pair`` directly — those are strategy-side paths
    (see AGENTS.md anti-pattern block + ADR-013 D3).
    """
    pair = _parse_pair_from_callback(data)
    if pair is None:
        await callback_query.answer("Invalid pair data.")
        return

    sym_1, sym_2 = pair
    await callback_query.answer(f"Invalidating {sym_1}/{sym_2}...")

    runner = get_runner()
    if not runner:
        await callback_query.edit_message_text(
            f"⚠️ Runner is not initialized; cannot invalidate " f"{sym_1}/{sym_2}.",
            reply_markup=get_strategies_keyboard({}),
        )
        return

    publisher = getattr(runner, "publisher", None)
    if publisher is None:
        await callback_query.edit_message_text(
            f"⚠️ Publisher is not available; cannot invalidate {sym_1}/{sym_2}.",
            reply_markup=get_strategies_keyboard({}),
        )
        return

    try:
        import json

        await publisher.publish(
            "pairs:invalidate",
            {
                "data": json.dumps(
                    {
                        "strategy_name": "pairs_strategy",
                        "invalidated_pairs": [list(pair)],
                        "invalidated_at": (datetime.now(timezone.utc).isoformat()),
                    }
                )
            },
        )

        # Re-render the Pairs submenu with the current active pairs.
        strategy = runner.strategies.get("pairs_strategy")
        active_pairs: list[tuple[str, str]] = []
        if strategy is not None and hasattr(strategy, "get_metrics"):
            active_pairs = strategy.get_metrics().get("active_pairs", []) or []

        await callback_query.edit_message_text(
            f"✅ Invalidated {sym_1}/{sym_2}\n\n"
            f"New entries blocked; open positions will continue to close "
            f"normally. The strategy will expire the pair and clean it up "
            f"once the last position closes.",
            reply_markup=get_pairs_keyboard(active_pairs),
        )
    except Exception as e:
        logger.error(f"Failed to invalidate {sym_1}/{sym_2}: {e}")
        await callback_query.edit_message_text(
            f"⚠️ Failed to invalidate {sym_1}/{sym_2}: {e}",
            reply_markup=get_pairs_keyboard([]),
        )


async def _handle_invalidate_cancel_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Cancel tap: restore the original Pairs submenu (T-037 D4).

    The callback-data format is ``invalidate_cancel:sym1:sym2``.
    We re-render the Pairs submenu with the live active-pair list
    so the operator sees the current state.
    """
    pair = _parse_pair_from_callback(data)
    if pair is None:
        await callback_query.answer("Invalid pair data.")
        return

    sym_1, sym_2 = pair
    await callback_query.answer(f"Cancelled invalidate of {sym_1}/{sym_2}")

    runner = get_runner()
    strategy = runner.strategies.get("pairs_strategy") if runner else None
    active_pairs: list[tuple[str, str]] = []
    if strategy is not None and hasattr(strategy, "get_metrics"):
        active_pairs = strategy.get_metrics().get("active_pairs", []) or []

    try:
        await callback_query.edit_message_reply_markup(get_pairs_keyboard(active_pairs))
    except Exception as e:
        logger.debug(f"edit_message_reply_markup noop on cancel: {e}")


async def _handle_pairs_refresh_callback(
    callback_query: CallbackQuery, runner: Any
) -> None:
    """Re-render the Pairs submenu from the live strategy state."""
    await callback_query.answer("Refreshing...")
    strategy = runner.strategies.get("pairs_strategy") if runner else None
    active_pairs: list[tuple[str, str]] = []
    if strategy is not None and hasattr(strategy, "get_metrics"):
        active_pairs = strategy.get_metrics().get("active_pairs", []) or []

    try:
        await callback_query.edit_message_reply_markup(get_pairs_keyboard(active_pairs))
    except Exception as e:
        logger.debug(f"edit_message_reply_markup noop on refresh: {e}")


async def _handle_stat_status_detail_callback(
    client: Client, callback_query: CallbackQuery, data: str, runner: Any
) -> None:
    """Show per-strategy status detail (Status → Strategy drill-down).

    Uses the same ``_format_strategy_status`` helper that renders
    pause level, basket/pair assets, history progress, and last-tick
    times for a single strategy.
    """
    name = data.split(":", 1)[1]
    strategy = runner.strategies.get(name) if runner else None
    if not strategy:
        await callback_query.answer(f"Strategy '{name}' not found.")
        return

    await callback_query.answer()
    text = _format_strategy_status(name, strategy)
    await _safe_edit_or_send(
        client,
        callback_query,
        text,
        reply_markup=get_strategy_status_back_keyboard(),
    )


async def _handle_stat_status_back_callback(
    callback_query: CallbackQuery, runner: Any
) -> None:
    """Go back to the strategy status list."""
    await callback_query.answer()
    strategies = getattr(runner, "strategies", None) if runner else None
    if not strategies:
        await callback_query.edit_message_text("No strategies available.")
        return

    lines = ["📊 Strategy Status — select a strategy:"]
    for name, strategy in strategies.items():
        is_listening = bool(getattr(strategy, "is_listening", False))
        status_emoji = "🟢" if is_listening else "🔴"
        lines.append(f"{status_emoji} {name}")

    await callback_query.edit_message_text(
        "\n".join(lines),
        reply_markup=get_strategy_status_keyboard(strategies),
    )
