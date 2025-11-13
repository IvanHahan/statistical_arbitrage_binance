"""add status to position_legs

Revision ID: 002
Revises: 001
Create Date: 2025-11-13

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "002"
down_revision: Union[str, None] = "001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add status column to position_legs table."""

    # Add status column with default value 'OPEN'
    op.add_column(
        "position_legs",
        sa.Column(
            "status", sa.String(length=20), nullable=False, server_default="OPEN"
        ),
    )

    # Add check constraint for valid status values
    op.create_check_constraint(
        "ck_position_legs_status", "position_legs", "status IN ('OPEN', 'CLOSED')"
    )


def downgrade() -> None:
    """Remove status column from position_legs table."""

    # Drop check constraint first
    op.drop_constraint("ck_position_legs_status", "position_legs", type_="check")

    # Drop status column
    op.drop_column("position_legs", "status")
