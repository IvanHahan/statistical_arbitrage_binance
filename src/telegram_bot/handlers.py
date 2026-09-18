"""Message and callback handlers for Telegram bot."""

import json
from datetime import datetime, timezone
from typing import Any, Optional, cast

from loguru import logger
from pyrogram import Client
from pyrogram.types import CallbackQuery, Message

from src.domain import Position
from src.data_operations.positions import PositionCRUD
from src.services.portfolio import get_portfolio_statistics
from src.services.basket_strategy_service import BasketStrategyService
from src.services.market_collector_service import collector_state_label
from src.services.position_monitor_service import PositionMonitorService
from src.services.postgres_service import PostgresService
from src.services.redis_service import RedisService
from src.services.registry import get_service_registry, reset_service_registry
from src.services.scheduler_service import SchedulerService
from src.services.trading_service import TradingService
from src.strategies.job_strategy import JobStrategy
from src.strategies.registry import get_strategy_registry, reset_strategy_registry
from src.strategies.strategy import Strategy
from src.telegram_bot.utils import TELEGRAM_MAX_MESSAGE_LENGTH, split_message
from src.utils.visualization import draw_bar_chart, draw_pie_chart
from src.utils.market_hours import is_session_open, next_session_open

from .keyboards import (
    RUNNING_MODE_EXIT_ONLY,
    RUNNING_MODE_FULL,
    StrategyState,
    get_baskets_status_keyboard,
    get_close_all_confirm_keyboard,
    get_close_position_confirm_keyboard,
    get_close_profitable_confirm_keyboard,
    get_invalidate_all_baskets_confirm_keyboard,
    get_jobs_status_keyboard,
    get_main_keyboard,
    get_positions_keyboard,
    get_positions_strategy_keyboard,
    get_services_detail_back_keyboard,
    get_services_status_keyboard,
    get_statistics_keyboard,
    job_state_emoji,
    get_shutdown_confirm_keyboard,
    get_status_keyboard,
    get_strategy_pause_submenu,
    get_strategy_start_submenu,
    get_strategy_status_back_keyboard,
    get_strategy_status_keyboard,
    running_mode_label,
    _service_is_running,
)


def _registry_service(service_id: str) -> Any | None:
    """Return a registered service by id, or ``None`` when unavailable."""
    registry = get_service_registry()
    if registry is None or service_id not in registry:
        return None
    return registry.get(service_id)


def _scheduler() -> SchedulerService | None:
    service = _registry_service("scheduler")
    return cast(SchedulerService, service) if service is not None else None


def _trading_service() -> TradingService | None:
    service = _registry_service("trading")
    return cast(TradingService, service) if service is not None else None


def _position_monitor() -> PositionMonitorService | None:
    service = _registry_service("position_monitor")
    return cast(PositionMonitorService, service) if service is not None else None


def _get_position_crud() -> PositionCRUD:
    """Construct a fresh ``PositionCRUD`` from the registered services.

    ``PositionCRUD`` is stateless; pool lifecycle lives on
    ``PostgresService`` / ``RedisService``. Constructing it per call
    keeps handlers from holding a cached reference.
    """
    registry = get_service_registry()
    if registry is None:
        raise RuntimeError("Service registry not initialized")
    postgres = cast(PostgresService, registry.get("postgres"))
    redis_service = cast(RedisService | None, registry.get("redis"))
    return PositionCRUD(postgres, redis_service)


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


def _iter_registry_strategies() -> dict[str, Strategy]:
    """Return registered strategies keyed by strategy name (ADR-025)."""
    registry = get_strategy_registry()
    if registry is None:
        return {}
    return registry.all()


def _strategy(name: str) -> Strategy | None:
    """Return a registered strategy by name, or ``None`` if missing."""
    registry = get_strategy_registry()
    if registry is None:
        return None
    return registry.get_optional(name)


def _job_statuses(scheduler: Any) -> list[Any]:
    """All scheduler job snapshots (including JobStrategy agents)."""
    return list(scheduler.get_job_status())


def _job_by_id(scheduler: Any, job_id: str) -> Any | None:
    return next((j for j in scheduler.jobs if j.job_id == job_id), None)


async def _start_strategy(name: str) -> bool:
    """Start a strategy from the strategy registry. Returns False if missing."""
    strategy = _strategy(name)
    if strategy is None:
        logger.error("Strategy '{}' not found.", name)
        return False

    if isinstance(strategy, BasketStrategyService):
        await strategy.arm_and_start()
    else:
        strategy.start_listening()

    logger.info(
        "Started strategy '{}': is_running={}",
        name,
        getattr(strategy, "is_running", False),
    )
    return True


async def _pause_strategy(name: str) -> bool:
    """Fully shut a strategy via the strategy registry. Returns False if missing."""
    strategy = _strategy(name)
    if strategy is None:
        logger.error("Strategy '{}' not found.", name)
        return False

    if isinstance(strategy, BasketStrategyService):
        await strategy.disarm_and_stop()
    else:
        strategy.stop_listening()
    return True


async def _pause_all_strategies() -> None:
    """Fully shut every strategy registered in the strategy registry."""
    for name in list(_iter_registry_strategies()):
        await _pause_strategy(name)


async def _stop_trading_system() -> bool:
    """Stop strategies, scheduler, and trading services via the registry.

    Mirrors the operator-visible parts of :meth:`Runner.stop` without
    reaching into the runner singleton (process pool shutdown stays
    on the runner lifecycle). Leaves the Telegram bot and infra
    services running so the handler can finish replying.

    Returns ``False`` when the registry is not initialized.
    """
    registry = get_service_registry()
    if registry is None:
        return False

    await _pause_all_strategies()

    scheduler = _scheduler()
    if scheduler is not None:
        await scheduler.stop()

    for service_id in (
        "market_collector",
        "position_monitor",
        "trading",
        "portfolio",
    ):
        if service_id in registry:
            await registry.stop(service_id)

    reset_service_registry()
    reset_strategy_registry()
    return True


def _set_running_mode(name: str, mode: str) -> bool:
    """Set full/exit-only mode on a listening strategy. Returns False if missing."""
    strategy = _strategy(name)
    if strategy is None:
        logger.error("Strategy '{}' not found.", name)
        return False
    if mode == RUNNING_MODE_FULL:
        strategy.run_full()
    elif mode == RUNNING_MODE_EXIT_ONLY:
        strategy.run_exit_only()
    else:
        logger.error("Unknown running mode {!r} for '{}'", mode, name)
        return False
    return True


def _strategy_states() -> dict[str, StrategyState]:
    """Build the ``{strategy_name: StrategyState}`` mapping for the keyboard."""
    result: dict[str, StrategyState] = {}
    for name, strat in _iter_registry_strategies().items():
        is_listening = bool(getattr(strat, "is_running", False))
        running_mode = (
            getattr(strat, "running_mode", RUNNING_MODE_FULL)
            if is_listening
            else RUNNING_MODE_FULL
        )
        session_cfg = getattr(strat, "trading_session", None)
        session_blocked = bool(
            is_listening
            and session_cfg is not None
            and getattr(session_cfg, "enabled", False)
            and not is_session_open(cfg=session_cfg)
        )
        result[name] = StrategyState(
            is_listening=is_listening,
            running_mode=running_mode,
            session_blocked=session_blocked,
        )
    return result


def _is_dry_run_active() -> bool:
    """Read the global ``ExecutionConfig.dry_run`` flag with a safe
    default of ``False`` when the trading service is not registered
    (ADR-015 D1 / D5).

    Used by both the chat-text ``_dry_run_badge`` prefix and the
    reply-keyboard builders (``get_main_keyboard`` /
    ``get_statistics_keyboard`` / ``get_status_keyboard``) so both
    surfaces see the same value via one helper. The flag is
    structurally immutable at runtime — there is no setter, no
    dispatcher, no Telegram UI; the only way to change it is to
    edit the env file and restart the container.
    """
    trading_service = _trading_service()
    if trading_service is None:
        return False
    try:
        return bool(trading_service.execution_engine.config.dry_run)
    except AttributeError:
        return False


def _dry_run_badge() -> str:
    """Return a short prefix string for the main menu when the
    ``ExecutionConfig.dry_run`` flag is on (ADR-015 D1 / D5).

    The flag is structurally immutable at runtime — there is no
    setter on any component, no Telegram UI, no flip-ON guard. The
    bot reads the value via the registered :class:`TradingService`'s
    ``execution_engine.config.dry_run`` and surfaces it in
    operator-facing text. When the trading service is not registered
    or the flag is off, the prefix is empty so the main menu copy is
    unchanged.
    """
    return "🧪 DRY-RUN\n" if _is_dry_run_active() else ""


def _read_running_mode(strategy_name: str) -> str:
    """Read the current running mode for a strategy from the registry."""
    strat = _strategy(strategy_name)
    if strat is None:
        return RUNNING_MODE_FULL
    return str(getattr(strat, "running_mode", RUNNING_MODE_FULL))


