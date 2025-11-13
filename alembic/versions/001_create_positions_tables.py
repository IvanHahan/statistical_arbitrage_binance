"""create positions tables

Revision ID: 001
Revises:
Create Date: 2025-11-13

"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create positions and position_legs tables."""

    # Create positions table
    op.create_table(
        "positions",
        sa.Column(
            "position_id", sa.String(length=36), primary_key=True, nullable=False
        ),
        sa.Column("strategy_id", sa.String(length=100), nullable=False, index=True),
        sa.Column("strategy_type", sa.String(length=50), nullable=False),
        sa.Column("entry_time", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("close_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, index=True),
        sa.Column(
            "total_realized_pnl",
            sa.Numeric(precision=20, scale=8),
            nullable=False,
            default=0.0,
        ),
        sa.Column(
            "total_unrealized_pnl",
            sa.Numeric(precision=20, scale=8),
            nullable=False,
            default=0.0,
        ),
        sa.Column("metadata", postgresql.JSONB, nullable=False, default={}),
    )

    # Create indexes for positions
    op.create_index(
        "idx_positions_strategy_status", "positions", ["strategy_id", "status"]
    )
    op.create_index("idx_positions_status_entry", "positions", ["status", "entry_time"])

    # Create position_legs table
    op.create_table(
        "position_legs",
        sa.Column("leg_id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("position_id", sa.String(length=36), nullable=False, index=True),
        sa.Column("symbol", sa.String(length=20), nullable=False, index=True),
        sa.Column("side", sa.String(length=10), nullable=False),
        sa.Column("entry_price", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column(
            "exit_price", sa.Numeric(precision=20, scale=8), nullable=False, default=0.0
        ),
        sa.Column(
            "realized_pnl",
            sa.Numeric(precision=20, scale=8),
            nullable=False,
            default=0.0,
        ),
        sa.Column(
            "unrealized_pnl",
            sa.Numeric(precision=20, scale=8),
            nullable=False,
            default=0.0,
        ),
        sa.ForeignKeyConstraint(
            ["position_id"], ["positions.position_id"], ondelete="CASCADE"
        ),
    )

    # Create indexes for position_legs
    op.create_index("idx_position_legs_position", "position_legs", ["position_id"])
    op.create_index("idx_position_legs_symbol", "position_legs", ["symbol"])


def downgrade() -> None:
    """Drop positions and position_legs tables."""

    # Drop indexes first
    op.drop_index("idx_position_legs_symbol", table_name="position_legs")
    op.drop_index("idx_position_legs_position", table_name="position_legs")
    op.drop_index("idx_positions_status_entry", table_name="positions")
    op.drop_index("idx_positions_strategy_status", table_name="positions")

    # Drop tables (legs first due to foreign key)
    op.drop_table("position_legs")
    op.drop_table("positions")
