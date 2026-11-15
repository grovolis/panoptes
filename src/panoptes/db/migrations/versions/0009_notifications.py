"""notification channels, the notification log, its deliveries, the alert queue and digests

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "channels",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("alerts", sa.Boolean(), nullable=False),
        sa.Column("digest", sa.Boolean(), nullable=False),
        sa.Column("notices", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("name", name="uq_channels_name"),
        sqlite_autoincrement=True,
    )
    op.create_table(
        "digests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("period_start_ms", sa.BigInteger(), nullable=False),
        sa.Column("period_end_ms", sa.BigInteger(), nullable=False),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column("summary", sa.JSON()),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("counts", sa.JSON(), nullable=False),
        sa.UniqueConstraint("period_end_ms", name="uq_digests_period_end_ms"),
        sqlite_autoincrement=True,
    )
    op.create_table(
        "notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("message", sa.JSON(), nullable=False),
        sa.Column("dedupe_key", sa.Text()),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("sources.id", ondelete="SET NULL")),
        sa.Column("stream_id", sa.Integer(), sa.ForeignKey("streams.id", ondelete="SET NULL")),
        sa.Column("digest_id", sa.Integer(), sa.ForeignKey("digests.id", ondelete="SET NULL")),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ux_notifications_dedupe_key",
        "notifications",
        ["dedupe_key"],
        unique=True,
        sqlite_where=sa.text("dedupe_key IS NOT NULL"),
    )
    op.create_index("ix_notifications_kind_created_ms", "notifications", ["kind", "created_ms"])
    op.create_index("ix_notifications_source_id", "notifications", ["source_id"])
    op.create_index("ix_notifications_stream_id", "notifications", ["stream_id"])
    op.create_index("ix_notifications_digest_id", "notifications", ["digest_id"])
    op.create_table(
        "notification_issues",
        sa.Column(
            "notification_id",
            sa.Integer(),
            sa.ForeignKey("notifications.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "issue_id",
            sa.Integer(),
            sa.ForeignKey("issues.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("role", sa.Text(), nullable=False),
    )
    op.create_index("ix_notification_issues_issue_id", "notification_issues", ["issue_id"])
    op.create_table(
        "deliveries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "notification_id",
            sa.Integer(),
            sa.ForeignKey("notifications.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("channel_id", sa.Integer(), sa.ForeignKey("channels.id", ondelete="SET NULL")),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_ms", sa.BigInteger()),
        sa.Column("claimed_until_ms", sa.BigInteger()),
        sa.Column("last_attempt_ms", sa.BigInteger()),
        sa.Column("sent_ms", sa.BigInteger()),
        sa.Column("error", sa.Text()),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_deliveries_status_next_attempt_ms", "deliveries", ["status", "next_attempt_ms"]
    )
    op.create_index("ix_deliveries_notification_id", "deliveries", ["notification_id"])
    op.create_index("ix_deliveries_channel_id", "deliveries", ["channel_id"])
    op.create_table(
        "alert_queue",
        sa.Column(
            "issue_id",
            sa.Integer(),
            sa.ForeignKey("issues.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("queued_ms", sa.BigInteger(), nullable=False),
        sa.Column("held_since_ms", sa.BigInteger()),
    )


def downgrade() -> None:
    op.drop_table("alert_queue")
    op.drop_index("ix_deliveries_channel_id", "deliveries")
    op.drop_index("ix_deliveries_notification_id", "deliveries")
    op.drop_index("ix_deliveries_status_next_attempt_ms", "deliveries")
    op.drop_table("deliveries")
    op.drop_index("ix_notification_issues_issue_id", "notification_issues")
    op.drop_table("notification_issues")
    op.drop_index("ix_notifications_digest_id", "notifications")
    op.drop_index("ix_notifications_stream_id", "notifications")
    op.drop_index("ix_notifications_source_id", "notifications")
    op.drop_index("ix_notifications_kind_created_ms", "notifications")
    op.drop_index("ux_notifications_dedupe_key", "notifications")
    op.drop_table("notifications")
    op.drop_table("digests")
    op.drop_table("channels")
