"""Unit tests for IBKR STK scanner + equity agent policy (ADR-026/027)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.agent_pipeline.schemas import AgentDecisionPayload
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
