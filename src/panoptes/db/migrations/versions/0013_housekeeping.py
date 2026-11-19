"""when each placeholder was last used, and the spend of months whose calls are pruned

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-19
"""

import time
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("placeholders", sa.Column("last_used_ms", sa.BigInteger()))
    # Every existing placeholder counts as used now, so that none is forgotten before it has had
    # the whole period to be used again.
    op.execute(
        sa.text("UPDATE placeholders SET last_used_ms = :now").bindparams(
            now=time.time_ns() // 1_000_000
        )
    )
    with op.batch_alter_table("placeholders") as batch:
        batch.alter_column("last_used_ms", existing_type=sa.BigInteger(), nullable=False)
    op.create_table(
        "spend_months",
        sa.Column("month", sa.Text(), primary_key=True),
        sa.Column("cost_micro", sa.Integer(), nullable=False),
        sa.Column("tokens", sa.Integer(), nullable=False),
        sa.Column("calls", sa.Integer(), nullable=False),
        sa.Column("unpriced", sa.Boolean(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("spend_months")
    with op.batch_alter_table("placeholders") as batch:
        batch.drop_column("last_used_ms")
