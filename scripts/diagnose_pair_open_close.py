"""Diagnosis script for opening and closing a pair position.

Uses the full execution stack (BinanceClient → ExchangeExecutionEngine →
TradeManager → InMemoryPositionManager) to verify that a pair position can be
opened and closed cleanly for the symbols 1000000MOGUSDT and ILVUSDT.

Run with the project venv:
    .venv/bin/python scripts/diagnose_pair_open_close.py
"""
from __future__ import annotations

import asyncio
import os
import sys
from typing import Literal

from dotenv import load_dotenv

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _PROJECT_ROOT)
load_dotenv(os.path.join(_PROJECT_ROOT, ".env"), override=False)

from src.domain import Position, Signal, TradeLeg  # noqa: E402
from src.execution import create_execution_engine  # noqa: E402
from src.execution.base import ExecutionConfig  # noqa: E402
from src.infra.exchange.binance_client import (  # noqa: E402
    BinanceClient,
    BinanceClientError,
    BinanceRestClientConfig,
)
from src.position_manager.in_memory import InMemoryPositionManager  # noqa: E402
from src.streams.publisher import AsyncQueuePublisher  # noqa: E402
from src.trade_manager import TradeManager, TradeManagerConfig  # noqa: E402

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
PAIR = ("1000000MOGUSDT", "ILVUSDT")
# Leg 0 is LONG (BUY), leg 1 is SHORT (SELL)
LEGS_SIDES = ("BUY", "SELL")
POSITION_BUDGET_USD = 30.0  # Total USD budget (divided across legs)
LEVERAGE = 3
MARGIN_MODE: Literal["ISOLATED", "CROSSED"] = "CROSSED"


def _print_section(title: str) -> None:
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


async def _preflight(client: BinanceClient) -> dict[str, float]:
    """Run pre-flight checks and return current prices."""
    _print_section("Pre-flight checks")

    # 1) Connection / balance
    print("\n1) Account balance")
    balances = await client.account_balance()
    usdt = next((b for b in balances if b.asset == "USDT"), None)
    if usdt:
        print(
            f"   USDT wallet={usdt.cross_wallet_balance:.4f}  "
            f"available={usdt.available_balance:.4f}"
        )
    else:
        print("   !! USDT balance not found")

    # 2) Symbol info
    print("\n2) Symbol info")
    prices: dict[str, float] = {}
    for sym in PAIR:
        try:
            info = await client.get_symbol_info(sym)
            print(
                f"   {sym}: qty_precision={info.quantity_precision}  "
                f"price_precision={info.price_precision}  "
                f"lot_step={info.lot_size_filter.step_size}  "
                f"min_qty={info.lot_size_filter.min_qty}  "
                f"max_qty={info.lot_size_filter.max_qty}"
            )
            if info.notional_filter:
                print(
                    f"           min_notional={info.notional_filter.min_notional}  "
                    f"apply_to_market={info.notional_filter.apply_to_market}"
                )
        except BinanceClientError as e:
            print(f"   {sym}: ERROR – {e}")

        # Current price
        try:
            ticker = await client.fetch_ticker(sym)
            prices[sym] = ticker.last_price
            print(f"           last_price={ticker.last_price}")
        except Exception as e:
            print(f"   {sym}: price fetch failed – {e}")
            prices[sym] = 0.0

    # 3) Existing positions
    print("\n3) Existing positions")
    for sym in PAIR:
        pos = await client.get_position_info(sym)
        if pos and pos.position_amt != 0:
            print(
                f"   {sym}: amt={pos.position_amt}  "
                f"entry={pos.entry_price}  "
                f"un_pnl={pos.un_realized_profit}"
            )
        else:
            print(f"   {sym}: no open position")

    return prices


async def _build_open_signal(prices: dict[str, float]) -> Signal:
    """Build an OPEN signal for the pair."""
    legs = []
    for sym, side in zip(PAIR, LEGS_SIDES):
        price = prices.get(sym, 0.0)
        legs.append(
            TradeLeg(
                symbol=sym,
                side=side,  # type: ignore[arg-type]
                price=price if price > 0 else None,
            )
        )
    return Signal(
        strategy="pairs_strategy",
        signal_type="OPEN",
        legs=legs,
        confidence=1.0,
        metadata={"reason": "diagnose_pair_open_close"},
    )


async def _build_close_signal(position: Position) -> Signal:
    """Build a FORCE_CLOSE signal from an open position."""
    legs = []
    for leg in position.legs:
        close_side = "SELL" if leg.side == "LONG" else "BUY"
        legs.append(
            TradeLeg(
                id=leg.id,
                symbol=leg.symbol,
                side=close_side,  # type: ignore[arg-type]
                price=leg.current_price or leg.entry_price,
                quantity=leg.quantity,
            )
        )
    return Signal(
        id=position.id,
        strategy=position.strategy_type,
        signal_type="FORCE_CLOSE",
        legs=legs,
        confidence=1.0,
        metadata={"reason": "diagnose_pair_open_close"},
    )


async def _verify_exchange_positions(client: BinanceClient, label: str) -> None:
    """Print current position state on the exchange."""
    print(f"\n   [{label}] Exchange positions:")
    for sym in PAIR:
        pos = await client.get_position_info(sym)
        if pos and pos.position_amt != 0:
            print(
                f"      {sym}: amt={pos.position_amt:>16.8f}  "
                f"entry={pos.entry_price:>12.6f}  "
                f"mark={pos.mark_price:>12.6f}  "
                f"un_pnl={pos.un_realized_profit:>12.6f}"
            )
        else:
            print(f"      {sym}: no position")


