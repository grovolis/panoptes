"""the owner's watches, which raise what Panoptes would keep quiet

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "watches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("sources.id", ondelete="CASCADE")),
        sa.Column("stream_id", sa.Integer(), sa.ForeignKey("streams.id", ondelete="CASCADE")),
        sa.Column("kind", sa.Text()),
        sa.Column("key", sa.Text()),
        sa.Column("topic", sa.Text()),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("loud", sa.Text(), nullable=False),
        sa.Column("cadence", sa.Text(), nullable=False),
        sa.Column("every_minutes", sa.Integer()),
        sa.Column("through_quiet", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reason", sa.Text()),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("from_issue_id", sa.Integer(), sa.ForeignKey("issues.id", ondelete="SET NULL")),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("changed_ms", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "(scope = 'issue' AND source_id IS NOT NULL AND kind IS NOT NULL AND key IS NOT NULL"
            " AND topic IS NULL)"
            " OR (scope = 'topic_host' AND source_id IS NOT NULL AND stream_id IS NULL"
            " AND kind IS NULL AND key IS NULL AND topic IS NOT NULL)"
            " OR (scope = 'topic' AND source_id IS NULL AND stream_id IS NULL"
            " AND kind IS NULL AND key IS NULL AND topic IS NOT NULL)"
            " OR (scope = 'stream' AND source_id IS NOT NULL AND stream_id IS NOT NULL"
            " AND kind IS NULL AND key IS NULL AND topic IS NULL)",
            name="ck_watches_scope",
        ),
        sa.CheckConstraint(
            "(every_minutes IS NOT NULL) = (cadence IN ('again', 'lasts', 'escalate'))",
            name="ck_watches_every",
        ),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_watches_source_id", "watches", ["source_id"])
    op.create_index("ix_watches_stream_id", "watches", ["stream_id"])
    op.create_index("ix_watches_from_issue_id", "watches", ["from_issue_id"])
    op.create_index("ix_watches_lower_topic", "watches", [sa.text("lower(topic)")])


def downgrade() -> None:
    # Lost: the owner's watches. What they raised keeps the severity it was given until its
    # next verdict.
    op.drop_index("ix_watches_lower_topic", table_name="watches")
    op.drop_index("ix_watches_from_issue_id", table_name="watches")
    op.drop_index("ix_watches_stream_id", table_name="watches")
    op.drop_index("ix_watches_source_id", table_name="watches")
    op.drop_table("watches")
