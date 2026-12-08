"""no learning period: each host's first read is its baseline, told in one first look

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-08
"""

import time
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    now_ms = int(time.time() * 1000)
    op.add_column("sources", sa.Column("first_read_ms", sa.BigInteger(), nullable=True))
    op.add_column("sources", sa.Column("first_look_ms", sa.BigInteger(), nullable=True))
    op.add_column("sources", sa.Column("first_reached_ms", sa.BigInteger(), nullable=True))
    op.add_column("sources", sa.Column("first_checked_ms", sa.BigInteger(), nullable=True))
    # A host a pass has read: reached, and with a stream or an issue to show for it. An agent's
    # hello at pairing also marks a host reached, but reads nothing. Kept as a view of its own
    # for the three statements that follow.
    op.execute(
        "CREATE TEMP VIEW read_sources AS SELECT id FROM sources WHERE last_ok_ms IS NOT NULL"
        " AND (EXISTS (SELECT 1 FROM streams WHERE streams.source_id = sources.id)"
        " OR EXISTS (SELECT 1 FROM issues WHERE issues.source_id = sources.id))"
    )
    op.execute(
        "UPDATE sources SET first_reached_ms = last_ok_ms, first_checked_ms = last_ok_ms"
        " WHERE id IN (SELECT id FROM read_sources)"
    )
    # A host whose learning had ended and that has been read was read long ago and has been told
    # about since: its first read is when learning ended, and no first look is owed for issues
    # known for weeks. One never read, as a host still waiting for pairing, keeps both empty.
    op.execute(
        sa.text(
            "UPDATE sources SET first_read_ms = learning_until_ms, first_look_ms = :now"
            " WHERE learning_until_ms <= :now AND id IN (SELECT id FROM read_sources)"
        ).bindparams(now=now_ms)
    )
    # A host still learning that has been read: learning ends now, what it found while learning is
    # its baseline, and its first look is owed once that is judged. One never read keeps both
    # empty, so that its first read is still to come.
    op.execute(
        sa.text(
            "UPDATE sources SET first_read_ms = :now"
            " WHERE learning_until_ms > :now AND id IN (SELECT id FROM read_sources)"
        ).bindparams(now=now_ms)
    )
    op.execute("DROP VIEW read_sources")
    # Plain renames and drops keep the issues table's partial and expression indexes as they are,
    # which a rebuilt table would have to restate.
    op.execute("ALTER TABLE sources DROP COLUMN learning_until_ms")
    op.execute("ALTER TABLE issues RENAME COLUMN during_learning TO baseline")
    op.execute("DELETE FROM settings WHERE key = 'pipeline.learning_days'")


def downgrade() -> None:
    # Lost: the first look's mark, and the length of learning, which goes back to its default.
    # A host not yet read learns from when it was added, as before.
    op.add_column(
        "sources",
        sa.Column("learning_until_ms", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.execute("UPDATE sources SET learning_until_ms = COALESCE(first_read_ms, created_ms)")
    op.execute("ALTER TABLE sources DROP COLUMN first_checked_ms")
    op.execute("ALTER TABLE sources DROP COLUMN first_reached_ms")
    op.execute("ALTER TABLE sources DROP COLUMN first_look_ms")
    op.execute("ALTER TABLE sources DROP COLUMN first_read_ms")
    op.execute("ALTER TABLE issues RENAME COLUMN baseline TO during_learning")
