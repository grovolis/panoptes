"""several hosts lost in one pass, told as one story

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "network_drops",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("since_ms", sa.BigInteger(), nullable=False),
        sa.Column("start_ms", sa.BigInteger(), nullable=False),
        sa.Column("end_ms", sa.BigInteger()),
        sa.Column("settled_ms", sa.BigInteger()),
        sa.Column(
            "story_id",
            sa.Integer(),
            sa.ForeignKey("stories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "notification_id",
            sa.Integer(),
            sa.ForeignKey("notifications.id", ondelete="SET NULL"),
        ),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_network_drops_story_id", "network_drops", ["story_id"], unique=True)
    op.create_index("ix_network_drops_notification_id", "network_drops", ["notification_id"])
    op.create_table(
        "network_drop_hosts",
        sa.Column(
            "drop_id",
            sa.Integer(),
            sa.ForeignKey("network_drops.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("back_ms", sa.BigInteger()),
        sa.Column("restarted", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_network_drop_hosts_source_id", "network_drop_hosts", ["source_id"])


def downgrade() -> None:
    # The version before does not know the rule that joined them, so a drop's story goes with it.
    op.execute("DELETE FROM stories WHERE id IN (SELECT story_id FROM network_drops)")
    op.drop_table("network_drop_hosts")
    op.drop_table("network_drops")
