"""who set a stream's pin

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("streams", sa.Column("pin_origin", sa.Text()))
    # Until now only the owner pinned a stream.
    op.execute("UPDATE streams SET pin_origin = 'owner' WHERE pin IS NOT NULL")


def downgrade() -> None:
    op.drop_column("streams", "pin_origin")
