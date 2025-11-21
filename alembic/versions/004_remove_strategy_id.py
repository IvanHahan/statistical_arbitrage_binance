"""remove strategy_id from positions table

Revision ID: 004
Revises: 003
Create Date: 2025-11-16

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "004"
down_revision: Union[str, None] = "003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Remove strategy_id column and related indexes from positions table."""

    # Drop indexes that reference strategy_id
    op.drop_index("idx_positions_strategy_status", table_name="positions")

    # Drop the strategy_id column
    op.drop_column("positions", "strategy_id")


def downgrade() -> None:
    """Restore strategy_id column and indexes to positions table."""

    # Add strategy_id column back
    op.add_column(
        "positions",
        sa.Column("strategy_id", sa.String(length=100), nullable=False, index=True),
    )

    # Recreate the index
    op.create_index(
        "idx_positions_strategy_status", "positions", ["strategy_id", "status"]
    )