def format_position_message(position: Position) -> str:
    """Format a position as a readable message, open or closed."""
    is_open = position.status.lower() == "open"
    status_emoji = "🟢" if is_open else "🔴"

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

    budget = position.metadata.get("position_budget_usd")
    budget_str = f"${budget:g}" if isinstance(budget, (int, float)) else "n/a"
    age = _format_position_age(position)
    legs_str = "\n".join(
        f"{leg.symbol} "
        f"{'+' if leg.side == 'LONG' else '-'}"
        f"${leg.entry_price * leg.quantity:.2f}"
        for leg in position.legs
    )

    if is_open:
        return (
            f"{status_emoji} Open {profit_emoji}\n"
            f"ID: {position.id}\n"
            f"Strategy: {position.strategy_type}\n"
            f"Budget: {budget_str}\n"
            f"uPnL {position.total_unrealized_pnl:.2f}  "
            f"ePnL {position.total_expected_pnl:.2f}\n"
            f"Entry: {position.entry_time}\n"
            f"Open for: {age}\n"
            f"Reason: {position.metadata.get('reason', 'N/A')}\n"
            f"{legs_str}"
        )

    partial_warning = ""
    if position.metadata.get("partial_close"):
        partial_warning = "\n⚠️ PARTIAL CLOSE — some legs did not fill\n"
    return (
        f"{status_emoji} Closed {profit_emoji}"
        f"{partial_warning}"
        f"\nID: {position.id}\n"
        f"Strategy: {position.strategy_type}\n"
        f"Budget: {budget_str}\n"
        f"rPnL {position.total_realized_pnl:.2f}  "
        f"ePnL {position.total_expected_pnl:.2f}\n"
        f"Closed: {position.close_time}\n"
        f"Held: {age}\n"
        f"Reason: {position.metadata.get('reason', 'N/A')}\n"
        f"{legs_str}"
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


def _format_position_age(position: Position) -> str:
    """Human-readable how long a position has been / was open."""
    entry = position.entry_time
    if entry is None:
        return "n/a"
    if entry.tzinfo is None:
        entry = entry.replace(tzinfo=timezone.utc)

    is_open = position.status.lower() == "open"
    if is_open:
        end = datetime.now(timezone.utc)
    else:
        end = position.close_time
        if end is None:
            return "n/a"
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)

    return _humanize_seconds((end - entry).total_seconds())


def _format_scheduled_dt(dt: Optional[datetime]) -> str:
    """Format a scheduled datetime for operator readouts."""
    if dt is None:
        return "n/a"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _format_next_run(status) -> str:
    """Human-readable next-run line for a scheduler job snapshot."""
    if not status.registered or status.next_run_time is None:
        return "n/a"
    try:
        next_run = status.next_run_time
        if next_run.tzinfo is None:
            next_run = next_run.replace(tzinfo=timezone.utc)
        delta = (next_run - datetime.now(timezone.utc)).total_seconds()
        when = "overdue" if delta < 0 else f"in {_humanize_seconds(delta)}"
        return f"{when} ({_format_scheduled_dt(next_run)})"
    except Exception:
        return "unknown"


def _get_registered_service(service_id: str) -> Any | None:
    return _registry_service(service_id)


def _format_services_status_text(snapshots: list[Any]) -> str:
    """Compact Services list header — strategies are excluded (see Strategies)."""
    lines = ["🧩 Services", ""]
    if not snapshots:
        lines.append("No services registered.")
        return "\n".join(lines)

    lines.append("Tap Status for details; Start / Stop to control:")
    lines.append("")
    for snap in snapshots:
        running = _service_is_running(snap.state)
        emoji = "🟢" if running else "🔴"
        lines.append(f"{emoji} {snap.name} — {snap.state}")

    return "\n".join(lines)


def _infra_service_snapshots(snapshots: list[Any]) -> list[Any]:
    """Exclude manually-started strategies from the Services menu."""
    return [snap for snap in snapshots if not snap.manually_started]


def _format_service_snapshot_detail(snap: Any) -> list[str]:
    """Base lines shared by every per-service Status view."""
    running = _service_is_running(snap.state)
    emoji = "🟢" if running else "🔴"
    lines = [
        f"🧩 {snap.name}",
        f"{emoji} State: {snap.state}",
        f"Id: {snap.service_id}",
    ]
    if snap.manually_started:
        lines.append("Manually started: yes")
    if snap.started_at is not None:
        lines.append(f"Started: {_format_scheduled_dt(snap.started_at)}")
    if snap.last_error:
        lines.append(f"Last error: {snap.last_error}")
    return lines


def _format_service_detail_text(service_id: str) -> str | None:
    """Detailed status for one service, or ``None`` if missing."""
    registry = get_service_registry()
    if registry is None or service_id not in registry:
        return None

    # Prefer rich formatters for known metric-heavy services.
    if service_id == "market_collector":
        rich = _format_collector_status_text()
        if rich is not None:
            return rich
    if service_id == "position_monitor":
        rich = _format_risk_status_text()
        if rich is not None:
            return rich

    service = registry.get(service_id)
    snap = service.snapshot()
    lines = _format_service_snapshot_detail(snap)

    get_metrics = getattr(service, "get_metrics", None)
    if callable(get_metrics):
        try:
            metrics = get_metrics()
        except Exception as exc:  # noqa: BLE001
            lines.append("")
            lines.append(f"Metrics unavailable: {exc}")
        else:
            if isinstance(metrics, dict) and metrics:
                lines.append("")
                lines.append("Metrics:")
                for key, value in sorted(metrics.items()):
                    if isinstance(value, (dict, list)):
                        continue
                    lines.append(f"  • {key}: {value}")

    return "\n".join(lines)


def _format_jobs_status_text(scheduler: Any) -> str:
    status_emoji = "🟢" if scheduler.started else "🔴"
    status_label = "Started" if scheduler.started else "Stopped"
    lines = [
        "⏱ Scheduled Jobs",
        f"{status_emoji} Scheduler {status_label}",
        "",
    ]

    statuses = _job_statuses(scheduler)
    if not statuses:
        lines.append("No jobs configured.")
        return "\n".join(lines)

    for status in statuses:
        emoji = job_state_emoji(status.state)
        lines.append(f"{emoji} {status.name} ({status.job_id})")
        lines.append(
            f"  interval: {status.interval_sec:.0f}s | "
            f"state: {emoji} {status.state.value} | "
            f"enabled: {'yes' if status.enabled else 'no'} | "
            f"registered: {'yes' if status.registered else 'no'}"
        )
        lines.append(f"  next run: {_format_next_run(status)}")
        last_run = status.last_run_at
        if last_run is None:
            lines.append("  last run: never")
        else:
            lines.append(
                f"  last run: {_time_ago_dt(last_run)} "
                f"({_format_scheduled_dt(last_run)})"
            )
        lines.append("")

    return "\n".join(lines).rstrip()


async def _render_services_status(
    client: Client, callback_query: CallbackQuery
) -> None:
    registry = get_service_registry()
    if registry is None:
        await callback_query.answer("Service registry not available.", show_alert=True)
        return
    snapshots = _infra_service_snapshots(registry.get_status())
    await _safe_edit_or_send(
        client,
        callback_query,
        _format_services_status_text(snapshots),
        reply_markup=get_services_status_keyboard(snapshots),
    )


async def _render_jobs_status(
    client: Client, callback_query: CallbackQuery
) -> None:
    scheduler = _scheduler()
    if scheduler is None:
        await callback_query.answer("Scheduler not available.", show_alert=True)
        return
    jobs = _job_statuses(scheduler)
    await _safe_edit_or_send(
        client,
        callback_query,
        _format_jobs_status_text(scheduler),
        reply_markup=get_jobs_status_keyboard(jobs),
    )


def format_position_concise(position: Position) -> str:
    """One-line compact position summary for the All Positions view."""
    is_open = position.status.lower() == "open"
    emoji = "🟢" if is_open else "🔴"
    pnl = position.total_unrealized_pnl if is_open else position.total_realized_pnl
    pnl_str = f"{pnl:+.2f}"
    legs = " ".join(
        f"{leg.symbol}:"
        f"{'+' if leg.side == 'LONG' else '-'}"
        f"${leg.entry_price * leg.quantity:.0f}"
        for leg in position.legs
    )
    budget = position.metadata.get("position_budget_usd")
    budget_str = f"${budget:g}" if isinstance(budget, (int, float)) else ""
    budget_part = f" {budget_str}" if budget_str else ""
    age = _format_position_age(position)
    return (
        f"{emoji} [{position.strategy_type}] {position.id[:8]} "
        f"PnL {pnl_str}{budget_part} | {age} | {legs}"
    )


def _format_strategy_status_list_text() -> str:
    """Compact Strategies list header — same shape as Services."""
    states = _strategy_states()
    if not states:
        return "📋 Strategies\n\nNo strategies available."

    lines = [
        "📋 Strategies",
        "",
        "Tap Status for details; Start / Stop to control:",
        "",
    ]
    for name, state in sorted(states.items()):
        if state.is_listening and state.running_mode == RUNNING_MODE_EXIT_ONLY:
            emoji = "🟡"
            mode_label = running_mode_label(state.running_mode)
        elif state.is_listening:
            emoji = "🟢"
            mode_label = running_mode_label(state.running_mode)
        else:
            emoji = "🔴"
            mode_label = "stopped"
        lines.append(f"{emoji} {name} — {mode_label}")
    return "\n".join(lines)


async def _render_strategy_status(
    client: Client | None,
    target: Message | CallbackQuery,
) -> None:
    """Render the Status → Strategy view with live controls."""
    text = _format_strategy_status_list_text()
    markup = get_strategy_status_keyboard(_strategy_states())
    if isinstance(target, CallbackQuery):
        try:
            await target.edit_message_text(text, reply_markup=markup)
        except Exception as e:
            logger.debug(f"edit_message_text noop on strategy status: {e}")
    else:
        await _safe_reply(target, text, reply_markup=markup)


async def _edit_message_with_strategy_status_keyboard(
    callback_query: CallbackQuery, text: str
) -> None:
    """Edit the callback message to ``text`` + the live strategy status keyboard."""
    try:
        await callback_query.edit_message_text(
            text,
            reply_markup=get_strategy_status_keyboard(_strategy_states()),
        )
    except Exception as e:
        logger.debug(f"edit_message_text noop: {e}")


