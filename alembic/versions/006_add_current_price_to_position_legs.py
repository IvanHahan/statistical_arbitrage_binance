"""add current_price to position_legs

Revision ID: 006
Revises: 005
Create Date: 2025-11-20

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "006"
down_revision: Union[str, None] = "005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add current_price column to position_legs table."""
    op.add_column(
        "position_legs",
        sa.Column(
            "current_price",
            sa.Numeric(precision=20, scale=8),
            nullable=False,
            server_default="0.0",
        ),
    )


def downgrade() -> None:
    """Remove current_price column from position_legs table."""
    op.drop_column("position_legs", "current_price")
