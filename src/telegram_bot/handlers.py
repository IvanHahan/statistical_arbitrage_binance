"""Message and callback handlers for Telegram bot."""

from datetime import datetime, timezone
from typing import Any, Optional

from loguru import logger
from pyrogram import Client
from pyrogram.types import CallbackQuery, Message

from src.domain import Position
from src.position_manager import get_position_manager
from src.runner import get_runner
from src.trade_manager import get_trade_manager
from src.utils.visualization import draw_bar_chart, draw_pie_chart

from .keyboards import (
    get_invalidate_confirm_keyboard,
    get_main_keyboard,
    get_pairs_keyboard,
    get_positions_keyboard,
    get_status_keyboard,
    get_strategies_keyboard,
)


def _strategy_states(runner) -> dict[str, bool]:
    """Build the ``{strategy_name: is_listening}`` mapping for the
    strategies keyboard.

    Reads the live ``runner.strategies`` dict exactly once per call and
    returns a snapshot of each strategy's ``is_listening`` flag. Empty
    when ``runner`` is None or has no strategies.

    Used by all ``get_strategies_keyboard`` call sites in this module
    to keep the keyboard builder pure (T-022 cleanup).
    """
    strategies = getattr(runner, "strategies", None) or {}
    return {
        name: bool(getattr(strat, "is_listening", False))
        for name, strat in strategies.items()
    }


def format_position_message(position: Position) -> str:
    """Format a position update as a readable message, with different info for open/closed."""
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
        f"  {leg.symbol}: {leg.side} ({leg.status}), qty={leg.quantity}, entry={leg.entry_price}"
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
        return (
            f"{status_emoji} Closed Position {profit_emoji}\n"
            f"ID: {position.id}\n"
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
    await get_runner().pause_all_strategies()
    await message.reply_text("Trading paused.")


async def handle_start_strategy(client: Client, message: Message) -> None:
    """Start a specific trading strategy."""
    if len(message.command) < 2:
        await message.reply_text("Usage: /start_strategy <strategy_name>")
        return

    strategy_name = message.command[1]
    await message.reply_text(f"Starting strategy '{strategy_name}'...")
    await get_runner().start_strategy(strategy_name)
    await message.reply_text(f"Strategy '{strategy_name}' started.")


async def handle_pause_strategy(client: Client, message: Message) -> None:
    """Pause a specific trading strategy."""
    if len(message.command) < 2:
        await message.reply_text("Usage: /pause_strategy <strategy_name>")
        return

    strategy_name = message.command[1]
    await message.reply_text(f"Pausing strategy '{strategy_name}'...")
    await get_runner().pause_strategy(strategy_name)
    await message.reply_text(f"Strategy '{strategy_name}' paused.")


async def handle_start_all(client: Client, message: Message) -> None:
    """Start all trading strategies."""
    await message.reply_text("Starting trading...")
    await get_runner().start_all_strategies()
    await message.reply_text("Trading started.")


async def handle_stop(client: Client, message: Message) -> None:
    """Stop the trading bot and all its components."""
    await message.reply_text("Stopping bot...")
    await get_runner().stop()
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
        "/pause_strategy <strategy_name> - Pause a specific trading strategy\n"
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
    await message.reply_text("Main menu:", reply_markup=get_main_keyboard())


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
    """Show all active trading positions with inline close buttons."""
    positions = await get_position_manager().get_all_active_positions()
    if not positions:
        await message.reply_text("No active positions.")
        return

    text = "\n\n".join(format_position_message(pos) for pos in positions)
    await message.reply_text(text, reply_markup=get_positions_keyboard(positions))


# =============================================================================
# Persistent Keyboard Button Handlers
# =============================================================================


async def handle_positions_button(client: Client, message: Message) -> None:
    """Handle Positions button from persistent keyboard."""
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

    await message.reply_text(
        "\n".join(lines),
        reply_markup=get_strategies_keyboard(_strategy_states(runner)),
    )


async def handle_start_all_button(client: Client, message: Message) -> None:
    """Handle Start All button from persistent keyboard."""
    await message.reply_text("Starting all strategies...")
    try:
        await get_runner().start_all_strategies()
        await message.reply_text("✅ All strategies started.")
    except Exception as e:
        logger.error(f"Failed to start all strategies: {e}")
        await message.reply_text(f"⚠️ Failed to start all strategies: {e}")


async def handle_pause_all_button(client: Client, message: Message) -> None:
    """Handle Pause All button from persistent keyboard."""
    await message.reply_text("Pausing all strategies...")
    try:
        await get_runner().pause_all_strategies()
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
        reply_markup=get_statistics_keyboard(),
    )


