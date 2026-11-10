"""the tables the watcher needs

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sources",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("learning_until_ms", sa.BigInteger(), nullable=False),
        sa.Column("last_ok_ms", sa.BigInteger()),
        sa.Column("unreachable_since_ms", sa.BigInteger()),
        sa.Column("last_error", sa.Text()),
        sqlite_autoincrement=True,
    )

    op.create_table(
        "streams",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("container_id", sa.Text(), nullable=False),
        sa.Column("image", sa.Text(), nullable=False),
        sa.Column("image_id", sa.Text(), nullable=False),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("log_driver", sa.Text(), nullable=False),
        sa.Column("logs_available", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("ignored", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("health", sa.Text()),
        sa.Column("restart_count", sa.Integer(), nullable=False),
        sa.Column("restart_samples", sa.JSON(), nullable=False),
        sa.Column("unhealthy_since_ms", sa.BigInteger()),
        sa.Column("finished_ms", sa.BigInteger()),
        sa.Column("first_seen_ms", sa.BigInteger(), nullable=False),
        sa.Column("last_listed_ms", sa.BigInteger(), nullable=False),
        sa.Column("gone", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("checkpoint_ns", sa.BigInteger()),
        sa.Column("last_event_ms", sa.BigInteger()),
        sa.Column("last_error", sa.Text()),
        sa.UniqueConstraint("source_id", "key", name="uq_streams_source_id_key"),
        sqlite_autoincrement=True,
    )

    op.create_table(
        "stream_hours",
        sa.Column(
            "stream_id",
            sa.Integer(),
            sa.ForeignKey("streams.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("hour_ms", sa.BigInteger(), primary_key=True),
        sa.Column("events", sa.Integer(), nullable=False),
        sa.Column("candidates", sa.Integer(), nullable=False),
    )

    op.create_table(
        "stream_changes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "stream_id",
            sa.Integer(),
            sa.ForeignKey("streams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("at_ms", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_stream_changes_stream_id", "stream_changes", ["stream_id"])

    op.create_table(
        "patterns",
        sa.Column(
            "stream_id",
            sa.Integer(),
            sa.ForeignKey("streams.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("fingerprint", sa.String(32), primary_key=True),
        sa.Column("level", sa.Integer()),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("first_seen_ms", sa.BigInteger(), nullable=False),
        sa.Column("last_seen_ms", sa.BigInteger(), nullable=False),
    )

    op.create_table(
        "issues",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("stream_id", sa.Integer(), sa.ForeignKey("streams.id", ondelete="CASCADE")),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("level", sa.Integer()),
        sa.Column("hard_rule", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("flapping", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("during_learning", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("first_seen_ms", sa.BigInteger(), nullable=False),
        sa.Column("last_seen_ms", sa.BigInteger(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("baseline_per_hour", sa.Float()),
        sa.Column("episode_started_ms", sa.BigInteger(), nullable=False),
        sa.Column("resolved_ms", sa.BigInteger()),
        sa.Column("escalated_ms", sa.BigInteger()),
        sa.Column("clear_runs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("returns", sa.JSON(), nullable=False),
        sa.Column("muted_until_ms", sa.BigInteger()),
        sa.Column("pin", sa.Text()),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_issues_source_id_stream_id_key", "issues", ["source_id", "stream_id", "key"]
    )
    op.create_index("ix_issues_status", "issues", ["status"])
    op.create_index("ix_issues_stream_id", "issues", ["stream_id"])

    op.create_table(
        "issue_hours",
        sa.Column(
            "issue_id",
            sa.Integer(),
            sa.ForeignKey("issues.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("hour_ms", sa.BigInteger(), primary_key=True),
        sa.Column("count", sa.Integer(), nullable=False),
    )

    op.create_table(
        "issue_samples",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "issue_id",
            sa.Integer(),
            sa.ForeignKey("issues.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("at_ms", sa.BigInteger(), nullable=False),
        sa.Column("slot", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_issue_samples_issue_id", "issue_samples", ["issue_id"])

    op.create_table(
        "issue_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "issue_id",
            sa.Integer(),
            sa.ForeignKey("issues.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("at_ms", sa.BigInteger(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_issue_events_issue_id", "issue_events", ["issue_id"])

    op.create_table(
        "runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("started_ms", sa.BigInteger(), nullable=False),
        sa.Column("finished_ms", sa.BigInteger()),
        sa.Column("events_read", sa.Integer(), nullable=False),
        sa.Column("candidates", sa.Integer(), nullable=False),
        sa.Column("patterns", sa.Integer(), nullable=False),
        sa.Column("known_or_ignored", sa.Integer(), nullable=False),
        sa.Column("new_issues", sa.Integer(), nullable=False),
        sa.Column("truncated_streams", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text()),
        sqlite_autoincrement=True,
    )

    op.create_table(
        "ignore_rules",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("stream_id", sa.Integer(), sa.ForeignKey("streams.id", ondelete="CASCADE")),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_ignore_rules_stream_id", "ignore_rules", ["stream_id"])

    op.create_table(
        "settings",
        sa.Column("key", sa.Text(), primary_key=True),
        sa.Column("value", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("settings")
    op.drop_index("ix_ignore_rules_stream_id", table_name="ignore_rules")
    op.drop_table("ignore_rules")
    op.drop_table("runs")
    op.drop_index("ix_issue_events_issue_id", table_name="issue_events")
    op.drop_table("issue_events")
    op.drop_index("ix_issue_samples_issue_id", table_name="issue_samples")
    op.drop_table("issue_samples")
    op.drop_table("issue_hours")
    op.drop_index("ix_issues_stream_id", table_name="issues")
    op.drop_index("ix_issues_status", table_name="issues")
    op.drop_index("ix_issues_source_id_stream_id_key", table_name="issues")
    op.drop_table("issues")
    op.drop_table("patterns")
    op.drop_index("ix_stream_changes_stream_id", table_name="stream_changes")
    op.drop_table("stream_changes")
    op.drop_table("stream_hours")
    op.drop_table("streams")
    op.drop_table("sources")
