"""Example usage of Position CRUD operations.

This script demonstrates how to use the PositionCRUD class to manage trading positions.
"""

import asyncio

from loguru import logger

from src.data_operations.positions import PositionCRUD
from src.domain import PositionLeg
from src.infra.db import DatabasePool
from src.services.postgres_service import PostgresService
from src.utils.config import DatabaseConfig


async def example_usage():
    """Demonstrate Position CRUD operations."""

    # Initialize database connection
    db_config = DatabaseConfig(
        host="localhost",
        port=5432,
        name="trading_db",
        user="postgres",
        password="postgres",
    )

    db_pool = DatabasePool(db_config)
    await db_pool.initialize()
    postgres_service = PostgresService(db_pool)
    await postgres_service.start()

    # Create CRUD instance
    position_crud = PositionCRUD(postgres_service)

    try:
        # Example 1: Create a new position
        logger.info("=" * 60)
        logger.info("Example 1: Creating a new position")
        logger.info("=" * 60)

        legs = [
            PositionLeg(
                symbol="BTCUSDT",
                side="LONG",
                entry_price=50000.0,
                quantity=0.1,
                unrealized_pnl=0.0,
            ),
            PositionLeg(
                symbol="ETHUSDT",
                side="SHORT",
                entry_price=3000.0,
                quantity=1.0,
                unrealized_pnl=0.0,
            ),
        ]

        position = await position_crud.create(
            strategy_id="pair-strategy-001",
            strategy_type="PAIR_ARBITRAGE",
            legs=legs,
            metadata={"pair": "BTC-ETH", "target_spread": 0.02},
        )

        logger.success(f"Created position: {position.id}")
        logger.info(f"  Strategy: {position.strategy_type}")
        logger.info(f"  Legs: {len(position.legs)}")
        logger.info(f"  Entry time: {position.entry_time}")

        # Example 2: Retrieve position by ID
        logger.info("\n" + "=" * 60)
        logger.info("Example 2: Retrieving position by ID")
        logger.info("=" * 60)

        retrieved = await position_crud.get_by_id(position.id)
        if retrieved:
            logger.success(f"Retrieved position: {retrieved.id}")
            for i, leg in enumerate(retrieved.legs, 1):
                logger.info(
                    f"  Leg {i}: {leg.side} {leg.quantity} {leg.symbol} @ {leg.entry_price}"
                )

        # Example 3: Update PnL
        logger.info("\n" + "=" * 60)
        logger.info("Example 3: Updating PnL")
        logger.info("=" * 60)

        leg_updates = [
            (position.legs[0].id, 100.0, 0.0),  # BTC leg unrealized PnL
            (position.legs[1].id, -50.0, 0.0),  # ETH leg unrealized PnL
        ]

        updated = await position_crud.update_pnl(position.id, leg_updates)
        if updated:
            logger.success(f"Updated PnL for position: {updated.id}")
            logger.info(f"  Total unrealized PnL: ${updated.total_unrealized_pnl:.2f}")

        # Example 4: Get open positions
        logger.info("\n" + "=" * 60)
        logger.info("Example 4: Getting all open positions")
        logger.info("=" * 60)

        open_positions = await position_crud.get_open_positions()
        logger.success(f"Found {len(open_positions)} open position(s)")
        for pos in open_positions:
            logger.info(
                f"  - {pos.id} ({pos.strategy_type}): ${pos.total_unrealized_pnl:.2f}"
            )

        # Example 5: Get positions by strategy
        logger.info("\n" + "=" * 60)
        logger.info("Example 5: Getting positions by strategy")
        logger.info("=" * 60)

        strategy_positions = await position_crud.get_by_strategy("pair-strategy-001")
        logger.success(
            f"Found {len(strategy_positions)} position(s) for strategy 'pair-strategy-001'"
        )

        # Example 6: Get position summary
        logger.info("\n" + "=" * 60)
        logger.info("Example 6: Getting position summary")
        logger.info("=" * 60)

        summary = await position_crud.get_position_summary()
        logger.success("Position Summary:")
        logger.info(f"  Total positions: {summary['total_positions']}")
        logger.info(f"  Open positions: {summary['open_positions']}")
        logger.info(f"  Closed positions: {summary['closed_positions']}")
        logger.info(f"  Failed positions: {summary['failed_positions']}")
        logger.info(f"  Total realized PnL: ${summary['total_realized_pnl']:.2f}")
        logger.info(f"  Total unrealized PnL: ${summary['total_unrealized_pnl']:.2f}")

        # Example 7: Close position
        logger.info("\n" + "=" * 60)
        logger.info("Example 7: Closing position")
        logger.info("=" * 60)

        exit_prices = {
            position.legs[0].id: 51000.0,  # BTC exit price
            position.legs[1].id: 2950.0,  # ETH exit price
        }

        closed = await position_crud.close_position(
            position.id,
            exit_prices=exit_prices,
            status="CLOSED",
        )

        if closed:
            logger.success(f"Closed position: {closed.id}")
            logger.info(f"  Status: {closed.status}")
            logger.info(f"  Entry time: {closed.entry_time}")
            logger.info(f"  Close time: {closed.close_time}")
            logger.info(f"  Total realized PnL: ${closed.total_realized_pnl:.2f}")

            for i, leg in enumerate(closed.legs, 1):
                logger.info(f"  Leg {i}: {leg.side} {leg.symbol}")
                logger.info(f"    Entry: {leg.entry_price} -> Exit: {leg.exit_price}")
                logger.info(f"    Realized PnL: ${leg.realized_pnl:.2f}")

        # Example 8: Final summary
        logger.info("\n" + "=" * 60)
        logger.info("Example 8: Final position summary")
        logger.info("=" * 60)

        final_summary = await position_crud.get_position_summary()
        logger.success("Final Position Summary:")
        logger.info(f"  Total positions: {final_summary['total_positions']}")
        logger.info(f"  Open positions: {final_summary['open_positions']}")
        logger.info(f"  Closed positions: {final_summary['closed_positions']}")
        logger.info(f"  Total realized PnL: ${final_summary['total_realized_pnl']:.2f}")
        logger.info(f"  Average realized PnL: ${final_summary['avg_realized_pnl']:.2f}")

        # Example 9: Delete position (optional - commented out to preserve data)
        # logger.info("\n" + "=" * 60)
        # logger.info("Example 9: Deleting position")
        # logger.info("=" * 60)
        # deleted = await position_crud.delete(position.position_id)
        # if deleted:
        #     logger.success(f"Deleted position: {position.position_id}")

    finally:
        # Clean up
        await postgres_service.stop()
        logger.info("\nDatabase connection closed")


if __name__ == "__main__":
    asyncio.run(example_usage())
