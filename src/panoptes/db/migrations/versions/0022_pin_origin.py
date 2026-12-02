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
    # Without its origin a suggested pin would read as the owner's, which outranks hard rules and
    # observations. The older code does not refresh stored severities by itself, so a log issue the
    # pin lowered keeps its stored severity until it is triaged again or a pin changes; no
    # observation or hard rule was ever lowered by it.
    op.execute("UPDATE streams SET pin = NULL WHERE pin_origin = 'suggestion'")
    op.drop_column("streams", "pin_origin")
