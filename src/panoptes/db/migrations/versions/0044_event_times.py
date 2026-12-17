"""the times of issues' events and streams' changes, which the timeline reads newest first

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-17
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_issue_events_at_ms", "issue_events", ["at_ms"])
    op.create_index("ix_stream_changes_at_ms", "stream_changes", ["at_ms"])


def downgrade() -> None:
    op.drop_index("ix_stream_changes_at_ms", table_name="stream_changes")
    op.drop_index("ix_issue_events_at_ms", table_name="issue_events")
