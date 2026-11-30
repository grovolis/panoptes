"""what a restore needs: streams not listed yet, and the on or off a file asked for

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pending_streams",
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("key", sa.Text(), primary_key=True),
        sa.Column("pin", sa.Text()),
        sa.Column("rules", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.add_column("channels", sa.Column("restore_enabled", sa.Boolean()))
    op.add_column("sources", sa.Column("restore_enabled", sa.Boolean()))


def downgrade() -> None:
    op.drop_column("sources", "restore_enabled")
    op.drop_column("channels", "restore_enabled")
    op.drop_table("pending_streams")
