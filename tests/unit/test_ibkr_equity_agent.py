"""Unit tests for IBKR equity_ibkr STK path (ADR-026)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.agent_pipeline.schemas import AgentCandidate, AgentDecisionPayload
from src.agent_pipeline.screener_ibkr_equity import (
    _hybrid_rank_stocks,
    _passes_value_gates,
)
from src.domain import Order
from src.execution.base import ExecutionConfig
from src.execution.ibkr import IBKRExecutionEngine
from src.infra.exchange.ibkr_contracts import (
    clear_scan_root_map_for_tests,
    is_registered_stock,
    register_stock_from_scan,
)
from src.infra.exchange.ibkr_scanner import (
    ScannedRoot,
    _parse_stock_scan_data,
    clear_scanner_cache_for_tests,
    dedupe_scan_hits_to_stocks,
    scan_stock_symbols_from_ib,
)
from src.strategies.agent_strategy import AgentStrategy, AgentStrategyConfig


@pytest.fixture(autouse=True)
def _reset_scan_state():
    clear_scanner_cache_for_tests()
    clear_scan_root_map_for_tests()
    yield
    clear_scanner_cache_for_tests()
    clear_scan_root_map_for_tests()


def _stk_row(
    symbol: str,
    rank: int,
    *,
    sec_type: str = "STK",
    exchange: str = "NASDAQ",
) -> SimpleNamespace:
    contract = SimpleNamespace(
        secType=sec_type,
        symbol=symbol,
        exchange=exchange,
        primaryExchange=exchange,
        currency="USD",
    )
    details = SimpleNamespace(contract=contract)
    return SimpleNamespace(rank=rank, contractDetails=details)


def test_normalize_stk_scan_params_swaps_misplaced_location():
    from src.infra.exchange.ibkr_scanner import _normalize_stk_scan_params

    inst, loc = _normalize_stk_scan_params("STK.US.MAJOR", "")
    assert inst == "STK"
    assert loc == "STK.US.MAJOR"
    inst2, loc2 = _normalize_stk_scan_params("STK", "STK.US.MAJOR")
    assert inst2 == "STK"
    assert loc2 == "STK.US.MAJOR"


def test_parse_stock_scan_keeps_stk_drops_fut():
    stk = _parse_stock_scan_data(_stk_row("AAPL", 0))
    fut = _parse_stock_scan_data(_stk_row("ES", 1, sec_type="FUT", exchange="CME"))
    assert stk is not None
    assert stk.symbol == "AAPL"
    assert fut is None


def test_dedupe_stocks_registers_for_resolve():
    hits = [
        ScannedRoot("AAPL", "NASDAQ", "USD", rank=2),
        ScannedRoot("AAPL", "NASDAQ", "USD", rank=0),
        ScannedRoot("MSFT", "NASDAQ", "USD", rank=1),
    ]
    out = dedupe_scan_hits_to_stocks(hits)
    assert [h.symbol for h in out] == ["AAPL", "MSFT"]
    assert is_registered_stock("AAPL")
    assert is_registered_stock("MSFT")


@pytest.mark.asyncio
async def test_scan_stock_symbols_from_ib_filters_sec_type():
    ib = MagicMock()
    ib.reqScannerDataAsync = AsyncMock(
        return_value=[
            _stk_row("AAPL", 0),
            _stk_row("ES", 1, sec_type="FUT", exchange="CME"),
            _stk_row("MSFT", 2),
        ]
    )
    stocks = await scan_stock_symbols_from_ib(
        ib,
        scan_code="MOST_ACTIVE",
        instrument="STK",
        location_code="STK.US.MAJOR",
        max_rows=50,
    )
    symbols = {s.symbol for s in stocks}
    assert symbols == {"AAPL", "MSFT"}
    assert "ES" not in symbols
    sub = ib.reqScannerDataAsync.await_args.args[0]
    assert sub.instrument == "STK"
    assert sub.locationCode == "STK.US.MAJOR"


def test_passes_value_gates_pe_cap():
    assert _passes_value_gates(
        20.0,
        2.0,
        1e10,
        max_trailing_pe=25.0,
        max_price_to_book=4.0,
        min_market_cap_usd=None,
    )
    assert not _passes_value_gates(
        30.0,
        2.0,
        1e10,
        max_trailing_pe=25.0,
        max_price_to_book=4.0,
        min_market_cap_usd=None,
    )
    assert not _passes_value_gates(
        None,
        2.0,
        1e10,
        max_trailing_pe=25.0,
        max_price_to_book=None,
        min_market_cap_usd=None,
    )


@pytest.mark.asyncio
async def test_hybrid_rank_prefers_lower_pe_pb():
    scanned = [
        ScannedRoot("CHEAP", "NYSE", "USD", rank=1, scanner_weight=500.0),
        ScannedRoot("EXPENSIVE", "NYSE", "USD", rank=0, scanner_weight=900.0),
    ]
    config = AgentStrategyConfig(
        profile="equity_ibkr",
        quant_style="hybrid",
        hybrid_liquidity_weight=0.2,
        hybrid_value_weight=0.8,
        max_trailing_pe=None,
        max_price_to_book=None,
    )

    def fake_fundamentals(ticker: str):
        if ticker == "CHEAP":
            return 8.0, 1.0, 5e9
        return 40.0, 8.0, 5e9

    with patch(
        "src.agent_pipeline.screener_ibkr_equity._fetch_yahoo_equity_fundamentals",
        side_effect=fake_fundamentals,
    ):
        out = await _hybrid_rank_stocks(scanned, config=config, pool_cap=10)
    assert [c.yahoo_ticker for c in out] == ["CHEAP", "EXPENSIVE"]
    assert out[0].score > out[1].score


@pytest.mark.asyncio
async def test_build_quant_shortlist_dispatches_equity_ibkr():
    from src.agent_pipeline.screener import build_quant_shortlist

    config = AgentStrategyConfig(profile="equity_ibkr")
    client = MagicMock()
    with patch(
        "src.agent_pipeline.screener_ibkr_equity.build_quant_shortlist_ibkr_equity",
        new_callable=AsyncMock,
        return_value=[
            AgentCandidate(
                yahoo_ticker="AAPL",
                execution_symbol="AAPL",
                score=1.0,
            )
        ],
    ) as mocked:
        out = await build_quant_shortlist(
            config,
            exchange_client=client,
            held_symbols=set(),
            strategy_name="agent_ibkr_value",
        )
    mocked.assert_awaited_once()
    assert out[0].execution_symbol == "AAPL"


@pytest.mark.asyncio
async def test_handle_decision_equity_ibkr_buy_emits_execution_symbol():
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[])
    strategy = AgentStrategy(
        AgentStrategyConfig(
            profile="equity_ibkr",
            trade_actions=["Buy"],
            max_positions=3,
        ),
        position_crud=crud,
        strategy_name="agent_ibkr_value",
    )
    published: list = []

    async def fake_publish(event_type, payload):
        published.append((event_type, payload))

    with patch("src.strategies.agent_strategy.get_bus") as bus_fn, patch(
        "src.strategies.agent_strategy.publish_alert",
        new_callable=AsyncMock,
    ):
        bus = MagicMock()
        bus.publish = AsyncMock(side_effect=fake_publish)
        bus_fn.return_value = bus
        strategy.start_listening()
        await strategy.handle_decision(
            AgentDecisionPayload(
                strategy_name="agent_ibkr_value",
                yahoo_ticker="AAPL",
                execution_symbol="AAPL",
                analysis_date="2026-09-06",
                action="Buy",
                confidence=0.7,
                summary="undervalued",
            )
        )
    assert len(published) == 1
    data = json.loads(published[0][1]["data"])
    assert data["legs"][0]["symbol"] == "AAPL"
    assert data["legs"][0]["side"] == "BUY"


@pytest.mark.asyncio
async def test_calibrate_order_stk_share_sizing():
    register_stock_from_scan("AAPL", "NASDAQ", "USD")
    client = MagicMock()
    client.fetch_book_ticker = AsyncMock(
        return_value={"bid_price": 100.0, "ask_price": 100.0}
    )
    engine = IBKRExecutionEngine(
        client=client,
        config=ExecutionConfig(
            execution_mode="exchange",
            client_type="futures",
            leverage_ratio=None,
            margin_mode=None,
        ),
    )
    order = Order(
        symbol="AAPL",
        side="BUY",
        quote_qty=2500.0,
        order_type="market",
    )
    calibrated = await engine._calibrate_order(order)
    assert calibrated.qty == 25