def _format_strategy_status(name: str, strategy: Any) -> str:
    """Format status text for a single strategy."""
    is_listening = bool(getattr(strategy, "is_running", False))
    session_cfg = getattr(strategy, "trading_session", None)
    session_blocked = bool(
        is_listening
        and session_cfg is not None
        and getattr(session_cfg, "enabled", False)
        and not is_session_open(cfg=session_cfg)
    )
    if session_blocked:
        status_emoji = "🟠"
    else:
        status_emoji = "🟢" if is_listening else "🔴"
    lines: list[str] = [f"{status_emoji} {name}"]

    if hasattr(strategy, "get_metrics"):
        metrics = strategy.get_metrics()
        pause_label = metrics.get("pause_label", "Full")
        entries_paused = metrics.get("entries_paused", False)
        exits_paused = metrics.get("exits_paused", False)
        is_basket = isinstance(strategy, BasketStrategyService)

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
            if (
                session_blocked
                or metrics.get("entries_blocked_reason") == "market_hours"
            ):
                lines.append("  Entries: blocked (market hours)")
                next_open = metrics.get("next_session_open")
                if not next_open and session_cfg is not None:
                    nxt = next_session_open(cfg=session_cfg)
                    next_open = nxt.isoformat() if nxt is not None else None
                if next_open:
                    lines.append(f"  Next open: {next_open}")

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
        extra_info = None
        if hasattr(strategy, "assets"):
            extra_info = f"assets={getattr(strategy, 'assets')}"
        lines.append(f"  Status: {'Active' if is_listening else 'Paused'}")
        if session_blocked:
            lines.append("  Entries: blocked (market hours)")
            nxt = next_session_open(cfg=session_cfg) if session_cfg else None
            if nxt is not None:
                lines.append(f"  Next open: {nxt.isoformat()}")
        if extra_info:
            lines.append(f"  {extra_info}")

    return "\n".join(lines)


def _iter_basket_strategies():
    """Yield ``(name, strategy)`` for basket strategies in the registry."""
    for name, strategy in _iter_registry_strategies().items():
        if isinstance(strategy, BasketStrategyService):
            yield name, strategy


def _collect_active_baskets_by_strategy() -> dict[str, list[tuple[str, ...]]]:
    """Return active baskets grouped by basket-strategy name."""
    grouped: dict[str, list[tuple[str, ...]]] = {}
    for name, strategy in _iter_basket_strategies():
        assets_list = [
            basket.assets for basket in strategy.active_baskets
        ]
        if assets_list:
            grouped[name] = assets_list
    return grouped


def _format_baskets_status_text() -> str:
    """Build the Baskets readout across all basket strategies."""
    grouped = _collect_active_baskets_by_strategy()
    lines = ["📋 Active Baskets (all basket strategies)", ""]

    if not grouped:
        lines.append("No active baskets.")
        return "\n".join(lines)

    total = sum(len(baskets) for baskets in grouped.values())
    lines.append(f"Total: {total} active basket(s)")
    lines.append("")

    for name in sorted(grouped):
        lines.append(f"{name}:")
        for assets in grouped[name]:
            lines.append(f"  • {'/'.join(assets)}")
        lines.append("")

    return "\n".join(lines).rstrip()


async def _publish_baskets_invalidate(
    strategy_name: str,
    invalidated_baskets: list[tuple[str, ...]],
) -> None:
    """Publish a basket-invalidate event for one basket strategy."""
    bus_service = _get_registered_service("event_bus")
    if bus_service is None or not invalidated_baskets:
        return

    from src.services.event_bus import EventType

    await bus_service.publish(
        EventType.BASKETS_INVALIDATE,
        {
            "data": json.dumps(
                {
                    "strategy_name": strategy_name,
                    "invalidated_baskets": [
                        list(assets) for assets in invalidated_baskets
                    ],
                    "invalidated_at": datetime.now(timezone.utc).isoformat(),
                }
            )
        },
    )


async def _render_baskets_status(callback_query: CallbackQuery) -> None:
    """Edit the callback message to show the current basket status view."""
    grouped = _collect_active_baskets_by_strategy()
    await callback_query.edit_message_text(
        _format_baskets_status_text(),
        reply_markup=get_baskets_status_keyboard(has_active_baskets=bool(grouped)),
    )


# =============================================================================
# Command Handlers
# =============================================================================


async def handle_ping(client: Client, message: Message) -> None:
    """Handle ping command to check bot responsiveness and stack identity."""
    import os

    config_path = os.getenv("CONFIG_PATH", "config/binance.yaml")
    exchange = os.getenv("EXCHANGE", "binance")
    mode = os.getenv("MODE", "testnet")
    strategies = sorted(_iter_registry_strategies().keys())
    dry_run = _is_dry_run_active()
    await message.reply_text(
        "Pong\n"
        f"exchange={exchange} mode={mode}\n"
        f"config={config_path}\n"
        f"dry_run={dry_run}\n"
        f"strategies={', '.join(strategies) if strategies else '(none)'}"
    )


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
        trading_service = _trading_service()
        if trading_service is None:
            await message.reply_text("Trading service not initialized.")
            return
        signal = await trading_service.open_position(symbol, direction)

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
    active_positions = await _get_position_crud().get_all_active_positions()

    if not active_positions:
        await message.reply_text("No active positions to close.")
        return

    trading_service = _trading_service()
    if trading_service is None:
        await message.reply_text("Trading service not initialized.")
        return
    await message.reply_text("Closing all positions...")
    await trading_service.close_all_positions()
    await message.reply_text("All positions have been closed.")


async def handle_pause_all(client: Client, message: Message) -> None:
    """Pause all trading strategies."""
    await message.reply_text("Pausing trading...")
    await _pause_all_strategies()
    await message.reply_text("Trading paused.")


async def handle_start_strategy(client: Client, message: Message) -> None:
    """Start a specific trading strategy."""
    if len(message.command) < 2:
        await message.reply_text("Usage: /start_strategy <strategy_name>")
        return

    strategy_name = message.command[1]
    await message.reply_text(f"Starting strategy '{strategy_name}'...")
    started = await _start_strategy(strategy_name)
    if not started:
        await message.reply_text(f"⚠️ Strategy '{strategy_name}' not found.")
        return
    await message.reply_text(f"Strategy '{strategy_name}' started.")


async def handle_pause_strategy(client: Client, message: Message) -> None:
    """Pause a specific trading strategy."""
    if len(message.command) < 2:
        await message.reply_text("Usage: /pause_strategy <strategy_name>")
        return

    strategy_name = message.command[1]
    await message.reply_text(f"Pausing strategy '{strategy_name}'...")
    paused = await _pause_strategy(strategy_name)
    if not paused:
        await message.reply_text(f"⚠️ Strategy '{strategy_name}' not found.")
        return
    await message.reply_text(f"Strategy '{strategy_name}' paused.")


async def handle_running_mode(client: Client, message: Message) -> None:
    """Set the running mode on a listening strategy.

    Usage: ``/running_mode <strategy_name> <mode>`` where ``<mode>`` is
    ``full``, ``exit_only``, or ``shut``.
    """
    if len(message.command) < 3:
        await message.reply_text(
            "Usage: /running_mode <strategy_name> <mode>\n"
            "Modes: full | exit_only | shut"
        )
        return

    strategy_name = message.command[1]
    raw_mode = message.command[2].lower()

    if _strategy(strategy_name) is None:
        await message.reply_text(f"⚠️ Strategy '{strategy_name}' not found.")
        return

    if raw_mode == "shut":
        await message.reply_text(f"Shutting '{strategy_name}'...")
        await _pause_strategy(strategy_name)
        await message.reply_text(f"⏹ '{strategy_name}' is now fully shut.")
        return

    if raw_mode == "full":
        await message.reply_text(f"Setting '{strategy_name}' to full operation...")
        _set_running_mode(strategy_name, RUNNING_MODE_FULL)
        await message.reply_text(f"▶️ '{strategy_name}' is running full.")
        return

    if raw_mode in ("exit_only", "exit-only", "entries"):
        await message.reply_text(f"Setting '{strategy_name}' to exit-only...")
        _set_running_mode(strategy_name, RUNNING_MODE_EXIT_ONLY)
        await message.reply_text(
            f"⏸ '{strategy_name}': new entries blocked; exits still running."
        )
        return

    await message.reply_text(
        f"⚠️ Unknown running mode: {raw_mode}\n"
        f"Valid modes: full | exit_only | shut"
    )


async def handle_pause_level(client: Client, message: Message) -> None:
    """Backward-compatible alias for :func:`handle_running_mode`."""
    await handle_running_mode(client, message)


async def handle_stop(client: Client, message: Message) -> None:
    """Stop the trading bot and all its components."""
    await message.reply_text("Stopping bot...")
    if not await _stop_trading_system():
        await message.reply_text("Service registry not initialized.")
        return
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
        "/running_mode <strategy_name> <mode> - Set full or exit-only mode\n"
        "  Levels: entries (no new positions) | all (no decisions) | "
        "none (back to full) | shut (fully stop)\n"
        "/start - Start the trading bot\n"
        "/stop - Stop the trading bot\n"
        "/help - Show this help message\n"
        "/menu - Show the main operator keyboard\n"
        "/strategies - List available strategies "
        "(use Strategies on the keyboard to control them)\n"
        "/get_positions - Show all active positions\n"
        "\n"
        "Main keyboard: Positions · Statistics · Services · Jobs · Strategies"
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
    strategies = _iter_registry_strategies()
    if not strategies:
        await message.reply_text(
            "No strategies configured or registry not initialized."
        )
        return

    lines = ["Available strategies:"]
    for name, strat in strategies.items():
        status = "Active" if getattr(strat, "is_running", False) else "Paused"

        extra_info = None
        if hasattr(strat, "assets"):
            extra_info = f"assets={getattr(strat, 'assets')}"

        line = f"- {name}: {status}"
        if extra_info:
            line += f" ({extra_info})"
        lines.append(line)

    await message.reply_text("\n".join(lines))


async def handle_get_positions(client: Client, message: Message) -> None:
    """Show positions submenu — select a strategy or view all."""
    positions = await _get_position_crud().get_all_active_positions()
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


