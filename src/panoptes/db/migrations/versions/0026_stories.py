"""stories, the issues that began together, and the onset each issue is judged by

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Read by the first pass after the upgrade, which judges the open issues of the last day once so
# that the page has its stories at once, and then removes it.
FIRST_PASS_KEY = "stories:first_pass"  # noqa: S105  (a settings key)


def upgrade() -> None:
    # Added with a default, as SQLite adds a required column only with one, then filled from the
    # latest beginning the issue already records: its episode, or its getting worse since. What
    # began again after a long quiet was not recorded, and is judged by the episode until it next
    # begins. Rebuilding the table instead would have to restate its partial and expression
    # indexes, as 0019 did.
    op.add_column(
        "issues", sa.Column("onset_ms", sa.BigInteger(), nullable=False, server_default="0")
    )
    op.execute(
        "UPDATE issues SET onset_ms = max(episode_started_ms,"
        " coalesce(escalated_ms, episode_started_ms))"
    )
    op.create_index("ix_issues_onset_ms", "issues", ["onset_ms"])
    op.create_table(
        "stories",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("began_ms", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.Text()),
        sa.Column("cause", sa.Text()),
        sa.Column("related", sa.Boolean()),
        sa.Column("written_ms", sa.BigInteger()),
        sa.Column("written_members", sa.Integer()),
        sa.Column("wordings", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tries", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("resolved_ms", sa.BigInteger()),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_stories_resolved_ms", "stories", ["resolved_ms"])
    op.create_table(
        "story_members",
        sa.Column(
            "story_id",
            sa.Integer(),
            sa.ForeignKey("stories.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "issue_id",
            sa.Integer(),
            sa.ForeignKey("issues.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("onset_ms", sa.BigInteger(), primary_key=True),
        sa.Column("joined_by", sa.Text(), nullable=False),
        sa.Column(
            "named_source_id", sa.Integer(), sa.ForeignKey("sources.id", ondelete="SET NULL")
        ),
    )
    op.create_index("ix_story_members_issue_id", "story_members", ["issue_id"])
    op.create_index("ix_story_members_named_source_id", "story_members", ["named_source_id"])
    op.get_bind().execute(
        sa.text("INSERT INTO settings (key, value) VALUES (:key, 'true')"), {"key": FIRST_PASS_KEY}
    )


def downgrade() -> None:
    # Lost: every story and its words, and the onsets, which the issues' other times stand in for.
    op.execute(sa.text("DELETE FROM settings WHERE key = :key").bindparams(key=FIRST_PASS_KEY))
    op.drop_index("ix_story_members_named_source_id", table_name="story_members")
    op.drop_index("ix_story_members_issue_id", table_name="story_members")
    op.drop_table("story_members")
    op.drop_index("ix_stories_resolved_ms", table_name="stories")
    op.drop_table("stories")
    op.drop_index("ix_issues_onset_ms", table_name="issues")
    op.drop_column("issues", "onset_ms")
