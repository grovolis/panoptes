"""one issue for each key of a stream, or of a source as a whole

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Only runs that both missed the lease can have made two issues for one key. The oldest has
    # always been the one a run finds; a later one keeps its rows under a key with its id added,
    # which no fingerprint or observation can take.
    op.execute(
        "UPDATE issues SET key = key || '#' || id WHERE id NOT IN ("
        "SELECT min(id) FROM issues GROUP BY source_id, coalesce(stream_id, -1), kind, key)"
    )
    op.create_index(
        "ux_issues_stream_kind_key",
        "issues",
        ["source_id", "stream_id", "kind", "key"],
        unique=True,
        sqlite_where=sa.text("stream_id IS NOT NULL"),
    )
    op.create_index(
        "ux_issues_source_kind_key",
        "issues",
        ["source_id", "kind", "key"],
        unique=True,
        sqlite_where=sa.text("stream_id IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ux_issues_source_kind_key", "issues")
    op.drop_index("ux_issues_stream_kind_key", "issues")
