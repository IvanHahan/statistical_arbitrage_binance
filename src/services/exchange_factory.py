"""Exchange backend wiring for the composition root (ADR-019)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.execution import create_execution_engine
from src.execution.base import BaseExecutionEngine
from src.execution.ibkr import IBKRExecutionEngine
from src.infra.exchange import BinanceClient, BinanceWebSocketClient
from src.infra.exchange.base import BaseExchangeClient
from src.infra.exchange.ibkr_client import IBKRClient
from src.infra.exchange.ibkr_feed import IBKRMarketDataFeed
from src.services.market_data_feed import MarketDataFeed
from src.utils.config import Settings

if TYPE_CHECKING:
    pass


@dataclass(frozen=True)
class ExchangeResources:
    client: BaseExchangeClient
    feed: MarketDataFeed
    execution_engine: BaseExecutionEngine


def build_exchange_resources(settings: Settings) -> ExchangeResources:
    """Construct client, market feed, and execution engine for ``settings.exchange``."""
    if settings.exchange == "ibkr":
        ibkr_client = IBKRClient(settings.ibkr)
        ibkr_feed = IBKRMarketDataFeed(ibkr_client)
        ibkr_engine = IBKRExecutionEngine(client=ibkr_client, config=settings.execution)
        return ExchangeResources(
            client=ibkr_client, feed=ibkr_feed, execution_engine=ibkr_engine
        )

    binance_client = BinanceClient(settings.binance)
    binance_feed = BinanceWebSocketClient(settings.binance)
    binance_engine = create_execution_engine(
        config=settings.execution, client=binance_client
    )
    return ExchangeResources(
        client=binance_client, feed=binance_feed, execution_engine=binance_engine
    )


__all__ = ["ExchangeResources", "build_exchange_resources"]
