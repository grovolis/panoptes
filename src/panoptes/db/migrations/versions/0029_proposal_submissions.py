"""proposal submissions: what assistants proposed, kept apart from the suggestions it made

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "proposal_submissions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("grant_id", sa.Integer(), sa.ForeignKey("grants.id", ondelete="SET NULL")),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("at_ms", sa.BigInteger(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_proposal_submissions_at_ms", "proposal_submissions", ["at_ms"])
    op.create_index("ix_proposal_submissions_grant_id", "proposal_submissions", ["grant_id"])


def downgrade() -> None:
    # Lost: the count of what assistants proposed today. The version before knows neither an undone
    # proposal nor how to apply an open one, so both are kept as expired.
    op.execute(
        "UPDATE suggestions SET status = 'expired', revision = revision + 1,"
        " decided_ms = coalesce(decided_ms, created_ms)"
        " WHERE kind LIKE 'mcp\\_%' ESCAPE '\\' AND status IN ('open', 'undone')"
    )
    op.drop_index("ix_proposal_submissions_grant_id", table_name="proposal_submissions")
    op.drop_index("ix_proposal_submissions_at_ms", table_name="proposal_submissions")
    op.drop_table("proposal_submissions")
