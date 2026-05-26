"""create discovered_pairs table

Revision ID: 005
Revises: 004
Create Date: 2025-05-25

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "005"
down_revision: Union[str, None] = "004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create discovered_pairs table for persisting pair discovery results."""

    op.create_table(
        "discovered_pairs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("symbol_1", sa.String(length=20), nullable=False),
        sa.Column("symbol_2", sa.String(length=20), nullable=False),
        sa.Column("strategy_type", sa.String(length=50), nullable=True),
        sa.Column("correlation", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column("adf_pvalue", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column("half_life_hours", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column("current_zscore", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column("hedge_ratio", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column("avg_spread", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column("discovered_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("lookback_days", sa.Integer(), nullable=False),
        sa.Column("auto_selected", sa.Boolean(), nullable=False, default=False),
        sa.UniqueConstraint("symbol_1", "symbol_2", "strategy_type"),
    )

    op.create_index("idx_discovered_pairs_expiry", "discovered_pairs", ["expires_at"])
    op.create_index(
        "idx_discovered_pairs_strategy", "discovered_pairs", ["strategy_type"]
    )


def downgrade() -> None:
    """Drop discovered_pairs table."""

    op.drop_index("idx_discovered_pairs_strategy", table_name="discovered_pairs")
    op.drop_index("idx_discovered_pairs_expiry", table_name="discovered_pairs")
    op.drop_table("discovered_pairs")
