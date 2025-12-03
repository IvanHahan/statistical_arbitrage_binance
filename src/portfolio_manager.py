import io

import matplotlib.pyplot as plt
from PIL import Image

from src.infra.exchange.binance_client import BinanceClient
from src.position_manager import BasePositionManager, get_position_manager


class PortfolioManager:

    def __init__(
        self, client: BinanceClient, position_manager: BasePositionManager
    ) -> None:
        self.client = client
        self.position_manager = position_manager

    def get_exchange_unrealized_pnl(self) -> float:
        """Calculate the total unrealized PnL across all open positions."""
        account_info = self.client.account_info()

        return account_info.total_unrealized_profit

    def get_balance(self) -> float:
        """Fetch the current account balance from the exchange."""
        account_info = self.client.get_account_info()
        return account_info.total_balance

    def get_computed_unrealized_pnl(self) -> float:
        """Calculate the total unrealized PnL from the position manager."""
        total_unrealized_pnl = 0.0
        # Fetch all open positions from the position manager
        open_positions = self.position_manager.get_all_active_positions()

        for position in open_positions:
            total_unrealized_pnl += position.total_unrealized_pnl

        return total_unrealized_pnl

    def get_total_realized_pnl(self) -> float:
        """Calculate the total realized PnL from the position manager."""
        total_realized_pnl = 0.0
        # Fetch all closed positions from the position manager
        closed_positions = self.position_manager.get_all_closed_positions()

        for position in closed_positions:
            total_realized_pnl += position.total_realized_pnl

        return total_realized_pnl

    def get_total_realized_pnl_with_strategy(self, strategy_type: str) -> float:
        """Calculate the total realized PnL for a specific strategy type."""
        total_realized_pnl = 0.0
        # Fetch closed positions for the given strategy type
        closed_positions = self.position_manager.get_closed_positions_with_strategy(
            strategy_type
        )

        for position in closed_positions:
            total_realized_pnl += position.total_realized_pnl

        return total_realized_pnl

    def get_total_realized_pnl_with_symbol(self, symbol: str) -> float:
        """Calculate the total realized PnL for a specific trading symbol."""
        total_realized_pnl = 0.0
        # Fetch closed positions for the given symbol
        closed_positions = self.position_manager.get_closed_positions_with_symbol(
            symbol
        )

        for position in closed_positions:
            total_realized_pnl += position.total_realized_pnl

        return total_realized_pnl

    def get_total_unrealized_pnl_with_symbol(self, symbol: str) -> float:
        """Calculate the total unrealized PnL for a specific trading symbol."""
        total_unrealized_pnl = 0.0
        # Fetch open positions for the given symbol
        open_positions = self.position_manager.get_active_positions_with_symbol(symbol)

        for position in open_positions:
            total_unrealized_pnl += position.total_unrealized_pnl

        return total_unrealized_pnl

    def get_total_unrealized_pnl_with_strategy(self, strategy_type: str) -> float:
        """Calculate the total unrealized PnL for a specific strategy type."""
        total_unrealized_pnl = 0.0
        # Fetch open positions for the given strategy type
        open_positions = self.position_manager.get_active_positions_with_strategy(
            strategy_type
        )

        for position in open_positions:
            total_unrealized_pnl += position.total_unrealized_pnl

        return total_unrealized_pnl

    def get_per_strategy_realized_pnl(self) -> dict:
        """Generate data for a bar chart showing realized PnL per strategy."""
        strategies = self.position_manager.get_strategies()
        pnl_data = {}

        for strategy in strategies:
            realized_pnl = self.get_total_realized_pnl_with_strategy(strategy)
            pnl_data[strategy] = realized_pnl

        return pnl_data

    def get_per_symbol_realized_pnl(self) -> dict:
        """Generate data for a bar chart showing realized PnL per symbol."""
        # This method assumes we have a way to get all symbols traded
        symbols = self.position_manager.get_traded_symbols()
        pnl_data = {}

        for symbol in symbols:
            realized_pnl = self.get_total_realized_pnl_with_symbol(symbol)
            pnl_data[symbol] = realized_pnl

        return pnl_data

    def get_per_strategy_unrealized_pnl(self) -> dict:
        """Generate data for a bar chart showing unrealized PnL per strategy."""
        strategies = self.position_manager.get_strategies()
        pnl_data = {}

        for strategy in strategies:
            total_unrealized_pnl = 0.0
            open_positions = self.position_manager.get_active_positions_with_strategy(
                strategy
            )

            for position in open_positions:
                total_unrealized_pnl += position.total_unrealized_pnl

            pnl_data[strategy] = total_unrealized_pnl

        return pnl_data

    def get_per_symbol_unrealized_pnl(self) -> dict:
        """Generate data for a bar chart showing unrealized PnL per symbol."""
        # This method assumes we have a way to get all symbols traded
        symbols = self.position_manager.get_traded_symbols()
        pnl_data = {}

        for symbol in symbols:
            total_unrealized_pnl = 0.0
            open_positions = self.position_manager.get_active_positions_with_symbol(
                symbol
            )

            for position in open_positions:
                total_unrealized_pnl += position.total_unrealized_pnl

            pnl_data[symbol] = total_unrealized_pnl

        return pnl_data

    def get_positive_vs_negative_realized_pnl(
        self, strategy_type: str | None = None
    ) -> dict:
        """Generate data for a pie chart showing positive vs negative realized PnL."""
        closed_positions = self.position_manager.get_all_closed_positions()
        positive_pnl = 0.0
        negative_pnl = 0.0

        for position in closed_positions:
            if strategy_type and position.strategy_type != strategy_type:
                continue
            if position.total_realized_pnl >= 0:
                positive_pnl += position.total_realized_pnl
            else:
                negative_pnl += abs(position.total_realized_pnl)

        return {
            "Positive PnL": positive_pnl,
            "Negative PnL": negative_pnl,
        }

    def get_positive_vs_negative_unrealized_pnl(
        self, strategy_type: str | None = None
    ) -> dict:
        """Generate data for a pie chart showing positive vs negative unrealized PnL."""
        open_positions = self.position_manager.get_all_active_positions()
        positive_pnl = 0.0
        negative_pnl = 0.0

        for position in open_positions:
            if strategy_type and position.strategy_type != strategy_type:
                continue
            if position.total_unrealized_pnl >= 0:
                positive_pnl += position.total_unrealized_pnl
            else:
                negative_pnl += abs(position.total_unrealized_pnl)

        return {
            "Positive PnL": positive_pnl,
            "Negative PnL": negative_pnl,
        }

    def draw_positive_vs_negative_realized_pnl_chart(
        self, strategy_type: str | None = None
    ) -> None:
        """Draw a pie chart for positive vs negative realized PnL."""
        data = self.get_positive_vs_negative_realized_pnl(strategy_type)
        return self.draw_pie_chart(
            data,
            title="Positive vs Negative Realized PnL",
        )

    def draw_positive_vs_negative_unrealized_pnl_chart(
        self, strategy_type: str | None = None
    ) -> None:
        """Draw a pie chart for positive vs negative unrealized PnL."""
        data = self.get_positive_vs_negative_unrealized_pnl(strategy_type)
        return self.draw_pie_chart(
            data,
            title="Positive vs Negative Unrealized PnL",
        )

    def draw_per_strategy_realized_pnl_chart(self) -> None:
        """Draw a bar chart for realized PnL per strategy."""
        data = self.get_per_strategy_realized_pnl()
        return self.draw_bar_chart(
            data,
            title="Realized PnL per Strategy",
            xlabel="Strategy",
            ylabel="Realized PnL",
        )

    def draw_per_symbol_realized_pnl_chart(self) -> None:
        """Draw a bar chart for realized PnL per symbol."""
        data = self.get_per_symbol_realized_pnl()
        return self.draw_bar_chart(
            data,
            title="Realized PnL per Symbol",
            xlabel="Symbol",
            ylabel="Realized PnL",
        )

    def draw_per_strategy_unrealized_pnl_chart(self) -> None:
        """Draw a bar chart for unrealized PnL per strategy."""
        data = self.get_per_strategy_unrealized_pnl()
        return self.draw_bar_chart(
            data,
            title="Unrealized PnL per Strategy",
            xlabel="Strategy",
            ylabel="Unrealized PnL",
        )

    def draw_per_symbol_unrealized_pnl_chart(self) -> None:
        """Draw a bar chart for unrealized PnL per symbol."""
        data = self.get_per_symbol_unrealized_pnl()
        return self.draw_bar_chart(
            data,
            title="Unrealized PnL per Symbol",
            xlabel="Symbol",
            ylabel="Unrealized PnL",
        )

    def draw_bar_chart(self, data: dict, title: str, xlabel: str, ylabel: str) -> None:
        """Draw a bar chart using the provided data."""

        labels = list(data.keys())
        values = list(data.values())

        plt.figure(figsize=(10, 6))
        plt.barh(labels, values, color="skyblue")
        plt.title(title)
        plt.xlabel(ylabel)
        plt.ylabel(xlabel)
        plt.tight_layout()

        buf = io.BytesIO()
        plt.savefig(buf, format="png")
        plt.close()
        buf.seek(0)
        image = Image.open(buf)
        return image

    def draw_pie_chart(self, data: dict, title: str) -> None:
        """Draw a pie chart using the provided data."""

        labels = list(data.keys())
        sizes = list(data.values())

        plt.figure(figsize=(8, 8))
        plt.pie(sizes, labels=labels, autopct="%1.1f%%", startangle=140)
        plt.title(title)
        plt.axis("equal")  # Equal aspect ratio ensures that pie is drawn as a circle.

        buf = io.BytesIO()
        plt.savefig(buf, format="png")
        plt.close()
        buf.seek(0)
        image = Image.open(buf)
        return image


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
