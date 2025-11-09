"""Add beta (hedge ratio) column to active_pairs table.

Revision ID: 0003
Revises: 0002
Create Date: 2025-11-09

Adds beta column to track hedge ratio between pairs for proper position sizing.
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Execute migration upgrade."""
    # Add beta column to active_pairs table
    op.add_column(
        "active_pairs",
        sa.Column(
            "beta",
            sa.Numeric(10, 6),
            nullable=True,
            comment="Hedge ratio (beta) at entry: symbol1_price = beta * symbol2_price",
        ),
        schema="trading",
    )


def downgrade() -> None:
    """Execute migration downgrade."""
    # Remove beta column
    op.drop_column("active_pairs", "beta", schema="trading")
