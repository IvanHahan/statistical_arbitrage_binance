"""Create market data schema and hypertables.

Revision ID: 0001
Revises:
Create Date: 2025-11-02

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


async def upgrade() -> None:
    """Execute migration upgrade."""
    # Enable TimescaleDB extension
    await op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")

    # Create trading schema
    await op.execute("CREATE SCHEMA IF NOT EXISTS trading")

    # Market data table (OHLCV)
    await op.create_table(
        "market_data",
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("symbol", sa.VARCHAR(20), nullable=False),
        sa.Column("open", sa.Numeric(20, 8), nullable=False),
        sa.Column("high", sa.Numeric(20, 8), nullable=False),
        sa.Column("low", sa.Numeric(20, 8), nullable=False),
        sa.Column("close", sa.Numeric(20, 8), nullable=False),
        sa.Column("volume", sa.Numeric(20, 8), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema="trading",
    )

    # Create hypertable for time-series optimization
    await op.execute(
        "SELECT create_hypertable('trading.market_data', 'timestamp', if_not_exists => TRUE)"
    )

    # Trades table
    await op.create_table(
        "trades",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "timestamp",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("symbol", sa.VARCHAR(20), nullable=False),
        sa.Column("side", sa.VARCHAR(4), nullable=False),
        sa.Column("quantity", sa.Numeric(20, 8), nullable=False),
        sa.Column("price", sa.Numeric(20, 8), nullable=False),
        sa.Column("commission", sa.Numeric(20, 8), server_default="0"),
        sa.Column("strategy", sa.VARCHAR(50)),
        sa.Column("order_id", sa.VARCHAR(50)),
        sa.Column("session_id", sa.UUID),
        sa.CheckConstraint("side IN ('BUY', 'SELL')", name="check_side"),
        schema="trading",
    )

    # Positions table
    await op.create_table(
        "positions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("symbol", sa.VARCHAR(20), nullable=False, unique=True),
        sa.Column("quantity", sa.Numeric(20, 8), server_default="0"),
        sa.Column("average_price", sa.Numeric(20, 8)),
        sa.Column("unrealized_pnl", sa.Numeric(20, 8), server_default="0"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema="trading",
    )

    # Signals table
    await op.create_table(
        "signals",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "timestamp",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("strategy", sa.VARCHAR(50), nullable=False),
        sa.Column("symbol", sa.VARCHAR(20), nullable=False),
        sa.Column("signal", sa.VARCHAR(10), nullable=False),
        sa.Column("strength", sa.Numeric(5, 4)),
        sa.Column("metadata", sa.JSON),
        sa.Column("session_id", sa.UUID),
        sa.CheckConstraint("signal IN ('BUY', 'SELL', 'HOLD')", name="check_signal"),
        schema="trading",
    )

    # Performance metrics table
    await op.create_table(
        "performance",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("date", sa.Date, nullable=False),
        sa.Column("portfolio_value", sa.Numeric(20, 8), nullable=False),
        sa.Column("daily_pnl", sa.Numeric(20, 8), nullable=False),
        sa.Column("drawdown", sa.Numeric(8, 6)),
        sa.Column("sharpe_ratio", sa.Numeric(8, 6)),
        sa.Column("total_trades", sa.Integer, server_default="0"),
        sa.Column("winning_trades", sa.Integer, server_default="0"),
        sa.Column("session_id", sa.UUID),
        schema="trading",
    )

    # Risk metrics table
    await op.create_table(
        "risk_metrics",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "timestamp",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("var_95", sa.Numeric(20, 8)),
        sa.Column("var_99", sa.Numeric(20, 8)),
        sa.Column("portfolio_exposure", sa.Numeric(8, 6)),
        sa.Column("max_position_size", sa.Numeric(8, 6)),
        sa.Column("correlation_risk", sa.Numeric(8, 6)),
        sa.Column("session_id", sa.UUID),
        schema="trading",
    )

    # Create indexes for performance
    await op.create_index(
        "idx_market_data_symbol_timestamp",
        "market_data",
        ["symbol", sa.desc("timestamp")],
        schema="trading",
    )
    await op.create_index(
        "idx_trades_timestamp", "trades", [sa.desc("timestamp")], schema="trading"
    )
    await op.create_index("idx_trades_symbol", "trades", ["symbol"], schema="trading")
    await op.create_index(
        "idx_signals_timestamp", "signals", [sa.desc("timestamp")], schema="trading"
    )
    await op.create_index(
        "idx_signals_strategy", "signals", ["strategy"], schema="trading"
    )
    await op.create_index(
        "idx_performance_date", "performance", [sa.desc("date")], schema="trading"
    )

    # Create compression policy for market data (compress after 7 days)
    await op.execute(
        "SELECT add_compression_policy('trading.market_data', INTERVAL '7 days', if_not_exists => TRUE)"
    )

    # Create retention policy for market data (keep for 1 year)
    await op.execute(
        "SELECT add_retention_policy('trading.market_data', INTERVAL '1 year', if_not_exists => TRUE)"
    )


async def downgrade() -> None:
    """Execute migration downgrade."""
    # Drop schema and all tables
    await op.execute("DROP SCHEMA IF EXISTS trading CASCADE")
