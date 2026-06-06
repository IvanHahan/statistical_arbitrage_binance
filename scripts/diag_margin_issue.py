"""Diagnostic script for 'Margin is insufficient' (-2019) on pair trades.

Investigates the root cause of -2019 errors for GALAUSDT/AEVOUSDT and
GALAUSDT/LDOUSDT on Binance Futures testnet using the current
simulation.yaml config.

Run:
    .venv/bin/python scripts/diag_margin_issue.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

from dotenv import load_dotenv

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _PROJECT_ROOT)
load_dotenv(os.path.join(_PROJECT_ROOT, ".env"), override=False)

from binance.exceptions import BinanceAPIException  # noqa: E402
from src.infra.exchange.binance_client import (  # noqa: E402
    BinanceClient,
    BinanceRestClientConfig,
)
from src.utils.config import Settings  # noqa: E402

SETTINGS = Settings.from_yaml(os.path.join(_PROJECT_ROOT, "config", "simulation.yaml"))
POSITION_BUDGET_USD = SETTINGS.trade_manager.position_budget_usd
LEVERAGE = int(SETTINGS.execution.leverage_ratio or 3)
MARGIN_MODE = SETTINGS.execution.margin_mode or "CROSSED"


def _print_section(title: str) -> None:
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


async def try_raw_order(client: BinanceClient, sym: str, qty: float, label: str = "", side: str = "BUY") -> bool:
    print(f"    [{label}] {sym} {side} qty={qty}")
    try:
        result = await client._get_client().futures_create_order(
            symbol=sym,
            side=side,
            type="MARKET",
            quantity=qty,
            newClientOrderId=f"diag-{sym}-{label}",
        )
        print(f"       ✅ OK: orderId={result['orderId']} status={result['status']} origQty={result['origQty']}")
        return True
    except BinanceAPIException as e:
        print(f"       ❌ FAILED: code={e.code} msg={e.message}")
        return False
    except Exception as e:
        print(f"       ❌ EXCEPTION: {e!r}")
        return False


async def main() -> int:
    cfg = BinanceRestClientConfig()
    client = BinanceClient(cfg)
    try:
        # Show current positions
        _print_section("0) Current positions")
        all_pos = await client._request(
            "futures_position_information",
            lambda: client._get_client().futures_position_information(),
            weight=5,
        )
        for p in all_pos:
            amt = float(p.get("position_amt", 0))
            if amt != 0:
                print(f"  {p['symbol']}: amt={amt}  entry={p.get('entry_price')}  "
                      f"mark={p.get('mark_price')}  unPnl={p.get('un_realized_profit')}  "
                      f"im={p.get('initial_margin')}")

        # Set leverage for test symbols
        for sym in ("GALAUSDT", "AEVOUSDT", "LDOUSDT"):
            try:
                await client.set_leverage(sym, LEVERAGE)
                await client.set_margin_type(sym, MARGIN_MODE)
            except Exception:
                pass

        prices = {
            "GALAUSDT": (await client.fetch_ticker("GALAUSDT")).last_price,
            "AEVOUSDT": (await client.fetch_ticker("AEVOUSDT")).last_price,
            "LDOUSDT": (await client.fetch_ticker("LDOUSDT")).last_price,
        }
        print(f"\n  Prices: GALA={prices['GALAUSDT']}  AEVO={prices['AEVOUSDT']}  LDO={prices['LDOUSDT']}")

        # Test max qty for GALAUSDT
        _print_section("1) GALAUSDT max qty probe")
        for qty in [15000, 15500, 15700, 15750, 15773, 15774, 15800, 16000]:
            ok = await try_raw_order(client, "GALAUSDT", qty, f"gala-{qty}")
            if ok:
                await try_raw_order(client, "GALAUSDT", qty, f"rb-{qty}", side="SELL")
            await asyncio.sleep(0.3)

        # Test full budget on all three symbols
        _print_section("2) Full budget ($600) single-leg test")
        for sym in ("GALAUSDT", "AEVOUSDT", "LDOUSDT"):
            leg = POSITION_BUDGET_USD / 2
            qty = int(leg / prices[sym])
            print(f"\n  {sym}: leg=${leg}  qty={qty}  notional≈{qty*prices[sym]:.2f}")
            ok = await try_raw_order(client, sym, qty, f"full-{sym}")
            if ok:
                await try_raw_order(client, sym, qty, f"rb-full-{sym}", side="SELL")
            await asyncio.sleep(0.3)

        # Test pair trades with reduced budget
        _print_section("3) Pair trades with reduced budget")
        for budget in (600, 400, 200, 100, 75, 50):
            print(f"\n--- Budget=${budget} ---")
            leg = budget / 2
            for pair in [("GALAUSDT", "AEVOUSDT"), ("GALAUSDT", "LDOUSDT")]:
                gala_qty = int(leg / prices["GALAUSDT"])
                other_qty = int(leg / prices[pair[1]])
                print(f"  Pair {pair[0]}/{pair[1]}: gala_qty={gala_qty}  other_qty={other_qty}")
                g_ok = await try_raw_order(client, "GALAUSDT", gala_qty, f"p{budget}-gala")
                if not g_ok:
                    print(f"  -> GALAUSDT failed, abort pair")
                    continue
                o_ok = await try_raw_order(client, pair[1], other_qty, f"p{budget}-{pair[1]}")
                if o_ok:
                    print(f"  -> BOTH OK!")
                    await try_raw_order(client, "GALAUSDT", gala_qty, f"rb{budget}-gala", side="SELL")
                    await try_raw_order(client, pair[1], other_qty, f"rb{budget}-{pair[1]}", side="SELL")
                else:
                    print(f"  -> {pair[1]} failed, rolling back GALA")
                    await try_raw_order(client, "GALAUSDT", gala_qty, f"rb{budget}-gala", side="SELL")
                await asyncio.sleep(0.3)

    finally:
        await client.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
