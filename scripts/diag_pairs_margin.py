"""Diagnostic for 'Margin is insufficient' on pairs strategy.

Reproduces the exact order-placement flow that TradeManager + ExchangeExecutionEngine
use, against the Binance Futures **testnet**, for a specific pair
(CHRUSDT, ONEUSDT). Prints account balance, every filter on each symbol,
and shows what happens when we try to actually place the order.

Run with the project venv:
    .venv/bin/python scripts/diag_pairs_margin.py
"""
from __future__ import annotations

import asyncio
import os
import sys
from decimal import ROUND_DOWN, Decimal
from typing import Any, Dict

from dotenv import load_dotenv

# Ensure we can import src.* and that .env is loaded for pydantic-settings.
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _PROJECT_ROOT)
load_dotenv(os.path.join(_PROJECT_ROOT, ".env"), override=False)

from binance.exceptions import BinanceAPIException  # noqa: E402

from src.domain import Order  # noqa: E402
from src.infra.exchange.binance_client import (  # noqa: E402
    BinanceClient,
    BinanceRestClientConfig,
)


PAIR = ("CHRUSDT", "ONEUSDT")
POSITION_BUDGET_USD = 300.0  # from config/simulation.yaml trade_manager.position_budget_usd
LEVERAGE = 10                # from config/simulation.yaml execution.leverage_ratio
MARGIN_MODE = "CROSSED"


def _print_section(title: str) -> None:
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


def _show_filters(symbol: str, info: Dict[str, Any]) -> Dict[str, Any]:
    """Pretty-print every filter Binance returns for a symbol, return notional-relevant ones."""
    sym = next((s for s in info["symbols"] if s["symbol"] == symbol), None)
    if sym is None:
        print(f"!! {symbol} not present in exchangeInfo")
        return {}
    print(f"\n[{symbol}]  status={sym.get('status')}  "
          f"baseAssetPrecision={sym.get('baseAssetPrecision')}  "
          f"quotePrecision={sym.get('quotePrecision')}  "
          f"underlyingSubType={sym.get('underlyingSubType')}")
    interesting = {}
    for f in sym.get("filters", []):
        ftype = f.get("filterType") or f.get("filter_type")
        view = {k: v for k, v in f.items() if k not in ("filterType", "filter_type")}
        print(f"  - {ftype}: {view}")
        if ftype in (
            "LOT_SIZE",
            "MARKET_LOT_SIZE",
            "PRICE_FILTER",
            "MIN_NOTIONAL",
            "NOTIONAL",
            "PERCENT_PRICE_BY_SIDE",
            "MAX_NUM_ORDERS",
            "MAX_NUM_ALGO_ORDERS",
        ):
            interesting[ftype] = f
    return interesting


