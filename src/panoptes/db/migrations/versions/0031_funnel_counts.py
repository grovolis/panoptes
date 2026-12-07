"""what became of a run's candidate lines: those a rule took and those with nothing new

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("ignored_events", "known_events")


def upgrade() -> None:
    # A run from before read these lines too, but kept no count of them, so it reads as none.
    for name in _COLUMNS:
        op.add_column("runs", sa.Column(name, sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    # Lost: the two counts, which the version before does not show.
    for name in _COLUMNS:
        op.drop_column("runs", name)
