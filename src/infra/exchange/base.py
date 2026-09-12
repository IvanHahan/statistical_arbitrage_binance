"""Exchange client protocols (ADR-019 Phase 1)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

from src.domain import (
    AccountInfo,
    Candlestick,
    ExchangeInfo,
    LeverageResult,
    Order,
    PositionInfo,
    SymbolInfo,
    Ticker24h,
)


class ExchangeClientError(Exception):
    """Base exception for exchange API errors."""


@runtime_checkable
class BaseExchangeClient(Protocol):
    """Contract for REST exchange clients (Binance, IBKR, …)."""

    async def close(self) -> None: ...

    async def test_connection(self) -> bool: ...

    async def account_info(self) -> AccountInfo: ...

    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str = "1h",
        limit: int = 500,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
    ) -> List[Candlestick]: ...

    async def place_order(self, order: Order) -> Order: ...

    async def cancel_order(self, symbol: str, order_id: str) -> bool: ...

    async def fetch_order(
        self,
        symbol: str,
        order_id: Optional[str] = None,
        client_order_id: Optional[str] = None,
    ) -> Order: ...

    async def get_symbol_info(self, symbol: str) -> SymbolInfo: ...

    async def get_position_info(
        self, symbol: Optional[str] = None
    ) -> List[PositionInfo]: ...

    async def fetch_book_ticker(self, symbol: str) -> Dict[str, Any]: ...

    async def fetch_book_tickers(self) -> List[Dict[str, Any]]: ...

    async def fetch_all_tickers(self) -> List[Ticker24h]: ...

    async def get_exchange_info(self) -> ExchangeInfo: ...

    def get_status(self) -> Dict[str, Any]: ...


@runtime_checkable
class FuturesExchangeClient(BaseExchangeClient, Protocol):
    """Binance futures-only surface; not implemented by IBKR."""

    async def set_leverage(self, symbol: str, leverage: int) -> LeverageResult: ...

    async def set_margin_type(self, symbol: str, margin_type: str) -> None: ...


__all__ = [
    "BaseExchangeClient",
    "ExchangeClientError",
    "FuturesExchangeClient",
]
