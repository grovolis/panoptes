"""the account keeps when the owner last looked at the issues, and the look before that visit

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("account", sa.Column("issues_looked_ms", sa.BigInteger()))
    op.add_column("account", sa.Column("issues_looked_before_ms", sa.BigInteger()))


def downgrade() -> None:
    op.drop_column("account", "issues_looked_before_ms")
    op.drop_column("account", "issues_looked_ms")
