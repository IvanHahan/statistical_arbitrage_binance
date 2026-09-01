"""Portfolio statistics helpers.

Replaces the previous ``PortfolioManagerService`` long-lived service with
a stateless async function.  Dependencies are injected once at startup via
:func:`configure_portfolio` and read from module-level state, keeping the
Telegram bot handlers (the main fan-out) from having to carry the
exchange client + position CRUD through every callback.
"""

from __future__ import annotations

from typing import Any

from src.data_operations.positions import PositionCRUD
from src.infra.exchange.base import BaseExchangeClient
from src.infra.exchange.binance_client import BinanceClient

_client: BaseExchangeClient | None = None
_position_crud: PositionCRUD | None = None


def configure_portfolio(client: BaseExchangeClient, position_crud: PositionCRUD) -> None:
    """Store the portfolio statistics dependencies at startup.

    This is the single write point for the module-level state.  It is
    intentionally a plain function, not a service lifecycle method, so
    that portfolio statistics can remain a function rather than a
    long-lived service object.
    """
    global _client, _position_crud
    _client = client
    _position_crud = position_crud


async def get_portfolio_statistics() -> dict[str, Any]:
    """Calculate portfolio statistics including per-strategy/symbol breakdowns.

    Raises:
        RuntimeError: if :func:`configure_portfolio` has not been called.
    """
    if _client is None or _position_crud is None:
        raise RuntimeError("Portfolio statistics not configured")

    account_info = await _client.account_info()
    open_positions = await _position_crud.get_all_active_positions()
    closed_positions = await _position_crud.get_all_closed_positions()
    strategies = await _position_crud.get_strategies()
    symbols = await _position_crud.get_traded_symbols()

    stats: dict[str, Any] = {
        "exchange_unrealized_profit": account_info.total_unrealized_profit,
        "total_unrealized_pnl": 0.0,
        "total_realized_pnl": 0.0,
        "total_realized_profit": 0.0,
        "total_realized_loss": 0.0,
        "per_strategy": {},
        "per_symbol": {},
    }

    for position in open_positions:
        stats["total_unrealized_pnl"] += position.total_unrealized_pnl
    for position in closed_positions:
        stats["total_realized_pnl"] += position.total_realized_pnl
        if position.total_realized_pnl > 0:
            stats["total_realized_profit"] += position.total_realized_pnl
        else:
            stats["total_realized_loss"] += position.total_realized_pnl

    for strategy in strategies:
        strat_stats = {
            "unrealized_pnl": 0.0,
            "realized_pnl": 0.0,
            "realized_profit": 0.0,
            "realized_loss": 0.0,
        }
        for position in open_positions:
            if position.strategy_type == strategy:
                strat_stats["unrealized_pnl"] += position.total_unrealized_pnl
        for position in closed_positions:
            if position.strategy_type == strategy:
                strat_stats["realized_pnl"] += position.total_realized_pnl
                if position.total_realized_pnl > 0:
                    strat_stats["realized_profit"] += position.total_realized_pnl
                else:
                    strat_stats["realized_loss"] += position.total_realized_pnl
        stats["per_strategy"][strategy] = strat_stats

    for symbol in symbols:
        sym_stats = {
            "unrealized_pnl": 0.0,
            "realized_pnl": 0.0,
            "realized_profit": 0.0,
            "realized_loss": 0.0,
        }
        for position in open_positions:
            if any(leg.symbol == symbol for leg in position.legs):
                sym_stats["unrealized_pnl"] += position.total_unrealized_pnl
        for position in closed_positions:
            if any(leg.symbol == symbol for leg in position.legs):
                sym_stats["realized_pnl"] += position.total_realized_pnl
                if position.total_realized_pnl > 0:
                    sym_stats["realized_profit"] += position.total_realized_pnl
                else:
                    sym_stats["realized_loss"] += position.total_realized_pnl
        stats["per_symbol"][symbol] = sym_stats

    return stats


__all__ = ["configure_portfolio", "get_portfolio_statistics"]
