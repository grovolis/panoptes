"""counts of what a fact and quiet hours have done, for the account of each change

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COUNTS = (("facts", "uses"), ("quiet_hours", "held"), ("quiet_hours", "stopped"))


def upgrade() -> None:
    # Nothing counted these before, so a fact and hours from before read as none and count
    # from the upgrade.
    for table, name in _COUNTS:
        op.add_column(table, sa.Column(name, sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    # Lost: the counts, which the version before does not show.
    for table, name in _COUNTS:
        op.drop_column(table, name)