async def handle_close_all_button(client: Client, message: Message) -> None:
    """Handle Close All button from persistent keyboard."""
    active_positions = await _get_position_crud().get_all_active_positions()
    if not active_positions:
        await message.reply_text("No active positions to close.")
        return

    await message.reply_text(f"Closing {len(active_positions)} position(s)...")
    try:
        trading_service = _trading_service()
        if trading_service is None:
            await message.reply_text("Trading service not initialized.")
            return
        await trading_service.close_all_positions()
        await message.reply_text("✅ All positions have been closed.")
    except Exception as e:
        logger.error(f"Failed to close all positions: {e}")
        await message.reply_text(f"⚠️ Failed to close positions: {e}")


async def handle_help_button(client: Client, message: Message) -> None:
    """Handle Help button from persistent keyboard."""
    await handle_help(client, message)


async def handle_statistics_button(client: Client, message: Message) -> None:
    """Handle Statistics button — inline menu; main reply keyboard stays."""
    await _safe_reply(
        message,
        "📈 Statistics\n\nSelect an option:",
        reply_markup=get_statistics_keyboard(),
    )


async def handle_status_button(client: Client, message: Message) -> None:
    """Legacy Status hub — kept for cached old reply keyboards."""
    await message.reply_text(
        "📡 Status Menu\n\nSelect a component:",
        reply_markup=get_status_keyboard(dry_run=_is_dry_run_active()),
    )


def _format_collector_status_text() -> str | None:
    """Return market-collector status text, or ``None`` if unavailable."""
    registry = get_service_registry()
    if registry is None or "market_collector" not in registry:
        return None

    collector = registry.get("market_collector")
    metrics = collector.get_metrics()

    state_name = metrics.get("state", "STOPPED")
    connection = metrics.get("connection_state", "unknown")
    if state_name == "RUNNING_COLLECTING":
        status_emoji = "🟢"
    elif state_name == "RUNNING_STANDBY":
        status_emoji = "🟡"
    else:
        status_emoji = "🔴"
    conn_emoji = (
        "🟢"
        if connection == "connected"
        else "🟡" if connection == "connecting" else "🔴"
    )

    state_label = collector_state_label(state_name)
    lines = [
        "📡 Market Collector Status",
        f"{status_emoji} {state_label} | {conn_emoji} {connection.title()}",
        f"Symbols: {len(metrics.get('symbols', []))}",
    ]

    last_update_ms = metrics.get("last_update_ms")
    if last_update_ms is not None:
        lines.append(f"Last update: {last_update_ms}ms ago")

    last_ticks = metrics.get("last_tick_per_symbol", {})
    if last_ticks:
        lines.append("")
        lines.append("Per-symbol last tick:")
        for sym, ts in sorted(last_ticks.items()):
            lines.append(f"  • {sym} — {_time_ago(ts)}")

    return "\n".join(lines)


def _format_risk_status_text() -> str | None:
    """Return position-monitor status text, or ``None`` if unavailable."""
    position_monitor = _position_monitor()
    if position_monitor is None:
        return None

    metrics = position_monitor.get_metrics()
    is_running = metrics.get("is_running", False)
    enabled = metrics.get("enabled", False)
    status_emoji = "🟢" if is_running else "🔴"

    lines = [
        "🛡 Position Monitor Status",
        f"{status_emoji} {'Listening' if is_running else 'Stopped'}",
        f"Enabled: {'yes' if enabled else 'no'}",
        f"Trailing stop: {metrics.get('trailing_stop_pct') or 'off'}",
        f"Symbols: {metrics.get('total_symbols', 0)}",
    ]

    last_ticks = metrics.get("last_tick_per_symbol", {})
    if last_ticks:
        lines.append("")
        lines.append("Per-symbol last tick:")
        for sym, ts in sorted(last_ticks.items()):
            lines.append(f"  • {sym} — {_time_ago(ts)}")

    return "\n".join(lines)


async def handle_status_collector_button(client: Client, message: Message) -> None:
    """Legacy Collector reply button — kept for cached Status keyboards."""
    text = _format_collector_status_text()
    if text is None:
        await message.reply_text(
            "⚠️ Market collector not available.",
            reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
        )
        return

    await _safe_reply(
        message,
        text,
        reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
    )


async def handle_strategies_button(client: Client, message: Message) -> None:
    """Handle Strategies button — list strategies with start/stop controls."""
    registry = get_service_registry()
    if registry is None:
        await message.reply_text(
            "⚠️ Service registry not available.",
            reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
        )
        return

    await _render_strategy_status(client, message)


async def handle_status_strategy_button(client: Client, message: Message) -> None:
    """Legacy Strategy reply button — delegates to Strategies."""
    await handle_strategies_button(client, message)


async def handle_status_risk_button(client: Client, message: Message) -> None:
    """Legacy Risk reply button — kept for cached Status keyboards."""
    text = _format_risk_status_text()
    if text is None:
        await message.reply_text(
            "⚠️ Position monitor not available.",
            reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
        )
        return

    await _safe_reply(
        message,
        text,
        reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
    )


async def handle_status_scheduler_button(client: Client, message: Message) -> None:
    """Legacy Scheduler reply button — kept for cached Status keyboards."""
    scheduler = _scheduler()
    if not scheduler:
        await message.reply_text(
            "⚠️ Scheduler not available.",
            reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
        )
        return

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
        emoji = job_state_emoji(status.state)
        lines.append(f"{emoji} {status.job_id}")
        lines.append(
            f"  interval: {status.interval_sec:.0f}s | "
            f"state: {emoji} {status.state.value} | "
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
        reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
    )


async def handle_services_button(client: Client, message: Message) -> None:
    """Handle Services — inline keyboard; strategies excluded (see Strategies)."""
    registry = get_service_registry()
    if registry is None:
        await _safe_reply(
            message,
            "⚠️ Service registry not available.",
            reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
        )
        return

    snapshots = _infra_service_snapshots(registry.get_status())
    # InlineKeyboardMarkup only — do not pass a ReplyKeyboardMarkup so
    # the persistent main keyboard is not replaced.
    await _safe_reply(
        message,
        _format_services_status_text(snapshots),
        reply_markup=get_services_status_keyboard(snapshots),
    )


async def handle_status_services_button(client: Client, message: Message) -> None:
    """Alias for :func:`handle_services_button` (legacy Status label)."""
    await handle_services_button(client, message)


async def handle_jobs_button(client: Client, message: Message) -> None:
    """Handle Jobs button — list scheduler jobs with controls."""
    scheduler = _scheduler()
    if not scheduler:
        await _safe_reply(
            message,
            "⚠️ Scheduler not available.",
            reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
        )
        return

    await _safe_reply(
        message,
        _format_jobs_status_text(scheduler),
        reply_markup=get_jobs_status_keyboard(_job_statuses(scheduler)),
    )


async def handle_status_jobs_button(client: Client, message: Message) -> None:
    """Alias for :func:`handle_jobs_button` (legacy Status label)."""
    await handle_jobs_button(client, message)


async def handle_status_baskets_button(client: Client, message: Message) -> None:
    """Legacy Baskets reply button — kept for cached Status keyboards."""
    if not _iter_registry_strategies():
        await message.reply_text(
            "⚠️ No strategies available.",
            reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
        )
        return

    basket_strategies = list(_iter_basket_strategies())
    if not basket_strategies:
        await message.reply_text(
            "⚠️ No basket strategies configured.",
            reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
        )
        return

    grouped = _collect_active_baskets_by_strategy()
    await message.reply_text(
        _format_baskets_status_text(),
        reply_markup=get_baskets_status_keyboard(has_active_baskets=bool(grouped)),
    )


async def handle_back_button(client: Client, message: Message) -> None:
    """Handle Back button to return to main keyboard."""
    await message.reply_text(
        f"{_dry_run_badge()}Main Menu",
        reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
    )


def _format_main_stats_text(stats: dict[str, Any]) -> str:
    return (
        "🏠 Main Statistics\n\n"
        f"• Exchange Unrealized PnL: {stats['exchange_unrealized_profit']:.2f}\n"
        f"• Computed Unrealized PnL: {stats['total_unrealized_pnl']:.2f}\n"
        f"• Total Realized PnL: {stats['total_realized_pnl']:.2f}\n"
        f"• Total Realized Profit: {stats['total_realized_profit']:.2f}\n"
        f"• Total Realized Loss: {stats['total_realized_loss']:.2f}"
    )


def _format_per_strategy_stats_text(stats: dict[str, Any]) -> str:
    lines = ["📊 Per Strategy Statistics\n"]
    for strategy, strat_stats in stats["per_strategy"].items():
        lines.append(
            f"• {strategy}:\n"
            f"    - Unrealized PnL: {strat_stats['unrealized_pnl']:.2f}\n"
            f"    - Realized PnL: {strat_stats['realized_pnl']:.2f}\n"
            f"    - Realized Profit: {strat_stats['realized_profit']:.2f}\n"
            f"    - Realized Loss: {strat_stats['realized_loss']:.2f}"
        )
    return "\n".join(lines)


def _format_per_symbol_stats_text(stats: dict[str, Any]) -> str:
    lines = ["📈 Per Symbol Statistics\n"]
    for symbol, sym_stats in stats["per_symbol"].items():
        lines.append(
            f"• {symbol}:\n"
            f"    - Unrealized PnL: {sym_stats['unrealized_pnl']:.2f}\n"
            f"    - Realized PnL: {sym_stats['realized_pnl']:.2f}\n"
            f"    - Realized Profit: {sym_stats['realized_profit']:.2f}\n"
            f"    - Realized Loss: {sym_stats['realized_loss']:.2f}"
        )
    return "\n".join(lines)