def _calibrate_qty(qty: float, lot: Dict[str, Any]) -> float:
    """Mirror ExchangeExecutionEngine._calibrate_order LOT_SIZE logic exactly.

    Accepts both camelCase (raw API) and snake_case (Pydantic / normalized)
    filter dicts.
    """
    step_raw = lot.get("stepSize") or lot.get("step_size")
    min_raw = lot.get("minQty") or lot.get("min_qty")
    max_raw = lot.get("maxQty") or lot.get("max_qty")
    decimal_qty = Decimal(str(qty))
    decimal_step = Decimal(str(step_raw))
    calibrated = float((decimal_qty // decimal_step) * decimal_step)
    calibrated = max(float(min_raw), min(calibrated, float(max_raw)))
    return calibrated


def _calibrate_price(price: float, pf: Dict[str, Any]) -> str:
    tick_raw = pf.get("tickSize") or pf.get("tick_size")
    decimal_price = Decimal(str(price))
    decimal_tick = Decimal(str(tick_raw))
    calibrated = (decimal_price / decimal_tick).quantize(Decimal("1"), rounding=ROUND_DOWN) * decimal_tick
    return str(calibrated)


async def main() -> int:
    cfg = BinanceRestClientConfig()
    print("Loaded Binance config:")
    print(f"  testnet = {cfg.testnet}")
    print(f"  api_key = {cfg.api_key[:8]}…  (len={len(cfg.api_key)})")

    client = BinanceClient(cfg)
    try:
        # 1) Account balance & margin ---------------------------------------
        _print_section("1) Futures account balance (testnet)")
        try:
            balances = await client.account_balance()
            total_wallet = 0.0
            total_avail = 0.0
            for b in balances:
                if b.balance > 0 or b.available_balance > 0:
                    print(f"  {b.asset:<6} balance={b.balance:>14.6f}  "
                          f"available={b.available_balance:>14.6f}  "
                          f"cross_wallet={b.cross_wallet_balance:>14.6f}  "
                          f"un_pnl={b.cross_un_pnl:>12.6f}  "
                          f"margin_available={b.margin_available}")
                total_wallet = max(total_wallet, b.cross_wallet_balance)
                total_avail = max(total_avail, b.available_balance)
            usdt = next((b for b in balances if b.asset == "USDT"), None)
            if usdt:
                print(f"\n  USDT wallet={usdt.cross_wallet_balance}  "
                      f"available={usdt.available_balance}  un_pnl={usdt.cross_un_pnl}")
        except Exception as e:  # pragma: no cover
            print(f"!! balance fetch failed: {e}")
            usdt = None

        # 2) Existing positions / orders for these symbols ------------------
        _print_section("2) Existing positions / leverage / margin type")
        for sym in PAIR:
            pos = await client.get_position_info(sym)
            if pos is None:
                print(f"  {sym}: no position info returned")
            else:
                print(f"  {sym}: leverage={pos.leverage}  margin_type={pos.margin_type}  "
                      f"position_amt={pos.position_amt}  isolated_margin={pos.isolated_margin}  "
                      f"un_pnl={pos.un_realized_profit}")

        # 2b) All positions across the account ------------------------------
        _print_section("2b) ALL open positions on the account")
        all_positions = await client._request(  # noqa: SLF001
            "futures_position_information",
            lambda: client._get_client().futures_position_information(),  # noqa: SLF001
            weight=5,
        )
        active_pos = [p for p in all_positions if float(p.get("positionAmt", 0)) != 0]
        if not active_pos:
            print("  (no open positions)")
        for p in active_pos:
            print(f"  {p['symbol']}: amt={p['positionAmt']:>14}  "
                  f"lev={p['leverage']:>2}  type={p['marginType']:<8}  "
                  f"isolated_margin={p.get('isolatedMargin', '?')}  "
                  f"entry={p.get('entryPrice', '?')}  mark={p.get('markPrice', '?')}  "
                  f"unPnl={p.get('unRealizedProfit', '?')}")

        # 2c) Open orders (limit orders consume margin) ---------------------
        _print_section("2c) All open orders on the account")
        all_orders = await client._request(  # noqa: SLF001
            "futures_get_open_orders",
            lambda: client._get_client().futures_get_open_orders(),  # noqa: SLF001
            weight=1,
        )
        if not all_orders:
            print("  (no open orders)")
        for o in all_orders:
            print(f"  {o['symbol']} {o['side']} {o['type']} "
                  f"qty={o.get('origQty', '?')}  price={o.get('price', '?')}  "
                  f"status={o.get('status', '?')}")

        # 3) Exchange info / filters ----------------------------------------
        _print_section("3) ExchangeInfo filters for the pair symbols")
        info = await client._request(  # noqa: SLF001 - diagnostic
            "futures_exchange_info",
            lambda: client._get_client().futures_exchange_info(),  # noqa: SLF001
            weight=1,
        )
        flt: Dict[str, Dict[str, Any]] = {}
        for sym in PAIR:
            flt[sym] = _show_filters(sym, info)

        # 4) Current mark price (use ticker last) ---------------------------
        _print_section("4) Last prices (ticker)")
        prices: Dict[str, float] = {}
        for sym in PAIR:
            t = await client.fetch_ticker(sym)
            prices[sym] = t.last_price
            print(f"  {sym}: last={t.last_price}  bid1~? ask1~?  "
                  f"24h_change={t.price_change_percent}%  vol={t.volume}")

        # 5) Replicate the production sizing math ---------------------------
        _print_section("5) Replicating TradeManager.execute sizing for the pair")
        leg_budget = POSITION_BUDGET_USD / len(PAIR)
        print(f"  position_budget_usd = {POSITION_BUDGET_USD}")
        print(f"  leg_budget          = {leg_budget} (= budget / {len(PAIR)} legs)")
        print(f"  leverage            = {LEVERAGE}x  (so initial margin per leg = "
              f"{leg_budget / LEVERAGE:.4f} USD)")

        for sym in PAIR:
            price = prices[sym]
            raw_qty = leg_budget / price if price else 0
            lot = flt[sym].get("LOT_SIZE", {})
            calibrated_qty = _calibrate_qty(raw_qty, lot) if lot else raw_qty
            notional = calibrated_qty * price
            margin_required = notional / LEVERAGE

            mn = flt[sym].get("MIN_NOTIONAL") or flt[sym].get("NOTIONAL")
            mn_str = ""
            if mn:
                mn_str = (f"  MIN_NOTIONAL={mn.get('notional', '?')} "
                          f"(applyToMarket={mn.get('applyToMarket')}, "
                          f"avgPriceMins={mn.get('avgPriceMins')})")
            step = lot.get("stepSize") or lot.get("step_size")
            mnq = lot.get("minQty") or lot.get("min_qty")
            mxq = lot.get("maxQty") or lot.get("max_qty")
            print(f"\n  [{sym}]")
            print(f"    price            = {price}")
            print(f"    raw_qty          = {raw_qty}")
            print(f"    lot step/min/max = {step}/{mnq}/{mxq}")
            print(f"    calibrated_qty   = {calibrated_qty}  (stepSize={step})")
            print(f"    notional         = {notional:.6f} USD")
            print(f"    margin @ {LEVERAGE}x = {margin_required:.6f} USD")
            if mn_str:
                print(f"   {mn_str}")
            # Sanity vs MIN_NOTIONAL
            if mn:
                min_notional = float(mn.get("notional", 0))
                if notional < min_notional:
                    print(f"    !! notional {notional:.4f} < MIN_NOTIONAL {min_notional} → "
                          "Binance will reject (-4164).")
            # Sanity vs LOT_SIZE minQty
            if lot and mnq and calibrated_qty < float(mnq):
                print(f"    !! calibrated_qty {calibrated_qty} < minQty {mnq} → "
                      "the current _calibrate_order will clamp to minQty.")

        # 6) Make sure leverage / margin type are set as the engine would ---
        _print_section("6) Setting leverage/margin mode (no-op if already set)")
        for sym in PAIR:
            try:
                lev = await client.set_leverage(sym, LEVERAGE)
                print(f"  {sym}: leverage set to {lev.leverage}x "
                      f"(maxNotional={lev.max_notional_value})")
            except BinanceAPIException as e:
                print(f"  {sym}: set_leverage error: {e}")
            try:
                await client.set_margin_type(sym, MARGIN_MODE)
                print(f"  {sym}: margin_type = {MARGIN_MODE}")
            except BinanceAPIException as e:
                print(f"  {sym}: set_margin_type error: {e}")

        # 7) Actually place the order (1) for CHR, then SELL on ONE ---------
        # Use a tiny 5 USDT notional first to confirm connectivity.
        _print_section("7) Placing a tiny market order per leg to surface the real error")

        async def try_place(label: str, side: str, qty: float, price: float) -> None:
            lot = flt[label].get("LOT_SIZE", {})
            pf = flt[label].get("PRICE_FILTER", {})
            q = _calibrate_qty(qty, lot) if lot else qty
            order = Order(
                symbol=label,
                side=side,
                qty=q,
                order_type="market",
                market="futures",
                client_order_id=f"diag-{label}-{side}",
            )
            # Set leverage/margin type as the engine does
            pos_info = await client.get_position_info(label)
            if pos_info and pos_info.leverage != LEVERAGE:
                try:
                    await client.set_leverage(label, LEVERAGE)
                except BinanceAPIException as e:
                    print(f"    set_leverage: {e}")
            if pos_info and pos_info.margin_type != MARGIN_MODE:
                try:
                    await client.set_margin_type(label, MARGIN_MODE)
                except BinanceAPIException as e:
                    print(f"    set_margin_type: {e}")
            print(f"  -> {label} {side} qty={q}  notional≈{q*price:.4f} USD  "
                  f"margin≈{q*price/LEVERAGE:.4f} USD")
            try:
                placed = await client.place_order(order)
                print(f"     OK status={placed.status} filled={placed.filled_qty} "
                      f"avg={placed.avg_price} order_id={placed.order_id}")
            except Exception as e:
                print(f"     !! place_order FAILED: {e!r}")

        # Tiny probe
        for sym in PAIR:
            await try_place(sym, "BUY", 1.0, prices[sym])  # qty=1
            await asyncio.sleep(0.5)

        # Now: replicate production leg sizing (raw + calibrate)
        _print_section("8) Production-sized orders (leg_budget / price each leg)")
        # LONG_PAIR = BUY leg1, SELL leg2
        for sym, side in [(PAIR[0], "BUY"), (PAIR[1], "SELL")]:
            qty = leg_budget / prices[sym]
            await try_place(sym, side, qty, prices[sym])
            await asyncio.sleep(0.5)

        # 9) Try shrinking the size to figure out the per-symbol position cap ---
        _print_section("9) Shrink-to-fit probe (find smallest qty that works for each leg)")
        for sym in PAIR:
            # Set leverage/margin type explicitly first to mirror production
            try:
                await client.set_leverage(sym, LEVERAGE)
            except BinanceAPIException as e:
                print(f"  set_leverage: {e}")
            try:
                await client.set_margin_type(sym, MARGIN_MODE)
            except BinanceAPIException as e:
                print(f"  set_margin_type: {e}")
            for probe in (5, 10, 50, 100, 250, 500, 1000, 2000, 5000):
                # Force a fresh position_info read + ensure leverage before each order
                pos_info = await client.get_position_info(sym)
                lev_now = pos_info.leverage if pos_info else "(no position)"
                margin_now = pos_info.margin_type if pos_info else "(no position)"
                print(f"   pre-order: {sym} qty={probe}  lev={lev_now}  margin_type={margin_now}")
                if pos_info and pos_info.leverage != LEVERAGE:
                    try:
                        await client.set_leverage(sym, LEVERAGE)
                    except BinanceAPIException as e:
                        print(f"   re-set leverage: {e}")
                await try_place(sym, "BUY", float(probe), prices[sym])
                await asyncio.sleep(0.4)

    finally:
        await client.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
