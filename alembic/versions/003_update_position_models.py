"""update position models with expected prices and expected pnl

Revision ID: 003
Revises: 002
Create Date: 2025-11-16

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "003"
down_revision: Union[str, None] = "002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Update positions and position_legs tables with new fields."""

    # Update positions table
    # Add total_expected_pnl column
    op.add_column(
        "positions",
        sa.Column(
            "total_expected_pnl",
            sa.Numeric(precision=20, scale=8),
            nullable=False,
            server_default="0.0",
        ),
    )

    # Update position_legs table
    # Add expected_entry_price column
    op.add_column(
        "position_legs",
        sa.Column(
            "expected_entry_price",
            sa.Numeric(precision=20, scale=8),
            nullable=False,
            server_default="0.0",
        ),
    )

    # Add expected_exit_price column
    op.add_column(
        "position_legs",
        sa.Column(
            "expected_exit_price",
            sa.Numeric(precision=20, scale=8),
            nullable=False,
            server_default="0.0",
        ),
    )

    # Add expected_pnl column
    op.add_column(
        "position_legs",
        sa.Column(
            "expected_pnl",
            sa.Numeric(precision=20, scale=8),
            nullable=False,
            server_default="0.0",
        ),
    )


def downgrade() -> None:
    """Revert positions and position_legs tables to previous schema."""

    # Drop columns from position_legs
    op.drop_column("position_legs", "expected_pnl")
    op.drop_column("position_legs", "expected_exit_price")
    op.drop_column("position_legs", "expected_entry_price")

    # Drop column from positions
    op.drop_column("positions", "total_expected_pnl")
