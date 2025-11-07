"""Create active_pairs table for pair position tracking.

Revision ID: 0002
Revises: 0001
Create Date: 2025-11-07

Implements atomic pairs trading with single active pair constraint.
Tracks both legs of pair trades with full audit trail.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Execute migration upgrade."""
    # Create active_pairs table for tracking open pair positions
    op.create_table(
        "active_pairs",
        sa.Column(
            "id", sa.Integer, primary_key=True, autoincrement=True, nullable=False
        ),
        sa.Column(
            "pair_id",
            UUID(as_uuid=True),
            nullable=False,
            unique=True,
            comment="Unique identifier for this pair trade",
        ),
        sa.Column(
            "symbol1",
            sa.VARCHAR(20),
            nullable=False,
            comment="First symbol in pair (e.g., BTCUSDT)",
        ),
        sa.Column(
            "symbol2",
            sa.VARCHAR(20),
            nullable=False,
            comment="Second symbol in pair (e.g., ETHUSDT)",
        ),
        # Leg 1 details
        sa.Column(
            "leg1_side",
            sa.VARCHAR(4),
            nullable=False,
            comment="Leg 1 trade side: BUY or SELL",
        ),
        sa.Column(
            "leg1_quantity",
            sa.Numeric(20, 8),
            nullable=False,
            comment="Leg 1 quantity traded",
        ),
        sa.Column(
            "leg1_price",
            sa.Numeric(20, 8),
            nullable=False,
            comment="Leg 1 fill price",
        ),
        sa.Column(
            "leg1_order_id",
            sa.VARCHAR(50),
            nullable=True,
            comment="Leg 1 exchange order ID",
        ),
        sa.Column(
            "leg1_client_order_id",
            sa.VARCHAR(50),
            nullable=True,
            comment="Leg 1 client order ID for idempotency",
        ),
        # Leg 2 details
        sa.Column(
            "leg2_side",
            sa.VARCHAR(4),
            nullable=False,
            comment="Leg 2 trade side: BUY or SELL",
        ),
        sa.Column(
            "leg2_quantity",
            sa.Numeric(20, 8),
            nullable=False,
            comment="Leg 2 quantity traded",
        ),
        sa.Column(
            "leg2_price",
            sa.Numeric(20, 8),
            nullable=False,
            comment="Leg 2 fill price",
        ),
        sa.Column(
            "leg2_order_id",
            sa.VARCHAR(50),
            nullable=True,
            comment="Leg 2 exchange order ID",
        ),
        sa.Column(
            "leg2_client_order_id",
            sa.VARCHAR(50),
            nullable=True,
            comment="Leg 2 client order ID for idempotency",
        ),
        # Entry metadata
        sa.Column(
            "entry_time",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
            comment="When pair was opened",
        ),
        sa.Column(
            "z_score_entry",
            sa.Numeric(10, 6),
            nullable=False,
            comment="Z-score at entry time",
        ),
        sa.Column(
            "correlation_entry",
            sa.Numeric(10, 6),
            nullable=True,
            comment="Correlation coefficient at entry",
        ),
        # Exit metadata
        sa.Column(
            "exit_time",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="When pair was closed",
        ),
        sa.Column(
            "z_score_exit",
            sa.Numeric(10, 6),
            nullable=True,
            comment="Z-score at exit time",
        ),
        sa.Column(
            "exit_reason",
            sa.VARCHAR(50),
            nullable=True,
            comment="Reason for exit: MEAN_REVERSION, TIMEOUT, STOP_LOSS",
        ),
        # Status and P&L
        sa.Column(
            "status",
            sa.VARCHAR(20),
            nullable=False,
            server_default="OPEN",
            comment="Pair status: OPEN, CLOSING, CLOSED, FAILED",
        ),
        sa.Column(
            "realized_pnl",
            sa.Numeric(20, 8),
            nullable=True,
            comment="Realized P&L when pair closed",
        ),
        sa.Column(
            "strategy",
            sa.VARCHAR(50),
            nullable=False,
            server_default="pairs_trading",
            comment="Strategy that created this pair",
        ),
        sa.Column(
            "session_id",
            UUID(as_uuid=True),
            nullable=True,
            comment="Trading session ID",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
            nullable=False,
        ),
        # Constraints
        sa.CheckConstraint(
            "leg1_side IN ('BUY', 'SELL')", name="check_leg1_side_valid"
        ),
        sa.CheckConstraint(
            "leg2_side IN ('BUY', 'SELL')", name="check_leg2_side_valid"
        ),
        sa.CheckConstraint(
            "status IN ('OPEN', 'CLOSING', 'CLOSED', 'FAILED')",
            name="check_status_valid",
        ),
        sa.CheckConstraint(
            "exit_reason IS NULL OR exit_reason IN ('MEAN_REVERSION', 'TIMEOUT', 'STOP_LOSS', 'MANUAL')",
            name="check_exit_reason_valid",
        ),
        schema="trading",
    )

    # CRITICAL: Create partial unique index for one active pair at a time per symbol pair
    op.create_index(
        "uq_one_active_pair_per_symbols",
        "active_pairs",
        ["symbol1", "symbol2", "status"],
        unique=True,
        schema="trading",
        postgresql_where=sa.text("status = 'OPEN'"),
    )

    # Create indexes for performance
    op.create_index(
        "idx_active_pairs_pair_id",
        "active_pairs",
        ["pair_id"],
        unique=True,
        schema="trading",
    )
    op.create_index(
        "idx_active_pairs_status",
        "active_pairs",
        ["status"],
        schema="trading",
    )
    op.create_index(
        "idx_active_pairs_entry_time",
        "active_pairs",
        [sa.desc("entry_time")],
        schema="trading",
    )
    op.create_index(
        "idx_active_pairs_symbols",
        "active_pairs",
        ["symbol1", "symbol2"],
        schema="trading",
    )

    # Add correlation_id to trades table for linking legs to pairs
    op.add_column(
        "trades",
        sa.Column(
            "correlation_id",
            sa.VARCHAR(100),
            nullable=True,
            comment="Links trade to signal/pair (pair_id for pair trades)",
        ),
        schema="trading",
    )
    op.create_index(
        "idx_trades_correlation_id",
        "trades",
        ["correlation_id"],
        schema="trading",
    )


def downgrade() -> None:
    """Execute migration downgrade."""
    # Drop indexes first
    op.drop_index("idx_trades_correlation_id", table_name="trades", schema="trading")
    op.drop_index(
        "uq_one_active_pair_per_symbols", table_name="active_pairs", schema="trading"
    )
    op.drop_index(
        "idx_active_pairs_symbols", table_name="active_pairs", schema="trading"
    )
    op.drop_index(
        "idx_active_pairs_entry_time", table_name="active_pairs", schema="trading"
    )
    op.drop_index(
        "idx_active_pairs_status", table_name="active_pairs", schema="trading"
    )
    op.drop_index(
        "idx_active_pairs_pair_id", table_name="active_pairs", schema="trading"
    )

    # Drop column from trades table
    op.drop_column("trades", "correlation_id", schema="trading")

    # Drop active_pairs table
    op.drop_table("active_pairs", schema="trading")