async def main() -> int:
    cfg = BinanceRestClientConfig()
    print(
        f"Binance config: testnet={cfg.testnet}  "
        f"api_key_present={bool(cfg.api_key)}"
    )

    if not cfg.api_key or not cfg.api_secret:
        print("\n❌ MISSING API CREDENTIALS")
        print("Expected env vars (with env_prefix='binance_'):")
        print("  - binance_testnet_api_key")
        print("  - binance_testnet_api_secret")
        return 1

    client = BinanceClient(cfg)

    try:
        # ------------------------------------------------------------------
        # Pre-flight
        # ------------------------------------------------------------------
        prices = await _preflight(client)
        if any(p <= 0 for p in prices.values()):
            print("\n❌ Could not fetch prices for all symbols – aborting.")
            return 1

        # ------------------------------------------------------------------
        # Build execution stack
        # ------------------------------------------------------------------
        _print_section("Building execution stack")

        exec_config = ExecutionConfig(
            execution_mode="exchange",
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=LEVERAGE,
            margin_mode=MARGIN_MODE,
            poll_interval_ms=500,
        )
        execution_engine = create_execution_engine(exec_config, client=client)
        print(f"   ExecutionEngine: {type(execution_engine).__name__}")

        position_manager = InMemoryPositionManager(commission_rate=0.0002)
        print("   PositionManager: InMemoryPositionManager")

        # AsyncQueuePublisher works without Redis
        publisher = AsyncQueuePublisher()
        print("   Publisher: AsyncQueuePublisher")

        tm_config = TradeManagerConfig(
            position_budget_usd=POSITION_BUDGET_USD,
            max_positions=1,
        )
        trade_manager = TradeManager(
            config=tm_config,
            consumer=None,  # type: ignore[arg-type]
            publisher=publisher,
            position_manager=position_manager,
            execution_engine=execution_engine,
        )
        print(f"   TradeManager: initialized (budget=${POSITION_BUDGET_USD})")

        # ------------------------------------------------------------------
        # OPEN position
        # ------------------------------------------------------------------
        _print_section("OPEN position")

        open_signal = await _build_open_signal(prices)
        print(f"   Signal: {open_signal.id}")
        for leg in open_signal.legs:
            print(
                f"      {leg.symbol} {leg.side}  "
                f"expected_price={leg.price}"
            )

        open_result = await trade_manager.execute(open_signal)
        print(
            f"\n   Execution: success={open_result.success}  "
            f"latency={open_result.total_latency_ms}ms"
        )
        if open_result.error:
            print(f"      ERROR: {open_result.error}")
        for o in open_result.orders:
            print(
                f"      Order: {o.symbol} {o.side}  "
                f"filled={o.filled_qty:.8f}  avg_price={o.avg_price:.6f}  "
                f"status={o.status}"
            )

        if not open_result.success:
            print("\n❌ OPEN failed – aborting.")
            return 1

        position = await trade_manager.sync_position(open_signal, open_result)
        if position is None:
            print("\n❌ Position sync failed after open – aborting.")
            return 1

        print(f"\n   Position created: id={position.id}")
        for leg in position.legs:
            print(
                f"      Leg {leg.id[:8]}… {leg.symbol} {leg.side}  "
                f"qty={leg.quantity:.8f}  entry={leg.entry_price:.6f}"
            )

        await _verify_exchange_positions(client, "After OPEN")

        # ------------------------------------------------------------------
        # Brief pause to let exchange state settle
        # ------------------------------------------------------------------
        print("\n   Pausing 3s for exchange state to settle…")
        await asyncio.sleep(3)

        # ------------------------------------------------------------------
        # CLOSE position
        # ------------------------------------------------------------------
        _print_section("CLOSE position")

        close_signal = await _build_close_signal(position)
        print(f"   Signal: {close_signal.id}")
        for leg in close_signal.legs:
            print(
                f"      {leg.symbol} {leg.side}  "
                f"qty={leg.quantity:.8f}  price={leg.price}"
            )

        close_result = await trade_manager.execute(close_signal)
        print(
            f"\n   Execution: success={close_result.success}  "
            f"latency={close_result.total_latency_ms}ms"
        )
        if close_result.error:
            print(f"      ERROR: {close_result.error}")
        for o in close_result.orders:
            print(
                f"      Order: {o.symbol} {o.side}  "
                f"filled={o.filled_qty:.8f}  avg_price={o.avg_price:.6f}  "
                f"status={o.status}"
            )

        if not close_result.success:
            print("\n❌ CLOSE failed – position may remain open!")
            await _verify_exchange_positions(client, "After FAILED CLOSE")
            return 1

        closed_position = await trade_manager.sync_position(
            close_signal, close_result
        )
        if closed_position is None:
            print(
                "\n⚠️  Close execution succeeded but position sync returned None."
            )
        else:
            print(f"\n   Position closed: id={closed_position.id}")
            print(
                f"      Realized PnL:   {closed_position.total_realized_pnl:.6f}"
            )
            print(
                f"      Expected PnL:   {closed_position.total_expected_pnl:.6f}"
            )

        await _verify_exchange_positions(client, "After CLOSE")

        # ------------------------------------------------------------------
        # Summary
        # ------------------------------------------------------------------
        _print_section("Summary")
        print(f"   Pair:           {PAIR[0]} / {PAIR[1]}")
        print(f"   Budget:         ${POSITION_BUDGET_USD} (@ {LEVERAGE}x leverage)")
        print(f"   Open success:   {open_result.success}")
        print(f"   Close success:  {close_result.success}")
        if closed_position:
            print(f"   Realized PnL:   {closed_position.total_realized_pnl:.6f}")
        print("\n✅ Diagnosis complete – pair open/close flow works.")
        return 0

    finally:
        await client.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
