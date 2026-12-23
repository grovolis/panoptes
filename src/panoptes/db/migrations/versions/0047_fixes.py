"""what the owner says fixed an issue, kept with the resolution it belongs to

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "fixes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "issue_id",
            sa.Integer(),
            sa.ForeignKey("issues.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("resolved_ms", sa.BigInteger(), nullable=False),
        sa.Column("at_ms", sa.BigInteger(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("returned_ms", sa.BigInteger()),
        sa.UniqueConstraint("issue_id", "resolved_ms", name="uq_fixes_issue_id_resolved_ms"),
        sqlite_autoincrement=True,
    )


def downgrade() -> None:
    # Lost: what the owner said fixed each issue.
    op.drop_table("fixes")
