"""Quant shortlist builders for the agent screener funnel (ADR-020)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict, List, Set, Tuple

from src.agent_pipeline.schemas import AgentCandidate
from src.agent_pipeline.symbol_map import binance_to_yahoo
from src.domain import ExchangeSymbol, Position, Ticker24h
from src.infra.exchange import BinanceClient
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategyConfig

_TRADIFI_CONTRACT = "TRADIFI_PERPETUAL"
_EQUITY_UNDERLYING = "EQUITY"


def held_binance_symbols(positions: List[Position]) -> Set[str]:
    """Binance symbols from open position legs."""
    held: Set[str] = set()
    for pos in positions:
        for leg in pos.legs:
            held.add(leg.symbol.upper())
    return held


def _crypto_composite_score(ticker: Ticker24h) -> float:
    """Higher is better: liquidity with bounded momentum."""
    vol = max(ticker.quote_volume, 0.0)
    momentum = abs(ticker.price_change_percent)
    return vol * (1.0 + min(momentum, 10.0) / 100.0)


def _trading_symbol_index(
    symbols: List[ExchangeSymbol],
) -> Dict[str, ExchangeSymbol]:
    """Map TRADING symbol → ExchangeSymbol."""
    return {
        s.symbol.upper(): s
        for s in symbols
        if s.status == "TRADING" and s.symbol
    }


def _passes_volume_filters(
    ticker: Ticker24h,
    *,
    quote: str,
    min_vol: float,
    max_chg: float,
    held_symbols: Set[str],
    exclude_open: bool,
) -> bool:
    if not ticker.symbol.endswith(quote):
        return False
    if ticker.quote_volume <= 0 or ticker.last_price <= 0:
        return False
    if ticker.quote_volume < min_vol:
        return False
    if abs(ticker.price_change_percent) > max_chg:
        return False
    sym = ticker.symbol.upper()
    if exclude_open and sym in held_symbols:
        return False
    return True


async def build_quant_shortlist_crypto(
    config: "AgentStrategyConfig",
    *,
    exchange_client: BinanceClient,
    held_symbols: Set[str],
) -> List[AgentCandidate]:
    """Binance 24h tickers → filtered quant shortlist (crypto only)."""
    shortlist_n = max(1, config.quant_shortlist)
    try:
        exchange_info = await exchange_client.get_exchange_info()
        by_symbol = _trading_symbol_index(exchange_info.symbols)
        # Crypto path: TRADING and not TradFi (missing contract_type = crypto-ok).
        valid = {
            sym
            for sym, meta in by_symbol.items()
            if (meta.contract_type or "").upper() != _TRADIFI_CONTRACT
        }
        tickers = await exchange_client.fetch_all_tickers()
    except Exception as exc:
        logger.warning(f"Quant screener crypto: ticker fetch failed: {exc}")
        return []

    quote = config.quote_asset.upper()
    min_vol = float(config.min_quote_volume_usd)
    max_chg = float(config.max_abs_change_pct)
    filtered: List[Ticker24h] = []
    for t in tickers:
        if t.symbol.upper() not in valid:
            continue
        if not _passes_volume_filters(
            t,
            quote=quote,
            min_vol=min_vol,
            max_chg=max_chg,
            held_symbols=held_symbols,
            exclude_open=config.exclude_open_symbols,
        ):
            continue
        filtered.append(t)

    filtered.sort(key=_crypto_composite_score, reverse=True)
    out: List[AgentCandidate] = []
    for t in filtered[:shortlist_n]:
        yahoo = binance_to_yahoo(t.symbol)
        score = _crypto_composite_score(t)
        out.append(
            AgentCandidate(
                yahoo_ticker=yahoo,
                binance_symbol=t.symbol,
                score=score,
                reason=(
                    f"volume={t.quote_volume:.0f} "
                    f"chg={t.price_change_percent:.2f}%"
                ),
                extras={
                    "quote_volume": t.quote_volume,
                    "price_change_percent": t.price_change_percent,
                    "profile": "crypto_binance",
                },
            )
        )
    return out


async def build_quant_shortlist_equity(
    config: "AgentStrategyConfig",
    *,
    exchange_client: BinanceClient,
    held_symbols: Set[str],
) -> List[AgentCandidate]:
    """Binance TradFi EQUITY perps → volume-ranked quant shortlist."""
    shortlist_n = max(1, config.quant_shortlist)
    try:
        exchange_info = await exchange_client.get_exchange_info()
        by_symbol = _trading_symbol_index(exchange_info.symbols)
        equity_meta: Dict[str, ExchangeSymbol] = {
            sym: meta
            for sym, meta in by_symbol.items()
            if (meta.underlying_type or "").upper() == _EQUITY_UNDERLYING
            and (meta.quote_asset or "").upper() == config.quote_asset.upper()
        }
        tickers = await exchange_client.fetch_all_tickers()
    except Exception as exc:
        logger.warning(f"Quant screener equity: ticker fetch failed: {exc}")
        return []

    if not equity_meta:
        logger.warning("Quant screener equity: no EQUITY USDT perps on exchange")
        return []

    quote = config.quote_asset.upper()
    min_vol = float(config.min_quote_volume_usd)
    max_chg = float(config.max_abs_change_pct)
    filtered: List[Tuple[Ticker24h, ExchangeSymbol]] = []
    for t in tickers:
        meta = equity_meta.get(t.symbol.upper())
        if meta is None:
            continue
        if not _passes_volume_filters(
            t,
            quote=quote,
            min_vol=min_vol,
            max_chg=max_chg,
            held_symbols=held_symbols,
            exclude_open=config.exclude_open_symbols,
        ):
            continue
        filtered.append((t, meta))

    filtered.sort(key=lambda pair: _crypto_composite_score(pair[0]), reverse=True)
    out: List[AgentCandidate] = []
    for t, meta in filtered[:shortlist_n]:
        yahoo = (meta.base_asset or "").strip().upper()
        if not yahoo:
            continue
        score = _crypto_composite_score(t)
        out.append(
            AgentCandidate(
                yahoo_ticker=yahoo,
                binance_symbol=t.symbol,
                score=score,
                reason=(
                    f"volume={t.quote_volume:.0f} "
                    f"chg={t.price_change_percent:.2f}%"
                ),
                extras={
                    "quote_volume": t.quote_volume,
                    "price_change_percent": t.price_change_percent,
                    "profile": "equity_yahoo",
                    "underlying_type": meta.underlying_type,
                    "contract_type": meta.contract_type,
                },
            )
        )
    return out


async def build_quant_shortlist(
    config: "AgentStrategyConfig",
    *,
    exchange_client: BinanceClient | None,
    held_symbols: Set[str],
) -> List[AgentCandidate]:
    """Profile-specific stage-1 quant shortlist."""
    if exchange_client is None:
        logger.error(
            f"Quant screener {config.profile} requires exchange_client"
        )
        return []
    if config.profile == "crypto_binance":
        return await build_quant_shortlist_crypto(
            config,
            exchange_client=exchange_client,
            held_symbols=held_symbols,
        )
    return await build_quant_shortlist_equity(
        config,
        exchange_client=exchange_client,
        held_symbols=held_symbols,
    )


__all__ = [
    "build_quant_shortlist",
    "build_quant_shortlist_crypto",
    "build_quant_shortlist_equity",
    "held_binance_symbols",
]
