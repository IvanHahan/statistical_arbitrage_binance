"""Portfolio statistics as a long-lived :class:`Service`."""

from __future__ import annotations

from typing import Any, cast

from src.infra.exchange.binance_client import BinanceClient
from src.services.position_manager_service import PositionManagerService
from src.services.registry import get_service_registry
from src.services.service import Service

SERVICE_ID = "portfolio"


class PortfolioManagerService(Service):
    """Aggregates PnL statistics per strategy and symbol."""

    def __init__(
        self,
        client: BinanceClient,
        position_manager: PositionManagerService,
    ) -> None:
        Service.__init__(self, service_id=SERVICE_ID, name="Portfolio")
        self.depends_on(position_manager)
        self.client = client
        self.position_manager = position_manager

    async def on_start(self) -> None:
        self._mark_running()

    async def on_stop(self) -> None:
        return

    async def get_statistics(self) -> dict[str, Any]:
        """Calculate portfolio statistics including per-strategy breakdowns."""
        account_info = await self.client.account_info()
        open_positions = await self.position_manager.get_all_active_positions()
        closed_positions = await self.position_manager.get_all_closed_positions()
        strategies = await self.position_manager.get_strategies()
        symbols = await self.position_manager.get_traded_symbols()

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


def get_portfolio_manager() -> PortfolioManagerService | None:
    """Return the registered portfolio manager service, if any."""
    registry = get_service_registry()
    if registry is None or SERVICE_ID not in registry:
        return None
    return cast(PortfolioManagerService, registry.get(SERVICE_ID))


__all__ = ["SERVICE_ID", "PortfolioManagerService", "get_portfolio_manager"]
