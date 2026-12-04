"""routines: the bursts a stream's lines come in, and the jobs found from them

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Left empty: the first line of each stream and pattern after the upgrade begins its burst.
    for table in ("streams", "patterns"):
        op.add_column(table, sa.Column("burst_start_ms", sa.BigInteger()))
        op.add_column(table, sa.Column("burst_lines", sa.Integer()))
    op.create_table(
        "bursts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "stream_id",
            sa.Integer(),
            sa.ForeignKey("streams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("start_ms", sa.BigInteger(), nullable=False),
        sa.Column("end_ms", sa.BigInteger(), nullable=False),
        sa.Column("lines", sa.Integer(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_bursts_stream_id_fingerprint_start_ms",
        "bursts",
        ["stream_id", "fingerprint", "start_ms"],
    )
    op.create_index("ix_bursts_start_ms", "bursts", ["start_ms"])
    # A restore holds a stream's routines, as it does its quiet hours, until the stream is listed.
    op.add_column(
        "pending_streams",
        sa.Column("routines", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.create_table(
        "routines",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "stream_id",
            sa.Integer(),
            sa.ForeignKey("streams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("members", sa.JSON(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("period_minutes", sa.Integer(), nullable=False),
        sa.Column("weekdays", sa.Integer(), nullable=False),
        sa.Column("phase_minute", sa.Integer(), nullable=False),
        sa.Column("tolerance_minutes", sa.Integer(), nullable=False),
        sa.Column("frame", sa.Text(), nullable=False, server_default="local"),
        sa.Column("learned_offset_minutes", sa.Integer()),
        sa.Column("usual_minutes", sa.Integer(), nullable=False),
        sa.Column("long_minutes", sa.Integer(), nullable=False),
        sa.Column("on_miss", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column(
            "suggestion_id",
            sa.Integer(),
            sa.ForeignKey("suggestions.id", ondelete="SET NULL"),
        ),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("judged_ms", sa.BigInteger()),
        sa.UniqueConstraint("stream_id", "fingerprint", name="uq_routines_stream_id_fingerprint"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_routines_source_id", "routines", ["source_id"])
    op.create_index("ix_routines_suggestion_id", "routines", ["suggestion_id"])
    op.create_table(
        "routine_runs",
        sa.Column(
            "routine_id",
            sa.Integer(),
            sa.ForeignKey("routines.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("slot_ms", sa.BigInteger(), primary_key=True),
        sa.Column("start_ms", sa.BigInteger()),
        sa.Column("end_ms", sa.BigInteger()),
        sa.Column("state", sa.Text(), nullable=False),
    )


def downgrade() -> None:
    # Lost: every routine with its runs, those a restore holds, and the bursts. The routine
    # suggestions go too, as 0023's did, so that no Undo is left naming a routine whose id a later
    # upgrade gives another.
    op.execute("DELETE FROM suggestions WHERE kind = 'routine'")
    op.drop_table("routine_runs")
    op.drop_index("ix_routines_suggestion_id", table_name="routines")
    op.drop_index("ix_routines_source_id", table_name="routines")
    op.drop_table("routines")
    op.drop_column("pending_streams", "routines")
    op.drop_index("ix_bursts_start_ms", table_name="bursts")
    op.drop_index("ix_bursts_stream_id_fingerprint_start_ms", table_name="bursts")
    op.drop_table("bursts")
    for table in ("patterns", "streams"):
        op.drop_column(table, "burst_lines")
        op.drop_column(table, "burst_start_ms")
