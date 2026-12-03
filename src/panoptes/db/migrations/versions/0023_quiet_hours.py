"""quiet hours, the hours a stream is read whole, and the issues they hold

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-03
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The issues' own columns before this revision, in the order they were made.
KEPT = (
    "id, source_id, stream_id, kind, key, title, level, hard_rule, status, flapping,"
    " during_learning, first_seen_ms, last_seen_ms, count, baseline_per_hour,"
    " episode_started_ms, resolved_ms, escalated_ms, clear_runs, returns, muted_until_ms, pin,"
    " severity, verdict, triaged_ms, topic, maintenance_id, maintenance_alert"
)

INDEXES = (
    "ix_issues_lower_topic",
    "ux_issues_source_kind_key",
    "ux_issues_stream_kind_key",
    "ix_issues_stream_id",
    "ix_issues_status",
    "ix_issues_source_id_stream_id_key",
    "ix_issues_maintenance_id",
    "ix_issues_quiet_hours_id",
)


def _issues_table(name: str, *, quiet: bool) -> None:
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
        sa.Column("maintenance_id", sa.Integer()),
        sa.Column("maintenance_alert", sa.Boolean(), nullable=False, server_default=sa.false()),
    ]
    constraints = [
        sa.ForeignKeyConstraint(["source_id"], ["sources.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["stream_id"], ["streams.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["maintenance_id"], ["maintenance_windows.id"], ondelete="SET NULL"
        ),
    ]
    if quiet:
        columns += [
            sa.Column("quiet_hours_id", sa.Integer()),
            sa.Column("quiet_until_ms", sa.BigInteger()),
        ]
        constraints.append(
            sa.ForeignKeyConstraint(["quiet_hours_id"], ["quiet_hours.id"], ondelete="SET NULL")
        )
    op.create_table(name, *columns, *constraints, sqlite_autoincrement=True)


def _remake_issues(*, quiet: bool) -> None:
    """Make the issues table again with or without the two quiet hours columns.

    SQLite cannot drop a column a foreign key names, and SQLAlchemy cannot read the rule of one
    added to a column in place, so the table is built anew and its rows copied over. The migration
    runs with foreign keys off, so the tables that refer to the issues keep their rows while the
    old one is dropped, and the indexes are written again by hand because a rebuild by Alembic
    forgets partial and expression ones and the table's AUTOINCREMENT.
    """
    for name in INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
    _issues_table("issues_next", quiet=quiet)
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
    op.create_index("ix_issues_maintenance_id", "issues", ["maintenance_id"])
    if quiet:
        op.create_index("ix_issues_quiet_hours_id", "issues", ["quiet_hours_id"])


def upgrade() -> None:
    op.create_table(
        "quiet_hours",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("sources.id", ondelete="CASCADE")),
        sa.Column("stream_id", sa.Integer(), sa.ForeignKey("streams.id", ondelete="CASCADE")),
        sa.Column("weekdays", sa.Integer(), nullable=False),
        sa.Column("start_minute", sa.Integer(), nullable=False),
        sa.Column("minutes", sa.Integer(), nullable=False),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "(source_id IS NULL) != (stream_id IS NULL)", name="ck_quiet_hours_one_scope"
        ),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_quiet_hours_source_id", "quiet_hours", ["source_id"])
    op.create_index("ix_quiet_hours_stream_id", "quiet_hours", ["stream_id"])
    op.create_table(
        "stream_read_hours",
        sa.Column(
            "stream_id",
            sa.Integer(),
            sa.ForeignKey("streams.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("hour_ms", sa.BigInteger(), primary_key=True),
    )
    _remake_issues(quiet=True)
    op.add_column(
        "pending_streams",
        sa.Column("quiet_hours", sa.JSON(), nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    # Lost: the quiet hours, the record of which hours of a stream were read whole, the quiet hours
    # a restore was holding for a stream not listed yet, and which issues the hours were holding.
    # The issues are kept as they were, with their rows and their ids.
    # Rhythm suggestions go too, whatever their status: an upgrade again gives the hours' ids out
    # afresh, and Undo of an accepted one would remove whichever hours then held its id. The mark
    # of when rhythms began keeping history goes with the read hours it vouched for.
    op.execute("DELETE FROM suggestions WHERE kind = 'quiet_hours'")
    op.execute("DELETE FROM settings WHERE key = 'learning.rhythms_since_ms'")
    op.drop_column("pending_streams", "quiet_hours")
    op.drop_table("stream_read_hours")
    _remake_issues(quiet=False)
    op.drop_index("ix_quiet_hours_stream_id", table_name="quiet_hours")
    op.drop_index("ix_quiet_hours_source_id", table_name="quiet_hours")
    op.drop_table("quiet_hours")