async def _deliver_main_stats(
    *,
    reply_photo,
    reply_text,
) -> None:
    try:
        stats = await get_portfolio_statistics()
    except RuntimeError:
        await reply_text("⚠️ Portfolio manager not available.")
        return

    chart_image = draw_pie_chart(
        {
            "Profit": stats["total_realized_profit"],
            "Loss": abs(stats["total_realized_loss"]),
        },
        title="Realized Profit/Loss Distribution",
    )
    if chart_image is not None:
        await reply_photo(chart_image, "📉 Realized Profit/Loss")
    else:
        await reply_text("📉 No realized PnL data yet — chart unavailable.")
    await reply_text(
        _format_main_stats_text(stats),
        reply_markup=get_statistics_keyboard(),
    )


async def _deliver_per_strategy_stats(
    *,
    reply_photo,
    reply_text,
) -> None:
    try:
        stats = await get_portfolio_statistics()
    except RuntimeError:
        await reply_text("⚠️ Portfolio manager not available.")
        return

    strategy_pnls = {
        strategy: strat_stats["realized_pnl"] + strat_stats["unrealized_pnl"]
        for strategy, strat_stats in stats["per_strategy"].items()
    }
    chart_image = draw_bar_chart(
        strategy_pnls,
        title="Total PnL per Strategy",
        xlabel="PnL",
        ylabel="Strategy",
    )
    if chart_image is not None:
        await reply_photo(chart_image, "📊 Per Strategy PnL")
    else:
        await reply_text("📊 No strategy PnL data yet — chart unavailable.")
    await reply_text(
        _format_per_strategy_stats_text(stats),
        reply_markup=get_statistics_keyboard(),
    )


async def _deliver_per_symbol_stats(
    *,
    reply_photo,
    reply_text,
) -> None:
    try:
        stats = await get_portfolio_statistics()
    except RuntimeError:
        await reply_text("⚠️ Portfolio manager not available.")
        return

    symbol_pnls = {
        symbol: sym_stats["realized_pnl"] + sym_stats["unrealized_pnl"]
        for symbol, sym_stats in stats["per_symbol"].items()
    }
    chart_image = draw_bar_chart(
        symbol_pnls,
        title="Total PnL per Symbol",
        xlabel="PnL",
        ylabel="Symbol",
    )
    if chart_image is not None:
        await reply_photo(chart_image, "📈 Per Symbol PnL")
    else:
        await reply_text("📈 No symbol PnL data yet — chart unavailable.")
    await reply_text(
        _format_per_symbol_stats_text(stats),
        reply_markup=get_statistics_keyboard(),
    )


def _stats_reply_adapters_from_message(message: Message):
    async def reply_photo(photo: Any, caption: str) -> None:
        await message.reply_photo(photo=photo, caption=caption)

    async def reply_text(text: str, reply_markup: Any = None) -> None:
        if reply_markup is None:
            await message.reply_text(text)
        else:
            await _safe_reply(message, text, reply_markup=reply_markup)

    return reply_photo, reply_text


def _stats_reply_adapters_from_callback(
    client: Client, callback_query: CallbackQuery
):
    chat_id = callback_query.message.chat.id

    async def reply_photo(photo: Any, caption: str) -> None:
        await client.send_photo(chat_id=chat_id, photo=photo, caption=caption)

    async def reply_text(text: str, reply_markup: Any = None) -> None:
        await _safe_edit_or_send(
            client, callback_query, text, reply_markup=reply_markup
        )

    return reply_photo, reply_text


async def handle_main_stats_button(client: Client, message: Message) -> None:
    """Legacy Main Statistics reply button (cached old keyboards)."""
    reply_photo, reply_text = _stats_reply_adapters_from_message(message)
    await _deliver_main_stats(reply_photo=reply_photo, reply_text=reply_text)


async def handler_per_strategy_stats_button(client: Client, message: Message) -> None:
    """Legacy Per Strategy Statistics reply button (cached old keyboards)."""
    reply_photo, reply_text = _stats_reply_adapters_from_message(message)
    await _deliver_per_strategy_stats(reply_photo=reply_photo, reply_text=reply_text)


async def handler_per_symbol_stats_button(client: Client, message: Message) -> None:
    """Legacy Per Symbol Statistics reply button (cached old keyboards)."""
    reply_photo, reply_text = _stats_reply_adapters_from_message(message)
    await _deliver_per_symbol_stats(reply_photo=reply_photo, reply_text=reply_text)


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

    # Route to appropriate handler
    if data.startswith("start_menu:"):
        await _handle_start_menu_callback(callback_query, data)
    elif data.startswith("start_level:"):
        await _handle_start_level_callback(callback_query, data)
    elif data.startswith("start:"):
        await _handle_start_strategy_callback(callback_query, data)
    elif data.startswith("pause_menu:"):
        # T-038 / ADR-014 D4: open the per-strategy pause submenu.
        await _handle_pause_menu_callback(callback_query, data)
    elif data.startswith("running_mode:"):
        await _handle_running_mode_callback(callback_query, data)
    elif data.startswith("pause_level:"):
        await _handle_running_mode_callback(callback_query, data)
    elif data.startswith("resume:"):
        # T-038 / ADR-014 D4: back to PauseLevel.NONE (full operation).
        await _handle_resume_callback(callback_query, data)
    elif data.startswith("pause_shutdown_confirm:"):
        # T-038 / ADR-014 D4: second tap on the "⏹ Shut" action.
        await _handle_pause_shutdown_confirm_callback(callback_query, data)
    elif data.startswith("pause_shutdown_cancel:"):
        # T-038 / ADR-014 D4: cancel the "⏹ Shut" confirm; restore
        # the submenu.
        await _handle_pause_shutdown_cancel_callback(callback_query, data)
    elif data.startswith("pause_shutdown:"):
        # T-038 / ADR-014 D4: first tap on "⏹ Shut"; swap in the
        # confirm/cancel keyboard.
        await _handle_pause_shutdown_callback(callback_query, data)
    elif data == "strategies_back" or data == "stat_status_back":
        await _handle_stat_status_back_callback(callback_query)
    elif data.startswith("pause:"):
        # Legacy ``pause:<name>`` callback (preserves muscle-memory
        # for the "/pause_strategy" slash command and any external
        # script that still issues the old callback).
        await _handle_pause_strategy_callback(callback_query, data)
    elif data == "noop":
        await callback_query.answer("No strategies available.")
    elif data == "get_positions_menu":
        await _handle_get_positions_callback(callback_query)
    elif data.startswith("pos_strategy:"):
        await _handle_positions_strategy_callback(client, callback_query, data)
    elif data == "pos_strategy_back":
        await _handle_positions_back_callback(callback_query)
    elif data.startswith("close_pos_confirm:"):
        await _handle_close_position_confirm_callback(callback_query, data)
    elif data.startswith("close_pos_cancel:"):
        await _handle_close_position_cancel_callback(callback_query, data)
    elif data.startswith("close_pos:"):
        await _handle_close_position_callback(callback_query, data)
    elif data.startswith("close_all_positions_confirm:"):
        await _handle_close_all_positions_confirm_callback(callback_query, data)
    elif data.startswith("close_all_positions_cancel:"):
        await _handle_close_all_positions_cancel_callback(client, callback_query, data)
    elif data.startswith("close_all_positions"):
        await _handle_close_all_positions_callback(callback_query, data)
    elif data.startswith("close_profitable_positions_confirm:"):
        await _handle_close_profitable_positions_confirm_callback(callback_query, data)
    elif data.startswith("close_profitable_positions_cancel:"):
        await _handle_close_profitable_positions_cancel_callback(
            client, callback_query, data
        )
    elif data.startswith("close_profitable_positions"):
        await _handle_close_profitable_positions_callback(callback_query, data)
    elif data == "invalidate_all_baskets":
        await _handle_invalidate_all_baskets_callback(callback_query)
    elif data == "invalidate_all_baskets_confirm":
        await _handle_invalidate_all_baskets_confirm_callback(callback_query)
    elif data == "invalidate_all_baskets_cancel":
        await _handle_invalidate_all_baskets_cancel_callback(callback_query)
    elif data == "baskets_status_refresh":
        await _handle_baskets_status_refresh_callback(callback_query)
    elif data.startswith("stat_status:"):
        # Status → Strategy drill-down — show per-strategy detail.
        await _handle_stat_status_detail_callback(client, callback_query, data)
    elif data == "strategies_status_refresh":
        await _handle_strategies_status_refresh_callback(callback_query)
    elif data == "strategies_baskets":
        await _handle_strategies_baskets_callback(callback_query)
    elif data == "services_status_refresh":
        await _handle_services_status_refresh_callback(client, callback_query)
    elif data.startswith("svc_status:"):
        await _handle_service_status_callback(client, callback_query, data)
    elif data.startswith("svc_start:"):
        await _handle_service_start_callback(client, callback_query, data)
    elif data.startswith("svc_stop:"):
        await _handle_service_stop_callback(client, callback_query, data)
    elif data == "jobs_status_refresh":
        await _handle_jobs_status_refresh_callback(client, callback_query)
    elif data == "stats_main":
        await _handle_stats_main_callback(client, callback_query)
    elif data == "stats_strategy":
        await _handle_stats_strategy_callback(client, callback_query)
    elif data == "stats_symbol":
        await _handle_stats_symbol_callback(client, callback_query)
    elif data.startswith("job_pause:"):
        await _handle_job_pause_callback(client, callback_query, data)
    elif data.startswith("job_resume:"):
        await _handle_job_resume_callback(client, callback_query, data)
    elif data.startswith("job_run:"):
        await _handle_job_run_callback(client, callback_query, data)
    else:
        await callback_query.answer("Unknown action")


async def _handle_close_position_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """First tap on a per-position close button; show confirmation."""
    position_id = data.split(":", 1)[1]
    position_crud = _get_position_crud()
    if position_crud is None:
        await callback_query.answer("Position manager not initialized.")
        return
    position = await position_crud.get_by_id(position_id)

    if position is None:
        await callback_query.answer("Position not found.")
        return

    await callback_query.answer()
    prompt = (
        f"Are you sure you want to close this position?\n\n"
        f"{format_position_concise(position)}"
    )
    try:
        await callback_query.edit_message_text(
            prompt,
            reply_markup=get_close_position_confirm_keyboard(position_id),
        )
    except Exception as e:
        logger.debug(f"edit_message_text noop on close position confirm: {e}")


