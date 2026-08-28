"""Unit tests for agent symbol mapping (ADR-020)."""

from src.agent_pipeline.symbol_map import (
    binance_to_yahoo,
    resolve_binance_symbol,
    yahoo_to_binance_crypto,
)


def test_binance_to_yahoo_usdt():
    assert binance_to_yahoo("SOLUSDT") == "SOL-USD"
    assert binance_to_yahoo("btcusdt") == "BTC-USD"


def test_yahoo_to_binance_crypto():
    assert yahoo_to_binance_crypto("SOL-USD") == "SOLUSDT"
    assert yahoo_to_binance_crypto("BTC-USDT") == "BTCUSDT"
    assert yahoo_to_binance_crypto("ETH") == "ETHUSDT"
    assert yahoo_to_binance_crypto("AAPL") is None


def test_resolve_prefers_explicit_map():
    assert (
        resolve_binance_symbol(
            "AAPL",
            symbol_map={"AAPL": "AAPLUSDT"},
        )
        == "AAPLUSDT"
    )


def test_resolve_equity_without_map_is_none():
    assert resolve_binance_symbol("MSFT") is None


def test_resolve_crypto_without_map():
    assert resolve_binance_symbol("SOL-USD") == "SOLUSDT"
