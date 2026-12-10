"""the owner's conversations with the model about an issue, a story or a topic

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _fk(target: str) -> sa.ForeignKey:
    return sa.ForeignKey(target, ondelete="CASCADE")


def upgrade() -> None:
    op.create_table(
        "conversations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("issue_id", sa.Integer(), _fk("issues.id")),
        sa.Column("story_id", sa.Integer(), _fk("stories.id")),
        sa.Column("source_id", sa.Integer(), _fk("sources.id")),
        sa.Column("topic_key", sa.Text()),
        sa.Column("member_ids", sa.JSON(), nullable=False),
        sa.Column("data", sa.Text(), nullable=False),
        sa.Column("privacy", sa.Text(), nullable=False),
        sa.Column("hidden", sa.JSON(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("updated_ms", sa.BigInteger(), nullable=False),
        sa.Column("closed_ms", sa.BigInteger()),
        sa.Column("turns_used", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_micro", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint(
            "(issue_id IS NOT NULL) + (story_id IS NOT NULL) + (source_id IS NOT NULL) = 1"
            " AND (source_id IS NULL) = (topic_key IS NULL)",
            name="ck_conversations_one_subject",
        ),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_conversations_issue_id", "conversations", ["issue_id"])
    op.create_index("ix_conversations_story_id", "conversations", ["story_id"])
    op.create_index("ix_conversations_source_topic", "conversations", ["source_id", "topic_key"])
    op.create_table(
        "conversation_turns",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("conversation_id", sa.Integer(), _fk("conversations.id"), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("at_ms", sa.BigInteger(), nullable=False),
        sa.Column("call_id", sa.Integer()),
        sa.Column("offer", sa.JSON()),
        sa.Column("offer_state", sa.Text()),
        sa.Column("decided_ms", sa.BigInteger()),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_conversation_turns_conversation_id", "conversation_turns", ["conversation_id"]
    )


def downgrade() -> None:
    # Lost: every conversation and what was said in it. What the owner accepted from one stays,
    # as the owner's own.
    op.drop_index("ix_conversation_turns_conversation_id", table_name="conversation_turns")
    op.drop_table("conversation_turns")
    op.drop_index("ix_conversations_source_topic", table_name="conversations")
    op.drop_index("ix_conversations_story_id", table_name="conversations")
    op.drop_index("ix_conversations_issue_id", table_name="conversations")
    op.drop_table("conversations")
