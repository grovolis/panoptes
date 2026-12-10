"""the weekly sample of what was judged noise, for the owner to check

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "spot_checks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("week", sa.Text(), nullable=False),
        sa.Column(
            "issue_id",
            sa.Integer(),
            sa.ForeignKey("issues.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("told_ms", sa.BigInteger()),
        sa.Column("answer", sa.Text()),
        sa.Column("answered_ms", sa.BigInteger()),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_spot_checks_week", "spot_checks", ["week"])
    op.create_index("ix_spot_checks_issue_id", "spot_checks", ["issue_id"])


def downgrade() -> None:
    # Lost: the samples and what the owner said of each. A pin an answer set stays, as the
    # owner's own.
    op.drop_index("ix_spot_checks_issue_id", table_name="spot_checks")
    op.drop_index("ix_spot_checks_week", table_name="spot_checks")
    op.drop_table("spot_checks")