async def _handle_close_position_confirm_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Second tap on a per-position close button; execute the close."""
    position_id = data.split(":", 1)[1]
    trading_service = _trading_service()
    position_crud = _get_position_crud()
    if trading_service is None or position_crud is None:
        await callback_query.answer("Manager not initialized.")
        return

    await callback_query.answer(f"Closing position {position_id[:8]}...")

    try:
        await trading_service.close_position(position_id)

        # Refresh — go back to strategy selection
        positions = await position_crud.get_all_active_positions()
        await _render_positions_strategy_list(callback_query, positions)
    except Exception as e:
        logger.error(f"Failed to close position '{position_id}': {e}")
        await callback_query.answer(
            f"⚠️ Failed to close position: {e}", show_alert=True
        )


async def _handle_close_position_cancel_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Cancel tap on a per-position close; return to strategy selection."""
    position_crud = _get_position_crud()
    if position_crud is None:
        await callback_query.answer("Position manager not initialized.")
        return
    await callback_query.answer("Cancelled position close.")
    positions = await position_crud.get_all_active_positions()
    await _render_positions_strategy_list(callback_query, positions)


async def _handle_close_all_positions_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """First tap on the bulk close-all button; show confirmation."""
    strategy_name = _parse_close_callback_strategy(data, "close_all_positions")
    position_crud = _get_position_crud()
    if position_crud is None:
        await callback_query.answer("Position manager not initialized.")
        return
    positions = await position_crud.get_all_active_positions()
    if not positions:
        await callback_query.answer("No positions to close.")
        return

    await callback_query.answer()
    count = len(positions)
    prompt = (
        f"Are you sure you want to close ALL {count} position(s)?\n\n"
        f"Tap Confirm to close every position across all strategies."
    )
    try:
        await callback_query.edit_message_text(
            prompt,
            reply_markup=get_close_all_confirm_keyboard(strategy_name),
        )
    except Exception as e:
        logger.debug(f"edit_message_text noop on close all confirm: {e}")


async def _handle_close_all_positions_confirm_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Second tap on close all; execute the close."""
    trading_service = _trading_service()
    if trading_service is None:
        await callback_query.answer("Trading service not initialized.")
        return

    await callback_query.answer("Closing all positions...")

    try:
        await trading_service.close_all_positions()

        await callback_query.edit_message_text(
            "✅ All positions have been closed.",
            reply_markup=get_strategy_status_keyboard(_strategy_states()),
        )
    except Exception as e:
        logger.error(f"Failed to close all positions: {e}")
        await callback_query.answer(
            f"⚠️ Failed to close all positions: {e}", show_alert=True
        )


async def _handle_close_all_positions_cancel_callback(
    client: Client, callback_query: CallbackQuery, data: str
) -> None:
    """Cancel tap on close all; restore the original positions view."""
    strategy_name = _parse_close_callback_strategy(data, "close_all_positions_cancel")
    position_crud = _get_position_crud()
    if position_crud is None:
        await callback_query.answer("Position manager not initialized.")
        return

    await callback_query.answer("Cancelled close all.")
    positions = await position_crud.get_all_active_positions()
    if strategy_name != "all":
        positions = [p for p in positions if p.strategy_type == strategy_name]
    if not positions:
        await _render_positions_strategy_list(callback_query, positions)
        return

    if strategy_name == "all":
        lines = ["📋 All Positions:", ""]
        lines.extend(format_position_concise(p) for p in positions)
    else:
        lines = [f"📊 {strategy_name} — {len(positions)} position(s):", ""]
        lines.extend(format_position_message(p) for p in positions)
    await _safe_edit_or_send(
        client,
        callback_query,
        "\n".join(lines),
        reply_markup=get_positions_keyboard(
            positions, show_back=True, strategy_name=strategy_name
        ),
    )


async def _handle_close_profitable_positions_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """First tap on the close-profitable button; show confirmation."""
    strategy_name = _parse_close_callback_strategy(data, "close_profitable_positions")
    position_crud = _get_position_crud()
    if position_crud is None:
        await callback_query.answer("Position manager not initialized.")
        return
    positions = await position_crud.get_all_active_positions()
    profitable = [p for p in positions if p.total_unrealized_pnl > 0]
    if not profitable:
        await callback_query.answer("No profitable positions to close.")
        return

    await callback_query.answer()
    count = len(profitable)
    total_pnl = sum(p.total_unrealized_pnl for p in profitable)
    prompt = (
        f"Are you sure you want to close {count} profitable position(s)?\n\n"
        f"Total unrealized PnL: {total_pnl:.4f}\n"
        f"Tap Confirm to close all profitable positions across all strategies."
    )
    try:
        await callback_query.edit_message_text(
            prompt,
            reply_markup=get_close_profitable_confirm_keyboard(strategy_name),
        )
    except Exception as e:
        logger.debug(f"edit_message_text noop on close profitable confirm: {e}")


async def _handle_close_profitable_positions_confirm_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Second tap on close profitable; execute the close."""
    trading_service = _trading_service()
    position_crud = _get_position_crud()
    if trading_service is None or position_crud is None:
        await callback_query.answer("Manager not initialized.")
        return

    await callback_query.answer("Closing profitable positions...")

    try:
        count = await trading_service.close_profitable_positions()

        if count == 0:
            await callback_query.answer("No profitable positions to close.")
            return

        # Refresh — go back to strategy selection
        positions = await position_crud.get_all_active_positions()
        await _render_positions_strategy_list(callback_query, positions)
    except Exception as e:
        logger.error(f"Failed to close profitable positions: {e}")
        await callback_query.answer(
            f"⚠️ Failed to close profitable positions: {e}", show_alert=True
        )


async def _handle_close_profitable_positions_cancel_callback(
    client: Client, callback_query: CallbackQuery, data: str
) -> None:
    """Cancel tap on close profitable; restore the original positions view."""
    strategy_name = _parse_close_callback_strategy(
        data, "close_profitable_positions_cancel"
    )
    position_crud = _get_position_crud()
    if position_crud is None:
        await callback_query.answer("Position manager not initialized.")
        return

    await callback_query.answer("Cancelled close profitable.")
    positions = await position_crud.get_all_active_positions()
    if strategy_name != "all":
        positions = [p for p in positions if p.strategy_type == strategy_name]
    if not positions:
        await _render_positions_strategy_list(callback_query, positions)
        return

    if strategy_name == "all":
        lines = ["📋 All Positions:", ""]
        lines.extend(format_position_concise(p) for p in positions)
    else:
        lines = [f"📊 {strategy_name} — {len(positions)} position(s):", ""]
        lines.extend(format_position_message(p) for p in positions)
    await _safe_edit_or_send(
        client,
        callback_query,
        "\n".join(lines),
        reply_markup=get_positions_keyboard(
            positions, show_back=True, strategy_name=strategy_name
        ),
    )


async def _handle_get_positions_callback(callback_query: CallbackQuery) -> None:
    """Refresh — re-render the strategy-selection submenu."""
    positions = await _get_position_crud().get_all_active_positions()

    await callback_query.answer()

    if not positions:
        try:
            await callback_query.edit_message_text(
                "No active positions.",
                reply_markup=get_strategy_status_keyboard(_strategy_states()),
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
                reply_markup=get_strategy_status_keyboard(_strategy_states()),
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
    positions = await _get_position_crud().get_all_active_positions()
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
            reply_markup=get_positions_keyboard(
                positions, show_back=True, strategy_name=strategy
            ),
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
            reply_markup=get_positions_keyboard(
                filtered, show_back=True, strategy_name=strategy
            ),
        )


async def _handle_positions_back_callback(callback_query: CallbackQuery) -> None:
    """Go back to the strategy-selection view."""
    positions = await _get_position_crud().get_all_active_positions()
    await callback_query.answer()
    await _render_positions_strategy_list(callback_query, positions)


async def _handle_start_menu_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Open the per-strategy start-mode submenu.

    Callback format: ``start_menu:<strategy>``. Replaces the message
    with a short instruction and the start submenu keyboard.
    """
    strategy_name = _parse_strategy_from_callback(data, "start_menu")
    if strategy_name is None:
        await callback_query.answer("Invalid strategy.")
        return

    await callback_query.answer()
    text = (
        f"▶️ Start `{strategy_name}`\n\n"
        f"Choose how the strategy should run after the consumer "
        f"comes up:"
    )
    try:
        await callback_query.edit_message_text(
            text,
            reply_markup=get_strategy_start_submenu(strategy_name),
        )
    except Exception as e:
        logger.debug(f"edit_message_text noop on start menu: {e}")


async def _handle_start_level_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Start a strategy in the chosen mode (full or exit-only)."""
    parsed = _parse_start_level_callback(data)
    if parsed is None:
        await callback_query.answer("Invalid start-mode data.")
        return
    strategy_name, mode = parsed

    if mode in ("none", RUNNING_MODE_FULL):
        normalized_mode = RUNNING_MODE_FULL
    elif mode in ("entries", RUNNING_MODE_EXIT_ONLY, "exit_only"):
        normalized_mode = RUNNING_MODE_EXIT_ONLY
    else:
        await callback_query.answer(f"Unknown start mode: {mode}")
        return

    mode_label = (
        "entries + exits"
        if normalized_mode == RUNNING_MODE_FULL
        else "exit only"
    )
    await callback_query.answer(f"Starting {strategy_name} ({mode_label})...")

    try:
        started = await _start_strategy(strategy_name)
        if not started:
            await callback_query.edit_message_text(
                f"⚠️ Strategy '{strategy_name}' not found.",
                reply_markup=get_strategy_status_keyboard(_strategy_states()),
            )
            return
        if normalized_mode == RUNNING_MODE_EXIT_ONLY:
            _set_running_mode(strategy_name, RUNNING_MODE_EXIT_ONLY)
        status_label = (
            "started (full operation)"
            if normalized_mode == RUNNING_MODE_FULL
            else f"started ({running_mode_label(normalized_mode)})"
        )
        await callback_query.edit_message_text(
            f"✅ Strategy '{strategy_name}' {status_label}.",
            reply_markup=get_strategy_status_keyboard(_strategy_states()),
        )
    except Exception as e:
        logger.error(f"Failed to start strategy '{strategy_name}': {e}")
        await callback_query.edit_message_text(
            f"⚠️ Failed to start '{strategy_name}': {e}",
            reply_markup=get_strategy_status_keyboard(_strategy_states()),
        )


