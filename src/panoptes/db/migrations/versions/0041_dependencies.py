"""the hosts that depend on other hosts, as the owner said or accepted

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "dependencies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "on_source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column(
            "suggestion_id",
            sa.Integer(),
            sa.ForeignKey("suggestions.id", ondelete="SET NULL"),
        ),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("source_id != on_source_id", name="ck_dependencies_two_hosts"),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ux_dependencies_pair", "dependencies", ["source_id", "on_source_id"], unique=True
    )
    op.create_index("ix_dependencies_on_source_id", "dependencies", ["on_source_id"])
    op.create_index("ix_dependencies_suggestion_id", "dependencies", ["suggestion_id"])


def downgrade() -> None:
    # Lost: which hosts depend on which; stories join and are told by names alone again.
    op.drop_index("ix_dependencies_suggestion_id", table_name="dependencies")
    op.drop_index("ix_dependencies_on_source_id", table_name="dependencies")
    op.drop_index("ux_dependencies_pair", table_name="dependencies")
    op.drop_table("dependencies")
