"""create discovered_baskets table

Revision ID: 007
Revises: 006
Create Date: 2026-06-25

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "007"
down_revision: Union[str, None] = "006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create discovered_baskets table for basket cointegration discovery (ADR-016)."""

    op.create_table(
        "discovered_baskets",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("strategy_type", sa.String(length=50), nullable=False),
        # assets and cointegrating_vector stored as JSONB for flexibility
        # (k=3 today per ADR-016 D2; k=4 future extension needs no migration)
        sa.Column("assets", sa.dialects.postgresql.JSONB(), nullable=False),
        sa.Column(
            "cointegrating_vector", sa.dialects.postgresql.JSONB(), nullable=False
        ),
        sa.Column("spread_mean", sa.Numeric(precision=20, scale=12), nullable=False),
        sa.Column("spread_std", sa.Numeric(precision=20, scale=12), nullable=False),
        sa.Column("half_life_hours", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column("trace_pvalue", sa.Numeric(precision=10, scale=8), nullable=False),
        sa.Column("correlation", sa.Numeric(precision=10, scale=8), nullable=False),
        sa.Column(
            "discovered_at", sa.DateTime(timezone=True), nullable=False, index=True
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("lookback_days", sa.Integer(), nullable=False),
        sa.Column("auto_selected", sa.Boolean(), nullable=False, default=False),
    )

    op.create_index(
        "idx_discovered_baskets_expiry", "discovered_baskets", ["expires_at"]
    )
    op.create_index(
        "idx_discovered_baskets_strategy", "discovered_baskets", ["strategy_type"]
    )


def downgrade() -> None:
    """Drop discovered_baskets table."""

    op.drop_index("idx_discovered_baskets_strategy", table_name="discovered_baskets")
    op.drop_index("idx_discovered_baskets_expiry", table_name="discovered_baskets")
    op.drop_table("discovered_baskets")