async def _handle_start_strategy_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Handle callback to start a single strategy."""
    name = data.split(":", 1)[1]
    await callback_query.answer(f"Starting {name}...")

    try:
        started = await _start_strategy(name)
        if not started:
            await callback_query.edit_message_text(
                f"⚠️ Strategy '{name}' not found.",
                reply_markup=get_strategy_status_keyboard(_strategy_states()),
            )
            return
        await callback_query.edit_message_text(
            f"✅ Strategy '{name}' started.",
            reply_markup=get_strategy_status_keyboard(_strategy_states()),
        )
    except Exception as e:
        logger.error(f"Failed to start strategy '{name}': {e}")
        await callback_query.edit_message_text(
            f"⚠️ Failed to start '{name}': {e}",
            reply_markup=get_strategy_status_keyboard(_strategy_states()),
        )


async def _handle_pause_strategy_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Handle callback to pause a single strategy."""
    name = data.split(":", 1)[1]
    await callback_query.answer(f"Pausing {name}...")

    try:
        paused = await _pause_strategy(name)
        if not paused:
            await callback_query.edit_message_text(
                f"⚠️ Strategy '{name}' not found.",
                reply_markup=get_strategy_status_keyboard(_strategy_states()),
            )
            return
        await callback_query.edit_message_text(
            f"🛑 Strategy '{name}' paused.",
            reply_markup=get_strategy_status_keyboard(_strategy_states()),
        )
    except Exception as e:
        logger.error(f"Failed to pause strategy '{name}': {e}")
        await callback_query.edit_message_text(
            f"⚠️ Failed to pause '{name}': {e}",
            reply_markup=get_strategy_status_keyboard(_strategy_states()),
        )


# ============================================================================
# T-038 / ADR-014 D4: pause submenu + level + resume + shut callbacks
# ============================================================================


def _parse_strategy_from_callback(data: str, prefix: str) -> Optional[str]:
    """Parse the strategy name out of a ``<prefix>:<strategy>``
    callback string. Returns ``None`` on format mismatch.

    The strategy name may contain alphanumerics + ``_`` (matches
    ``BasketStrategy`` / ``TrendStrategy`` naming).
    """
    if not data.startswith(prefix + ":"):
        return None
    rest = data[len(prefix) + 1 :]
    if not rest:
        return None
    return rest


def _parse_start_level_callback(
    data: str,
) -> Optional[tuple[str, str]]:
    """Parse ``start_level:<strategy>:<level>`` callback data into a
    ``(strategy_name, level)`` tuple. Returns ``None`` on format
    mismatch.
    """
    parts = data.split(":")
    if len(parts) != 3:
        return None
    prefix, name, level = parts
    if prefix != "start_level" or not name or not level:
        return None
    return (name, level)


def _parse_running_mode_callback(
    data: str,
) -> Optional[tuple[str, str]]:
    """Parse ``running_mode:<strategy>:<mode>`` or legacy pause callback."""
    parts = data.split(":")
    if len(parts) != 3:
        return None
    prefix, name, mode = parts
    if prefix not in ("running_mode", "pause_level") or not name or not mode:
        return None
    if mode == "none":
        mode = RUNNING_MODE_FULL
    elif mode == "entries":
        mode = RUNNING_MODE_EXIT_ONLY
    elif mode == "entries_and_exits":
        mode = RUNNING_MODE_EXIT_ONLY
    return (name, mode)


def _parse_close_callback_strategy(data: str, prefix: str) -> str:
    """Parse the strategy/view name from a bulk close callback.

    Callbacks use the form ``<prefix>:<strategy_name>``. When the
    data is exactly the prefix (legacy callers that omit the view)
    or the suffix is empty, returns ``"all"`` as the default view.
    """
    if data == prefix:
        return "all"
    if not data.startswith(prefix + ":"):
        return "all"
    rest = data[len(prefix) + 1 :]
    return rest or "all"


async def _edit_message_with_strategies_keyboard(
    callback_query: CallbackQuery, text: str
) -> None:
    """Edit the callback message to ``text`` + the live strategies
    keyboard. Centralizes the "edit + show strategies" pattern for
    the T-038 callbacks.
    """
    try:
        await callback_query.edit_message_text(
            text,
            reply_markup=get_strategy_status_keyboard(_strategy_states()),
        )
    except Exception as e:
        # Telegram rejects repeated edits with the same markup. This
        # is benign (the operator just retapped).
        logger.debug(f"edit_message_text noop: {e}")


async def _handle_pause_menu_callback(
    callback_query: CallbackQuery, data: str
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
    current_mode = _read_running_mode(strategy_name)
    text = (
        f"⏸ Running mode for `{strategy_name}`\n\n"
        f"Choose whether the strategy may open new positions."
    )
    try:
        await callback_query.edit_message_text(
            text,
            reply_markup=get_strategy_pause_submenu(strategy_name, current_mode),
        )
    except Exception as e:
        logger.debug(f"edit_message_text noop on pause menu: {e}")


async def _handle_running_mode_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Apply a running mode via the registry strategy helpers."""
    parsed = _parse_running_mode_callback(data)
    if parsed is None:
        await callback_query.answer("Invalid running-mode data.")
        return
    strategy_name, mode = parsed

    if mode not in (RUNNING_MODE_FULL, RUNNING_MODE_EXIT_ONLY):
        await callback_query.answer(f"Unknown running mode: {mode}")
        return

    await callback_query.answer(
        f"Setting {strategy_name} → {running_mode_label(mode)}"
    )
    try:
        if not _set_running_mode(strategy_name, mode):
            await _edit_message_with_strategies_keyboard(
                callback_query,
                f"⚠️ Strategy `{strategy_name}` not found.",
            )
            return
        await _edit_message_with_strategies_keyboard(
            callback_query,
            f"✅ `{strategy_name}` → {running_mode_label(mode)}",
        )
    except Exception as e:
        logger.error(f"Failed to set running mode on '{strategy_name}': {e}")
        await _edit_message_with_strategies_keyboard(
            callback_query,
            f"⚠️ Failed to set mode on `{strategy_name}`: {e}",
        )


async def _handle_resume_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Back to full operation."""
    strategy_name = _parse_strategy_from_callback(data, "resume")
    if strategy_name is None:
        await callback_query.answer("Invalid strategy.")
        return

    await callback_query.answer(f"Resuming {strategy_name}...")
    try:
        if not _set_running_mode(strategy_name, RUNNING_MODE_FULL):
            await _edit_message_with_strategies_keyboard(
                callback_query,
                f"⚠️ Strategy `{strategy_name}` not found.",
            )
            return
        await _edit_message_with_strategies_keyboard(
            callback_query,
            f"▶️ `{strategy_name}` resumed to full operation.",
        )
    except Exception as e:
        logger.error(f"Failed to resume '{strategy_name}': {e}")
        await _edit_message_with_strategies_keyboard(
            callback_query,
            f"⚠️ Failed to resume `{strategy_name}`: {e}",
        )


async def _handle_pause_shutdown_callback(
    callback_query: CallbackQuery, data: str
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
    callback_query: CallbackQuery, data: str
) -> None:
    """Second tap on "⏹ Shut" — fully stop the strategy.

    Goes through :func:`_pause_strategy` (the existing full-stop
    path). Mirrors ``_handle_invalidate_confirm_callback`` in shape
    (two-tap, then edit the message with the live strategies keyboard).
    """
    strategy_name = _parse_strategy_from_callback(data, "pause_shutdown_confirm")
    if strategy_name is None:
        await callback_query.answer("Invalid strategy.")
        return

    await callback_query.answer(f"Shutting {strategy_name}...")
    try:
        paused = await _pause_strategy(strategy_name)
        if not paused:
            await _edit_message_with_strategies_keyboard(
                callback_query,
                f"⚠️ Strategy `{strategy_name}` not found.",
            )
            return
        await _edit_message_with_strategies_keyboard(
            callback_query,
            f"⏹ `{strategy_name}` is now fully shut. "
            f"Use Start to bring it back to full operation.",
        )
    except Exception as e:
        logger.error(f"Failed to shut '{strategy_name}': {e}")
        await _edit_message_with_strategies_keyboard(
            callback_query,
            f"⚠️ Failed to shut `{strategy_name}`: {e}",
        )


async def _handle_pause_shutdown_cancel_callback(
    callback_query: CallbackQuery, data: str
) -> None:
    """Cancel tap on the "⏹ Shut" confirm; restore the submenu.

    Callback format: ``pause_shutdown_cancel:<strategy>``.
    """
    strategy_name = _parse_strategy_from_callback(data, "pause_shutdown_cancel")
    if strategy_name is None:
        await callback_query.answer("Invalid strategy.")
        return

    await callback_query.answer(f"Cancelled shut of {strategy_name}")
    current_mode = _read_running_mode(strategy_name)
    try:
        await callback_query.edit_message_reply_markup(
            get_strategy_pause_submenu(strategy_name, current_mode)
        )
    except Exception as e:
        logger.debug(f"edit_message_reply_markup noop on shut cancel: {e}")


async def _handle_stat_status_detail_callback(
    client: Client, callback_query: CallbackQuery, data: str
) -> None:
    """Show per-strategy status detail (Strategies drill-down)."""
    name = data.split(":", 1)[1]
    strategy = _strategy(name)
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
    callback_query: CallbackQuery,
) -> None:
    """Go back to the strategy status list with controls."""
    await callback_query.answer()
    if not _iter_registry_strategies():
        await callback_query.edit_message_text("No strategies available.")
        return
    await _render_strategy_status(None, callback_query)


