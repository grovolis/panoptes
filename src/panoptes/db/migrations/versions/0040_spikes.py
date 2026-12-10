"""the times a stream logged far more than it usually does

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "spikes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "stream_id",
            sa.Integer(),
            sa.ForeignKey("streams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("start_ms", sa.BigInteger(), nullable=False),
        sa.Column("last_ms", sa.BigInteger(), nullable=False),
        sa.Column("end_ms", sa.BigInteger()),
        sa.Column("lines", sa.Integer(), nullable=False),
        sa.Column("usual", sa.Integer(), nullable=False),
        sa.Column("times_usual", sa.Integer(), nullable=False),
        sa.Column("top", sa.JSON(), nullable=False),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_spikes_stream_id_start_ms", "spikes", ["stream_id", "start_ms"])
    op.create_index("ix_spikes_start_ms", "spikes", ["start_ms"])
    op.create_index(
        "ux_spikes_open",
        "spikes",
        ["stream_id"],
        unique=True,
        sqlite_where=sa.text("end_ms IS NULL"),
    )


def downgrade() -> None:
    # Lost: when streams logged far more than usual; nothing else reads it.
    op.drop_index("ux_spikes_open", table_name="spikes")
    op.drop_index("ix_spikes_start_ms", table_name="spikes")
    op.drop_index("ix_spikes_stream_id_start_ms", table_name="spikes")
    op.drop_table("spikes")
