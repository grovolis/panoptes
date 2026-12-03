"""facts, short notes about the setup for triage to be given

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "facts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("sources.id", ondelete="CASCADE")),
        sa.Column("stream_id", sa.Integer(), sa.ForeignKey("streams.id", ondelete="CASCADE")),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column(
            "suggestion_id", sa.Integer(), sa.ForeignKey("suggestions.id", ondelete="SET NULL")
        ),
        sa.Column("last_used_ms", sa.BigInteger()),
        sa.Column("counted_from_ms", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "stream_id IS NULL OR source_id IS NOT NULL", name="ck_facts_stream_has_source"
        ),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_facts_source_id", "facts", ["source_id"])
    op.create_index("ix_facts_stream_id", "facts", ["stream_id"])
    op.create_index("ix_facts_suggestion_id", "facts", ["suggestion_id"])
    op.add_column(
        "pending_streams",
        sa.Column("facts", sa.JSON(), nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    # Lost: every fact, and the facts a restore was holding for a stream not listed yet. A fact
    # suggestion that was accepted keeps the id of the row it made, which an upgrade again would
    # give to a later fact, so its applied record is cleared: Undo then refuses, where it would
    # otherwise delete whichever fact came to hold that id.
    op.execute(
        "UPDATE suggestions SET applied = NULL"
        " WHERE kind IN ('fact', 'stale_fact') AND status = 'accepted'"
    )
    op.drop_column("pending_streams", "facts")
    op.drop_index("ix_facts_suggestion_id", table_name="facts")
    op.drop_index("ix_facts_stream_id", table_name="facts")
    op.drop_index("ix_facts_source_id", table_name="facts")
    op.drop_table("facts")
