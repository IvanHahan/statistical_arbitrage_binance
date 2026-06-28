from typing import Any

from src.infra.exchange.binance_client import BinanceClient
from src.position_manager import BasePositionManager, get_position_manager


class PortfolioManager:

    def __init__(
        self, client: BinanceClient, position_manager: BasePositionManager
    ) -> None:
        self.client = client
        self.position_manager = position_manager

    async def get_statistics(self) -> dict:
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

        # Aggregate overall stats
        for position in open_positions:
            stats["total_unrealized_pnl"] += position.total_unrealized_pnl
        for position in closed_positions:
            stats["total_realized_pnl"] += position.total_realized_pnl
            if position.total_realized_pnl > 0:
                stats["total_realized_profit"] += position.total_realized_pnl
            else:
                stats["total_realized_loss"] += position.total_realized_pnl

        # Per-strategy stats
        for strategy in strategies:
            strat_stats = {
                "unrealized_pnl": 0.0,
                "realized_pnl": 0.0,
                "realized_profit": 0.0,
                "realized_loss": 0.0,
            }
            # Open positions for unrealized PnL
            for position in open_positions:
                if position.strategy_type == strategy:
                    strat_stats["unrealized_pnl"] += position.total_unrealized_pnl
            # Closed positions for realized PnL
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
            # Open positions for unrealized PnL
            for position in open_positions:
                has_symbol = False
                for leg in position.legs:
                    if leg.symbol == symbol:
                        has_symbol = True
                if has_symbol:
                    sym_stats["unrealized_pnl"] += position.total_unrealized_pnl
            # Closed positions for realized PnL
            for position in closed_positions:
                has_symbol = False
                for leg in position.legs:
                    if leg.symbol == symbol:
                        has_symbol = True
                if has_symbol:
                    sym_stats["realized_pnl"] += position.total_realized_pnl
                    if position.total_realized_pnl > 0:
                        sym_stats["realized_profit"] += position.total_realized_pnl
                    else:
                        sym_stats["realized_loss"] += position.total_realized_pnl
            stats["per_symbol"][symbol] = sym_stats

        return stats


_portfolio_manager_instance: PortfolioManager | None = None


def get_portfolio_manager() -> PortfolioManager | None:
    """Get the singleton instance of PortfolioManager."""
    return _portfolio_manager_instance


def init_portfolio_manager(
    client: BinanceClient, position_manager: BasePositionManager | None
) -> PortfolioManager:
    """Initialize the singleton instance of PortfolioManager."""
    global _portfolio_manager_instance
    if _portfolio_manager_instance is None:
        _portfolio_manager_instance = PortfolioManager(
            client, position_manager or get_position_manager()
        )
    return _portfolio_manager_instance