async def _handle_strategies_status_refresh_callback(
    callback_query: CallbackQuery,
) -> None:
    """Refresh the Strategies view from live registry state."""
    await callback_query.answer("Refreshed.")
    if not _iter_registry_strategies():
        await callback_query.edit_message_text("No strategies available.")
        return
    await _render_strategy_status(None, callback_query)


async def _handle_invalidate_all_baskets_callback(
    callback_query: CallbackQuery,
) -> None:
    """First tap on invalidate-all; show the two-tap confirm keyboard."""
    grouped = _collect_active_baskets_by_strategy()
    if not grouped:
        await callback_query.answer("No active baskets to invalidate.")
        return

    total = sum(len(baskets) for baskets in grouped.values())
    await callback_query.answer()
    prompt = (
        "Invalidate all active baskets across every basket strategy?\n\n"
        f"This will soft-expire {total} basket(s). "
        "Existing positions stay open for exit only."
    )
    try:
        await callback_query.edit_message_text(
            prompt,
            reply_markup=get_invalidate_all_baskets_confirm_keyboard(),
        )
    except Exception as e:
        logger.debug(f"edit_message_text noop on invalidate-all confirm: {e}")


async def _handle_invalidate_all_baskets_confirm_callback(
    callback_query: CallbackQuery,
) -> None:
    """Second tap on invalidate-all; publish ``baskets:invalidate`` per strategy."""
    grouped = _collect_active_baskets_by_strategy()
    if not grouped:
        await callback_query.answer("No active baskets to invalidate.")
        return

    if _get_registered_service("event_bus") is None:
        await callback_query.answer("Publisher not initialized.", show_alert=True)
        return

    total = 0
    for strategy_name, baskets in grouped.items():
        await _publish_baskets_invalidate(strategy_name, baskets)
        total += len(baskets)

    await callback_query.answer(f"Invalidated {total} basket(s).")
    try:
        await callback_query.edit_message_text(
            f"🚫 Invalidated {total} active basket(s) across "
            f"{len(grouped)} basket strateg{'y' if len(grouped) == 1 else 'ies'}.\n\n"
            "New entries are blocked; open positions continue to exit.",
            reply_markup=get_baskets_status_keyboard(has_active_baskets=False),
        )
    except Exception as e:
        logger.debug(f"edit_message_text noop on invalidate-all done: {e}")


async def _handle_invalidate_all_baskets_cancel_callback(
    callback_query: CallbackQuery,
) -> None:
    """Cancel tap on invalidate-all; restore the basket status view."""
    await callback_query.answer("Cancelled.")
    try:
        await _render_baskets_status(callback_query)
    except Exception as e:
        logger.debug(f"edit_message_text noop on invalidate-all cancel: {e}")


async def _handle_baskets_status_refresh_callback(
    callback_query: CallbackQuery,
) -> None:
    """Refresh the Strategies → Baskets view from live strategy state."""
    await callback_query.answer("Refreshed.")
    try:
        await _render_baskets_status(callback_query)
    except Exception as e:
        logger.debug(f"edit_message_text noop on baskets refresh: {e}")


async def _handle_strategies_baskets_callback(
    callback_query: CallbackQuery,
) -> None:
    """Strategies footer → Baskets drill-down."""
    await callback_query.answer()
    try:
        await _render_baskets_status(callback_query)
    except Exception as e:
        logger.debug(f"edit_message_text noop on strategies baskets: {e}")


async def _handle_services_status_refresh_callback(
    client: Client, callback_query: CallbackQuery
) -> None:
    await callback_query.answer("Refreshed.")
    try:
        await _render_services_status(client, callback_query)
    except Exception as e:
        logger.debug(f"edit_message_text noop on services refresh: {e}")


async def _handle_service_status_callback(
    client: Client, callback_query: CallbackQuery, data: str
) -> None:
    """Per-service Status drill-down from the Services inline keyboard."""
    service_id = data[len("svc_status:") :]
    text = _format_service_detail_text(service_id)
    if text is None:
        await callback_query.answer(
            f"Service '{service_id}' not available.", show_alert=True
        )
        return
    await callback_query.answer()
    await _safe_edit_or_send(
        client,
        callback_query,
        text,
        reply_markup=get_services_detail_back_keyboard(),
    )


async def _handle_service_start_callback(
    client: Client, callback_query: CallbackQuery, data: str
) -> None:
    service_id = data[len("svc_start:") :]
    registry = get_service_registry()
    if registry is None:
        await callback_query.answer("Service registry not available.", show_alert=True)
        return
    try:
        await registry.start(service_id)
        await callback_query.answer(f"Started {service_id}.")
    except Exception as exc:
        logger.exception("Failed to start service {}", service_id)
        await callback_query.answer(f"Failed to start: {exc}", show_alert=True)
        return
    try:
        await _render_services_status(client, callback_query)
    except Exception as e:
        logger.debug(f"edit_message_text noop on service start: {e}")


async def _handle_service_stop_callback(
    client: Client, callback_query: CallbackQuery, data: str
) -> None:
    service_id = data[len("svc_stop:") :]
    registry = get_service_registry()
    if registry is None:
        await callback_query.answer("Service registry not available.", show_alert=True)
        return
    try:
        await registry.stop(service_id)
        await callback_query.answer(f"Stopped {service_id}.")
    except Exception as exc:
        logger.exception("Failed to stop service {}", service_id)
        await callback_query.answer(f"Failed to stop: {exc}", show_alert=True)
        return
    try:
        await _render_services_status(client, callback_query)
    except Exception as e:
        logger.debug(f"edit_message_text noop on service stop: {e}")


async def _handle_jobs_status_refresh_callback(
    client: Client, callback_query: CallbackQuery
) -> None:
    await callback_query.answer("Refreshed.")
    try:
        await _render_jobs_status(client, callback_query)
    except Exception as e:
        logger.debug(f"edit_message_text noop on jobs refresh: {e}")


async def _handle_stats_main_callback(
    client: Client, callback_query: CallbackQuery
) -> None:
    await callback_query.answer()
    reply_photo, reply_text = _stats_reply_adapters_from_callback(
        client, callback_query
    )
    await _deliver_main_stats(reply_photo=reply_photo, reply_text=reply_text)


async def _handle_stats_strategy_callback(
    client: Client, callback_query: CallbackQuery
) -> None:
    await callback_query.answer()
    reply_photo, reply_text = _stats_reply_adapters_from_callback(
        client, callback_query
    )
    await _deliver_per_strategy_stats(
        reply_photo=reply_photo, reply_text=reply_text
    )


async def _handle_stats_symbol_callback(
    client: Client, callback_query: CallbackQuery
) -> None:
    await callback_query.answer()
    reply_photo, reply_text = _stats_reply_adapters_from_callback(
        client, callback_query
    )
    await _deliver_per_symbol_stats(reply_photo=reply_photo, reply_text=reply_text)


async def _handle_job_pause_callback(
    client: Client, callback_query: CallbackQuery, data: str
) -> None:
    job_id = data[len("job_pause:") :]
    scheduler = _scheduler()
    if scheduler is None:
        await callback_query.answer("Scheduler not available.", show_alert=True)
        return
    job = _job_by_id(scheduler, job_id)
    if isinstance(job, JobStrategy):
        # Keep arming + schedule in sync (Strategies Shut equivalent).
        job.stop_listening()
    else:
        scheduler.pause_job(job_id)
    await callback_query.answer(f"Paused {job_id}.")
    try:
        await _render_jobs_status(client, callback_query)
    except Exception as e:
        logger.debug(f"edit_message_text noop on job pause: {e}")


async def _handle_job_resume_callback(
    client: Client, callback_query: CallbackQuery, data: str
) -> None:
    job_id = data[len("job_resume:") :]
    scheduler = _scheduler()
    if scheduler is None:
        await callback_query.answer("Scheduler not available.", show_alert=True)
        return
    job = _job_by_id(scheduler, job_id)
    if isinstance(job, JobStrategy):
        # Keep arming + schedule in sync (Strategies Start equivalent).
        job.start_listening()
    else:
        scheduler.resume_job(job_id)
    await callback_query.answer(f"Resumed {job_id}.")
    try:
        await _render_jobs_status(client, callback_query)
    except Exception as e:
        logger.debug(f"edit_message_text noop on job resume: {e}")


async def _handle_job_run_callback(
    client: Client, callback_query: CallbackQuery, data: str
) -> None:
    job_id = data[len("job_run:") :]
    scheduler = _scheduler()
    if scheduler is None:
        await callback_query.answer("Scheduler not available.", show_alert=True)
        return
    job = next((j for j in scheduler.jobs if j.job_id == job_id), None)
    if job is not None and job.is_paused:
        await callback_query.answer("Job is paused; resume first.", show_alert=True)
        return
    try:
        scheduler.run_job_now(job_id)
        await callback_query.answer(f"Triggered {job_id}.")
    except KeyError:
        await callback_query.answer(f"Unknown job: {job_id}", show_alert=True)
        return
    except Exception as exc:
        logger.exception("Failed to run job {}", job_id)
        await callback_query.answer(f"Failed to run: {exc}", show_alert=True)
        return
    try:
        await _render_jobs_status(client, callback_query)
    except Exception as e:
        logger.debug(f"edit_message_text noop on job run: {e}")
