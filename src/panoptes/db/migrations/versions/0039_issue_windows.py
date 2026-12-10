"""the lines kept around the first line of an issue that began

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _fk(target: str) -> sa.ForeignKey:
    return sa.ForeignKey(target, ondelete="CASCADE")


def upgrade() -> None:
    op.create_table(
        "issue_windows",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("issue_id", sa.Integer(), _fk("issues.id"), nullable=False),
        sa.Column("stream_id", sa.Integer(), _fk("streams.id"), nullable=False),
        sa.Column("onset_ms", sa.BigInteger(), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("before", sa.Integer(), nullable=False),
        sa.Column("after", sa.Integer(), nullable=False),
        sa.Column("last_ms", sa.BigInteger(), nullable=False),
        sa.Column("open_until_ms", sa.BigInteger()),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_issue_windows_issue_id", "issue_windows", ["issue_id"])
    op.create_index(
        "ix_issue_windows_stream_id_open_until_ms",
        "issue_windows",
        ["stream_id", "open_until_ms"],
    )


def downgrade() -> None:
    # Lost: the lines kept around each beginning; the issues and their samples stay.
    op.drop_index("ix_issue_windows_stream_id_open_until_ms", table_name="issue_windows")
    op.drop_index("ix_issue_windows_issue_id", table_name="issue_windows")
    op.drop_table("issue_windows")
