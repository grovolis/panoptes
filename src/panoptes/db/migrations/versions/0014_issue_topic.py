"""an issue carries the topic its assessment named, by which related issues are found

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("issues", sa.Column("topic", sa.Text()))
    # Every query compares the topic in lower case, so that is what the index holds.
    op.create_index(
        "ix_issues_source_id_lower_topic", "issues", ["source_id", sa.text("lower(topic)")]
    )


def downgrade() -> None:
    op.drop_index("ix_issues_source_id_lower_topic", table_name="issues")
    op.drop_column("issues", "topic")
