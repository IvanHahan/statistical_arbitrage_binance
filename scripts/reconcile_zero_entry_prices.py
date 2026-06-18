"""Reconcile ghost positions where entry_price=0 from userTrades.

T-032: Binance Futures testnet intermittently returns avgPrice=0 in
place_order/fetch_order responses even when the order has filled. This
left several OPEN positions in the DB with entry_price=0, which poisons
all downstream PnL (unrealized, expected, realized on close).

The fix path: GET /fapi/v1/userTrades is the canonical source for the
actual fill price. This script walks OPEN positions with entry_price=0,
queries the matching clientOrderId in userTrades, and backfills the
real entry price. Order-scoped, multi-position safe.

Safety:
  - Dry-run by default. Pass --apply to write.
  - Skips CLOSED positions.
  - Skips legs where allOrders returns no record (the order is not
    recoverable; surface for manual review).
  - Skips legs where userTrades returns no matching trade (testnet
    didn't record the trade).
  - Records every change in a CSV log for audit.

Usage:
    python scripts/reconcile_zero_entry_prices.py --dry-run
    python scripts/reconcile_zero_entry_prices.py --apply
"""

import argparse
import asyncio
import csv
import sys
from pathlib import Path

from loguru import logger

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.infra.db import DatabasePool
from src.infra.exchange import BinanceClient
from src.utils.config import Settings


async def find_corrupt_legs(db_pool: DatabasePool) -> list:
    """Find OPEN legs with entry_price=0.

    Returns:
        List of dicts with keys: position_id, leg_id, symbol, side,
        quantity, entry_time.
    """
    query = """
        SELECT
            pl.position_id,
            pl.leg_id,
            pl.symbol,
            pl.side,
            pl.quantity,
            p.entry_time
        FROM position_legs pl
        JOIN positions p ON p.position_id = pl.position_id
        WHERE p.status = 'OPEN'
          AND pl.entry_price = 0
          AND pl.status = 'OPEN'
        ORDER BY p.entry_time, pl.symbol;
    """
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(query)
    return [dict(r) for r in rows]


async def apply_recovery(
    db_pool: DatabasePool,
    leg_id: str,
    position_id: str,
    recovered_price: float,
) -> None:
    """Update a leg's entry_price and recompute position-level totals."""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """
                UPDATE position_legs
                SET entry_price = $1
                WHERE leg_id = $2 AND position_id = $3
                """,
                recovered_price,
                leg_id,
                position_id,
            )
            pnl_row = await conn.fetchrow(
                """
                SELECT
                    COALESCE(SUM(unrealized_pnl), 0) AS total_unrealized,
                    COALESCE(SUM(realized_pnl), 0) AS total_realized,
                    COALESCE(SUM(expected_pnl), 0) AS total_expected
                FROM position_legs
                WHERE position_id = $1
                """,
                position_id,
            )
            await conn.execute(
                """
                UPDATE positions
                SET total_unrealized_pnl = $1,
                    total_realized_pnl = $2,
                    total_expected_pnl = $3
                WHERE position_id = $4
                """,
                pnl_row["total_unrealized"],
                pnl_row["total_realized"],
                pnl_row["total_expected"],
                position_id,
            )


async def main(dry_run: bool) -> int:
    settings = Settings()
    db_pool = DatabasePool(settings.database)
    await db_pool.initialize()

    exchange = BinanceClient(settings.binance)
    try:
        corrupt_legs = await find_corrupt_legs(db_pool)
        logger.info(
            f"Found {len(corrupt_legs)} corrupt OPEN legs. "
            f"Mode: {'DRY-RUN' if dry_run else 'APPLY'}"
        )

        raw_client = exchange._get_client()
        recovered = []
        skipped = []

        for leg in corrupt_legs:
            try:
                orders = await raw_client.futures_get_all_orders(
                    symbol=leg["symbol"], limit=50
                )
            except Exception as e:
                logger.warning(
                    f"allOrders fetch failed for {leg['symbol']}: {e}"
                )
                skipped.append((leg, "allOrders_error"))
                continue

            matched = next(
                (
                    o
                    for o in orders
                    if o.get("clientOrderId") == leg["leg_id"]
                ),
                None,
            )
            if not matched:
                logger.warning(
                    f"No order on exchange for {leg['symbol']} "
                    f"leg {leg['leg_id']} (clientOrderId not in last 50)"
                )
                skipped.append((leg, "no_exchange_order"))
                continue

            order_id = str(matched["orderId"])
            order_time_ms = int(matched["time"])

            recovered_price = await exchange.recover_avg_price(
                leg["symbol"], order_id, order_time_ms
            )

            if recovered_price is None:
                logger.warning(
                    f"No userTrades match for {leg['symbol']} order "
                    f"{order_id} (leg {leg['leg_id']})"
                )
                skipped.append((leg, "no_user_trades_match"))
                continue

            action = "DRY-RUN" if dry_run else "APPLY"
            logger.info(
                f"{action} {leg['symbol']} leg {leg['leg_id']} "
                f"position {leg['position_id']}: "
                f"entry_price 0 -> {recovered_price}"
            )
            if not dry_run:
                await apply_recovery(
                    db_pool,
                    leg["leg_id"],
                    leg["position_id"],
                    recovered_price,
                )
            recovered.append((leg, recovered_price))

        csv_path = project_root / "reconcile_zero_entry_log.csv"
        with open(csv_path, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow([
                "position_id", "leg_id", "symbol", "side", "quantity",
                "old_entry_price", "new_entry_price", "action",
            ])
            for leg, price in recovered:
                writer.writerow([
                    leg["position_id"],
                    leg["leg_id"],
                    leg["symbol"],
                    leg["side"],
                    leg["quantity"],
                    0,
                    price,
                    "dry_run" if dry_run else "applied",
                ])
            for leg, reason in skipped:
                writer.writerow([
                    leg["position_id"],
                    leg["leg_id"],
                    leg["symbol"],
                    leg["side"],
                    leg["quantity"],
                    0,
                    "",
                    f"skipped:{reason}",
                ])

        logger.info(
            f"Done. Recovered: {len(recovered)}, Skipped: {len(skipped)}. "
            f"Log: {csv_path}"
        )
        return 0
    finally:
        await exchange.close()
        await db_pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Reconcile positions with entry_price=0 (T-032)."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Print proposed updates without writing (default)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually write the updates to the database",
    )
    args = parser.parse_args()
    dry_run = not args.apply
    sys.exit(asyncio.run(main(dry_run)))
