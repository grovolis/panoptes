"""the suggestions offered on the Learning page

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FOREIGN_KEYS = ("source_id", "stream_id", "issue_id", "rule_id")


def upgrade() -> None:
    op.create_table(
        "suggestions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("dedupe_key", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("why", sa.Text(), nullable=False),
        sa.Column("proposal", sa.JSON(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("decided_ms", sa.BigInteger()),
        sa.Column("applied", sa.JSON(none_as_null=True)),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("sources.id", ondelete="CASCADE")),
        sa.Column("stream_id", sa.Integer(), sa.ForeignKey("streams.id", ondelete="CASCADE")),
        sa.Column("issue_id", sa.Integer(), sa.ForeignKey("issues.id", ondelete="CASCADE")),
        # SET NULL, so that a suggestion to delete a rule outlives its applier deleting it.
        sa.Column("rule_id", sa.Integer(), sa.ForeignKey("ignore_rules.id", ondelete="SET NULL")),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_suggestions_status_created_ms", "suggestions", ["status", "created_ms"])
    op.create_index(
        "ux_suggestions_open_kind_key",
        "suggestions",
        ["kind", "dedupe_key"],
        unique=True,
        sqlite_where=sa.text("status = 'open'"),
    )
    for column in FOREIGN_KEYS:
        op.create_index(f"ix_suggestions_{column}", "suggestions", [column])


def downgrade() -> None:
    for column in FOREIGN_KEYS:
        op.drop_index(f"ix_suggestions_{column}", table_name="suggestions")
    op.drop_index("ux_suggestions_open_kind_key", table_name="suggestions")
    op.drop_index("ix_suggestions_status_created_ms", table_name="suggestions")
    op.drop_table("suggestions")
