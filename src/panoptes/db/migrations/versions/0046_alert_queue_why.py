"""why a watch queued an alert, so that its sweep can alert an issue kept in the digest

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("alert_queue", sa.Column("why", sa.Text()))


def downgrade() -> None:
    # Lost: why a watch queued what waits. What it queued is planned as a verdict's alert, and
    # one kept in the digest is dropped.
    op.drop_column("alert_queue", "why")
