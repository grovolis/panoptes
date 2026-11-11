"""a stream's checkpoint becomes text that its source reads

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Nothing has been released that wrote a checkpoint, so there is none to convert.
    op.drop_column("streams", "checkpoint_ns")
    op.add_column("streams", sa.Column("checkpoint", sa.Text()))


def downgrade() -> None:
    op.drop_column("streams", "checkpoint")
    op.add_column("streams", sa.Column("checkpoint_ns", sa.BigInteger()))
