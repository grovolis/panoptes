"""when a source's own checks were last read, which a pass that reaches it may not manage

Revision ID: 0048
Revises: 0047
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0048"
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Null until the next pass, which reads them within minutes.
    op.add_column("sources", sa.Column("last_checked_ms", sa.BigInteger()))


def downgrade() -> None:
    op.drop_column("sources", "last_checked_ms")