async def handle_status_button(client: Client, message: Message) -> None:
    """Handle Status button — show status submenu."""
    await message.reply_text(
        "📡 Status Menu\n\nSelect a component:",
        reply_markup=get_status_keyboard(),
    )


async def handle_status_collector_button(client: Client, message: Message) -> None:
    """Handle Collector status button — show market collector metrics."""
    runner = get_runner()
    if not runner or not getattr(runner, "market_collector", None):
        await message.reply_text(
            "⚠️ Market collector not available.",
            reply_markup=get_status_keyboard(),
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
        f"{status_emoji} {'Running' if running else 'Stopped'} | {conn_emoji} {connection.title()}",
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

    await message.reply_text(
        "\n".join(lines),
        reply_markup=get_status_keyboard(),
    )


async def handle_status_strategy_button(client: Client, message: Message) -> None:
    """Handle Strategy status button — show pair strategy metrics."""
    runner = get_runner()
    if not runner or not getattr(runner, "strategies", None):
        await message.reply_text(
            "⚠️ No strategies available.",
            reply_markup=get_status_keyboard(),
        )
        return

    lines = ["📊 Strategy Status"]

    for name, strategy in runner.strategies.items():
        is_listening = getattr(strategy, "is_listening", False)
        status_emoji = "🟢" if is_listening else "🔴"

        lines.append("")
        lines.append(f"{status_emoji} {name}")

        # Try to get metrics from the strategy
        if hasattr(strategy, "get_metrics"):
            metrics = strategy.get_metrics()
            total_pairs = metrics.get("total_pairs", 0)
            pairs = metrics.get("pairs", [])
            active_pairs = metrics.get("active_pairs", [])
            expired_pairs = metrics.get("expired_pairs", [])

            lines.append(f"  Listening: {'yes' if is_listening else 'no'}")
            lines.append(f"  Pairs: {total_pairs}")

            if pairs:
                lines.append("  ")
                lines.append("  Pairs:")
                for pair in pairs:
                    pair_str = f"{pair[0]}/{pair[1]}"
                    if pair in active_pairs:
                        # Check if it has expiry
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
                                        f"    • {pair_str} — active (expires in {hours:.1f}h)"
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

            # Per-pair history accumulation progress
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

            # Per-symbol last tick times
            last_ticks = metrics.get("last_tick_per_symbol", {})
            if last_ticks:
                lines.append("  ")
                lines.append("  Per-symbol last tick:")
                for sym, ts in sorted(last_ticks.items()):
                    lines.append(f"    • {sym} — {_time_ago(ts)}")
        else:
            # Fallback if no get_metrics
            extra_info = None
            if hasattr(strategy, "pair"):
                extra_info = f"pair={getattr(strategy, 'pair')}"
            elif hasattr(strategy, "assets"):
                extra_info = f"assets={getattr(strategy, 'assets')}"
            lines.append(f"  Status: {'Active' if is_listening else 'Paused'}")
            if extra_info:
                lines.append(f"  {extra_info}")

    await message.reply_text(
        "\n".join(lines),
        reply_markup=get_status_keyboard(),
    )


async def handle_status_risk_button(client: Client, message: Message) -> None:
    """Handle Risk Manager status button — show risk manager metrics."""
    runner = get_runner()
    if not runner or not getattr(runner, "risk_manager", None):
        await message.reply_text(
            "⚠️ Risk manager not available.",
            reply_markup=get_status_keyboard(),
        )
        return

    risk_mgr = runner.risk_manager
    metrics = risk_mgr.get_metrics()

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

    await message.reply_text(
        "\n".join(lines),
        reply_markup=get_status_keyboard(),
    )


async def handle_status_scheduler_button(client: Client, message: Message) -> None:
    """Handle Scheduler status button — show scheduled jobs and run times."""
    runner = get_runner()
    if not runner or not getattr(runner, "scheduler", None):
        await message.reply_text(
            "⚠️ Scheduler not available.",
            reply_markup=get_status_keyboard(),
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

    await message.reply_text(
        "\n".join(lines),
        reply_markup=get_status_keyboard(),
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
            reply_markup=get_status_keyboard(),
        )
        return

    strategy = runner.strategies.get("pairs_strategy")
    if strategy is None:
        await message.reply_text(
            "⚠️ pairs_strategy is not configured.",
            reply_markup=get_status_keyboard(),
        )
        return

    metrics = strategy.get_metrics() if hasattr(strategy, "get_metrics") else {}
    active_pairs = metrics.get("active_pairs", []) or []
    obsolete_pairs = metrics.get("obsolete_pairs", []) or []

    lines = [
        "📋 Active Pairs",
        "",
        f"Active: {len(active_pairs)}",
        f"Obsolete (exit-only): {len(obsolete_pairs)}",
        "",
    ]
    if active_pairs:
        lines.append(
            "Tap 🚫 Invalidate to mark a pair as exit-only "
            "(two-tap confirm)."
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
        "Main Menu",
        reply_markup=get_main_keyboard(),
    )


async def handle_main_stats_button(client: Client, message: Message) -> None:
    """Handle Main Statistics button."""
    from .keyboards import get_statistics_keyboard

    portfolio_manager = get_runner().portfolio_manager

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
        reply_markup=get_statistics_keyboard(),
    )


async def handler_per_strategy_stats_button(client: Client, message: Message) -> None:
    """Handle Per Strategy Statistics button."""
    from .keyboards import get_statistics_keyboard

    portfolio_manager = get_runner().portfolio_manager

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

    await message.reply_text(
        "\n".join(lines),
        reply_markup=get_statistics_keyboard(),
    )


async def handler_per_symbol_stats_button(client: Client, message: Message) -> None:
    """Handle Per Symbol Statistics button."""
    from .keyboards import get_statistics_keyboard

    portfolio_manager = get_runner().portfolio_manager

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

    await message.reply_text(
        "\n".join(lines),
        reply_markup=get_statistics_keyboard(),
    )


# =============================================================================
# Callback Query Handlers
# =============================================================================


async def handle_callback(client: Client, callback_query: CallbackQuery) -> None:
    """Handle inline keyboard callback queries for strategy controls."""
    raw_data = callback_query.data or b""
    data = raw_data.decode("utf-8", errors="ignore").strip() if isinstance(
        raw_data, bytes
    ) else str(raw_data).strip()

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
    elif data.startswith("pause:"):
        await _handle_pause_strategy_callback(callback_query, data, runner)
    elif data == "start_all":
        await _handle_start_all_callback(callback_query, runner)
    elif data == "pause_all":
        await _handle_pause_all_callback(callback_query, runner)
    elif data == "noop":
        await callback_query.answer("No strategies available.")
    elif data == "get_positions_menu":
        await _handle_get_positions_callback(callback_query)
    elif data.startswith("close_pos:"):
        await _handle_close_position_callback(callback_query, data)
    elif data == "close_all_positions":
        await _handle_close_all_positions_callback(callback_query)
    elif data == "close_profitable_positions":
        await _handle_close_profitable_positions_callback(callback_query)
    elif data.startswith("invalidate:") and not data.startswith(
        "invalidate_confirm:"
    ) and not data.startswith("invalidate_cancel:"):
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

        # Refresh the positions display
        positions = await get_position_manager().get_all_active_positions()

        if positions:
            new_text = "\n\n".join(format_position_message(pos) for pos in positions)
        else:
            new_text = "✅ Position closed. No active positions remaining."

        await callback_query.edit_message_text(
            new_text,
            reply_markup=(
                get_positions_keyboard(positions)
                if positions
                else get_strategies_keyboard(_strategy_states(get_runner()))
            ),
        )
    except Exception as e:
        logger.error(f"Failed to close position '{position_id}': {e}")
        await callback_query.answer(f"⚠️ Failed to close position: {e}", show_alert=True)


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

        # Refresh the positions display
        positions = await get_position_manager().get_all_active_positions()

        if positions:
            new_text = "\n\n".join(format_position_message(pos) for pos in positions)
        else:
            new_text = f"✅ Closed {count} profitable position(s). No active positions remaining."

        await callback_query.edit_message_text(
            new_text,
            reply_markup=(
                get_positions_keyboard(positions)
                if positions
                else get_strategies_keyboard(_strategy_states(get_runner()))
            ),
        )
    except Exception as e:
        logger.error(f"Failed to close profitable positions: {e}")
        await callback_query.answer(
            f"⚠️ Failed to close profitable positions: {e}", show_alert=True
        )


async def _handle_get_positions_callback(callback_query: CallbackQuery) -> None:
    """Show active positions with close buttons for each position."""
    positions = await get_position_manager().get_all_active_positions()

    # Build new text
    if positions:
        new_text = "\n\n".join(format_position_message(pos) for pos in positions)
        keyboard = get_positions_keyboard(positions)
    else:
        new_text = "No active positions."
        keyboard = get_strategies_keyboard(_strategy_states(get_runner()))

    message = callback_query.message
    current_text = message.text if message else None

    # Determine whether the text is unchanged
    unchanged = current_text == new_text

    # Case 1: No positions + unchanged → nothing to update
    if unchanged and not positions:
        await callback_query.answer("No change in positions.")
        return

    # Case 2: Positions exist + unchanged → force update with zero-width space
    if unchanged and positions:
        new_text += "\u200b"

    # Try editing the message safely
    # Answer callback first to avoid timeout, then edit
    await callback_query.answer()
    try:
        await callback_query.edit_message_text(
            new_text,
            reply_markup=keyboard,
        )
    except Exception as e:
        # This handles deleted messages, race conditions, and Telegram internals
        # Note: callback already answered above, so just log the error
        logger.error(f"[PositionsCallback] edit_message_text failed: {e}")


async def _handle_start_strategy_callback(
    callback_query: CallbackQuery, data: str, runner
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
    callback_query: CallbackQuery, data: str, runner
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


async def _handle_start_all_callback(callback_query: CallbackQuery, runner) -> None:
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


async def _handle_pause_all_callback(callback_query: CallbackQuery, runner) -> None:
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


async def _handle_invalidate_callback(
    callback_query: CallbackQuery, data: str
) -> None:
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
    """Second tap: invalidate the pair (T-037 D3 propagation).

    The callback-data format is ``invalidate_confirm:sym1:sym2``.
    On success: ``crud.invalidate_pair(strategy_type, pair)``
    (soft delete: ``UPDATE … SET expires_at = now() WHERE …``)
    + publish ``pairs:invalidate`` on the Redis stream so the
    strategy reloads its in-memory state via
    :meth:`PairsStrategy.on_pairs_invalidated` -> ``_reload_pairs``.
    On failure: log + alert the operator via the message text.

    The handler never calls ``crud.delete_pair`` directly — that is
    the strategy's exit-only cleanup path (see AGENTS.md
    anti-pattern block + ADR-013 D3).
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
            f"⚠️ Runner is not initialized; cannot invalidate "
            f"{sym_1}/{sym_2}.",
            reply_markup=get_strategies_keyboard({}),
        )
        return

    db_pool = getattr(runner, "db", None)
    if db_pool is None:
        await callback_query.edit_message_text(
            f"⚠️ DB pool is not available; cannot invalidate {sym_1}/{sym_2}.",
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
        from src.data_operations.discovered_pairs import DiscoveredPairCRUD

        crud = DiscoveredPairCRUD(db_pool)
        updated = await crud.invalidate_pair("pairs_strategy", pair)
        if updated == 0:
            await callback_query.edit_message_text(
                f"ℹ️ {sym_1}/{sym_2} was not in the discovered pairs table; "
                f"nothing to invalidate. The pair may have already been "
                f"removed by the next auto-discovery cycle.",
                reply_markup=get_pairs_keyboard([]),
            )
            return

        # Publish the invalidate event so the strategy reloads its
        # in-memory state via PairsStrategy.on_pairs_invalidated →
        # _reload_pairs (which resets _pairs + _last_entry_time +
        # last_log_time and rebuilds from the DB + active positions).
        import json

        await publisher.publish(
            "pairs:invalidate",
            {
                "data": json.dumps(
                    {
                        "strategy_name": "pairs_strategy",
                        "invalidated_pairs": [list(pair)],
                        "invalidated_at": (
                            datetime.now(timezone.utc).isoformat()
                        ),
                    }
                )
            },
        )

        # Re-render the Pairs submenu with the (now-reloaded) active
        # pairs. Use a fresh read from the strategy's get_metrics().
        strategy = runner.strategies.get("pairs_strategy")
        active_pairs: list[tuple[str, str]] = []
        if strategy is not None and hasattr(strategy, "get_metrics"):
            active_pairs = (
                strategy.get_metrics().get("active_pairs", []) or []
            )

        await callback_query.edit_message_text(
            f"✅ Invalidated {sym_1}/{sym_2}\n\n"
            f"New entries blocked; open positions will continue to close "
            f"normally. The pair has been removed from the strategy's "
            f"active set; the next auto-discovery cycle will reclaim the "
            f"DB row.",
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
        active_pairs = (
            strategy.get_metrics().get("active_pairs", []) or []
        )

    try:
        await callback_query.edit_message_reply_markup(
            get_pairs_keyboard(active_pairs)
        )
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
        active_pairs = (
            strategy.get_metrics().get("active_pairs", []) or []
        )

    try:
        await callback_query.edit_message_reply_markup(
            get_pairs_keyboard(active_pairs)
        )
    except Exception as e:
        logger.debug(f"edit_message_reply_markup noop on refresh: {e}")
