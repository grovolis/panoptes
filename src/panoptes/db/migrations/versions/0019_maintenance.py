"""container start times, what a host says of itself, and the maintenance windows

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-30
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The issues' own columns before this revision, in the order they were made.
KEPT = (
    "id, source_id, stream_id, kind, key, title, level, hard_rule, status, flapping,"
    " during_learning, first_seen_ms, last_seen_ms, count, baseline_per_hour,"
    " episode_started_ms, resolved_ms, escalated_ms, clear_runs, returns, muted_until_ms, pin,"
    " severity, verdict, triaged_ms, topic"
)

OLD_INDEXES = (
    "ix_issues_lower_topic",
    "ux_issues_source_kind_key",
    "ux_issues_stream_kind_key",
    "ix_issues_stream_id",
    "ix_issues_status",
    "ix_issues_source_id_stream_id_key",
)


def _issues_table(name: str, *, maintenance: bool) -> None:
    columns: list[sa.Column[Any]] = [
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("stream_id", sa.Integer()),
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
        sa.Column("severity", sa.Text()),
        sa.Column("verdict", sa.JSON()),
        sa.Column("triaged_ms", sa.BigInteger()),
        sa.Column("topic", sa.Text()),
    ]
    constraints: list[sa.ForeignKeyConstraint] = [
        sa.ForeignKeyConstraint(["source_id"], ["sources.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["stream_id"], ["streams.id"], ondelete="CASCADE"),
    ]
    if maintenance:
        columns += [
            sa.Column("maintenance_id", sa.Integer()),
            sa.Column("maintenance_alert", sa.Boolean(), nullable=False, server_default=sa.false()),
        ]
        constraints.append(
            sa.ForeignKeyConstraint(
                ["maintenance_id"], ["maintenance_windows.id"], ondelete="SET NULL"
            )
        )
    op.create_table(name, *columns, *constraints, sqlite_autoincrement=True)


def _remake_issues(*, maintenance: bool) -> None:
    """Make the issues table again with or without the two maintenance columns.

    SQLite cannot add a foreign key to a column in place that a reader sees as one, nor drop a
    column a foreign key names, so the table is built anew and its rows copied over. The migration
    runs with foreign keys off, so the tables that refer to the issues keep their rows while the
    old one is dropped, and the indexes are written again by hand because a rebuild by Alembic
    forgets partial and expression ones and the table's AUTOINCREMENT.
    """
    for name in (*OLD_INDEXES, "ix_issues_maintenance_id"):
        op.execute(f"DROP INDEX IF EXISTS {name}")
    _issues_table("issues_next", maintenance=maintenance)
    op.execute(f"INSERT INTO issues_next ({KEPT}) SELECT {KEPT} FROM issues")  # noqa: S608
    # AUTOINCREMENT keeps its own count of the highest id given out, which the copy would reset
    # to the highest id left.
    op.execute("DELETE FROM sqlite_sequence WHERE name = 'issues_next'")
    op.execute(
        "INSERT INTO sqlite_sequence (name, seq)"
        " SELECT 'issues_next', seq FROM sqlite_sequence WHERE name = 'issues'"
    )
    op.drop_table("issues")
    op.rename_table("issues_next", "issues")
    op.create_index(
        "ix_issues_source_id_stream_id_key", "issues", ["source_id", "stream_id", "key"]
    )
    op.create_index("ix_issues_status", "issues", ["status"])
    op.create_index("ix_issues_stream_id", "issues", ["stream_id"])
    op.create_index(
        "ux_issues_stream_kind_key",
        "issues",
        ["source_id", "stream_id", "kind", "key"],
        unique=True,
        sqlite_where=sa.text("stream_id IS NOT NULL"),
    )
    op.create_index(
        "ux_issues_source_kind_key",
        "issues",
        ["source_id", "kind", "key"],
        unique=True,
        sqlite_where=sa.text("stream_id IS NULL"),
    )
    op.create_index("ix_issues_lower_topic", "issues", [sa.text("lower(topic)")])
    if maintenance:
        op.create_index("ix_issues_maintenance_id", "issues", ["maintenance_id"])


def upgrade() -> None:
    op.add_column("streams", sa.Column("started_ms", sa.BigInteger()))
    op.add_column("sources", sa.Column("facts", sa.JSON()))
    op.create_table(
        "maintenance_windows",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("start_ms", sa.BigInteger(), nullable=False),
        sa.Column("end_ms", sa.BigInteger(), nullable=False),
        sa.Column("limit_ms", sa.BigInteger(), nullable=False),
        sa.Column("settled_ms", sa.BigInteger()),
        sa.Column(
            "notification_id",
            sa.Integer(),
            sa.ForeignKey("notifications.id", ondelete="SET NULL"),
        ),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_maintenance_windows_notification_id", "maintenance_windows", ["notification_id"]
    )
    op.create_table(
        "maintenance_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "window_id",
            sa.Integer(),
            sa.ForeignKey("maintenance_windows.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("stream_id", sa.Integer(), sa.ForeignKey("streams.id", ondelete="CASCADE")),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("at_ms", sa.BigInteger(), nullable=False),
        sa.Column("detected_ms", sa.BigInteger(), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False, server_default="{}"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_maintenance_events_window_id", "maintenance_events", ["window_id"])
    op.create_index("ix_maintenance_events_source_id", "maintenance_events", ["source_id"])
    op.create_index("ix_maintenance_events_stream_id", "maintenance_events", ["stream_id"])
    _remake_issues(maintenance=True)


def downgrade() -> None:
    _remake_issues(maintenance=False)
    for name in ("window_id", "source_id", "stream_id"):
        op.drop_index(f"ix_maintenance_events_{name}", table_name="maintenance_events")
    op.drop_table("maintenance_events")
    op.drop_index("ix_maintenance_windows_notification_id", table_name="maintenance_windows")
    op.drop_table("maintenance_windows")
    op.drop_column("sources", "facts")
    op.drop_column("streams", "started_ms")
