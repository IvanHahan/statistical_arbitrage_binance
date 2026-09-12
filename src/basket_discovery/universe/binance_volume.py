"""Binance liquid-universe helpers (ADR-022 Stage 0)."""

from __future__ import annotations

from typing import List

from src.infra.exchange.base import BaseExchangeClient
from src.utils.logging import logger


async def get_top_symbols_by_volume(
    client: BaseExchangeClient,
    k: int,
    quote_asset: str = "USDT",
) -> List[str]:
    """Fetch top k symbols by 24h quote volume from Binance Futures.

    Filters out symbols that are not in TRADING status to avoid
    APIError(code=-1122) "Invalid symbol status" during OHLCV fetch.
    """
    if k < 2:
        raise ValueError(f"k must be >= 2, got {k}")

    try:
        exchange_info = await client.get_exchange_info()
        valid_symbols = {
            s.symbol for s in exchange_info.symbols if s.status == "TRADING"
        }
    except Exception as e:
        logger.warning(f"Failed to fetch exchange info: {e}")
        valid_symbols = set()

    try:
        tickers = await client.fetch_all_tickers()
    except Exception as e:
        logger.warning(f"Failed to fetch all tickers: {e}")
        return []

    filtered = [
        t
        for t in tickers
        if t.symbol.endswith(quote_asset)
        and t.quote_volume > 0
        and t.last_price > 0
        and (not valid_symbols or t.symbol in valid_symbols)
    ]

    filtered.sort(key=lambda t: t.quote_volume, reverse=True)

    top_k = [t.symbol for t in filtered[:k]]
    logger.info(
        f"Selected top {len(top_k)} {quote_asset} symbols by 24h volume "
        f"(scanned {len(filtered)} total)"
    )
    return top_k


__all__ = ["get_top_symbols_by_volume"]
