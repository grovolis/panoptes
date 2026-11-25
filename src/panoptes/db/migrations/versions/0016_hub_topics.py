"""topics are the hub's, so issues with one topic on any source are related

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index("ix_issues_source_id_lower_topic", table_name="issues")
    op.create_index("ix_issues_lower_topic", "issues", [sa.text("lower(topic)")])


def downgrade() -> None:
    op.drop_index("ix_issues_lower_topic", table_name="issues")
    op.create_index(
        "ix_issues_source_id_lower_topic", "issues", ["source_id", sa.text("lower(topic)")]
    )
