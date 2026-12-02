"""how often each ignore rule matches, and when it last did, and since when a stream's logs
have failed to read

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-02
"""

import time
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = ("matches", "last_matched_ms", "counted_from_ms")


def upgrade() -> None:
    op.add_column(
        "ignore_rules", sa.Column("matches", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column("ignore_rules", sa.Column("last_matched_ms", sa.BigInteger()))
    op.add_column("ignore_rules", sa.Column("counted_from_ms", sa.BigInteger()))
    op.add_column("streams", sa.Column("error_since_ms", sa.BigInteger()))
    # A rule that existed before the counters has no history to read: it is counted from here,
    # so that having matched nothing yet is not mistaken for never matching.
    op.get_bind().execute(
        sa.text("UPDATE ignore_rules SET counted_from_ms = :now"),
        {"now": time.time_ns() // 1_000_000},
    )


def downgrade() -> None:
    # The older code cannot read a lapsed row; as dismissed it is still left alone for 90 days.
    op.execute("UPDATE suggestions SET status = 'dismissed' WHERE status = 'lapsed'")
    op.drop_column("streams", "error_since_ms")
    for column in COLUMNS:
        op.drop_column("ignore_rules", column)
