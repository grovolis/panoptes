"""log issues are titled without the timestamp their template starts with

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-18
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen here, as the migration must keep meaning what it did when it was written.
_LEADING_TIMESTAMP = re.compile(r"(?:\[<ts>\]|\(<ts>\)|<ts>)[\s:,|\-]*")


def _title_of(title: str) -> str:
    rest = title
    while (found := _LEADING_TIMESTAMP.match(rest)) is not None:
        rest = rest[found.end() :]
    return rest or title


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, title FROM issues WHERE kind = 'log' "
            "AND (title LIKE '<ts>%' OR title LIKE '[<ts>]%' OR title LIKE '(<ts>)%')"
        )
    ).fetchall()
    for issue_id, title in rows:
        renamed = _title_of(title)
        if renamed != title:
            conn.execute(
                sa.text("UPDATE issues SET title = :title WHERE id = :id"),
                {"title": renamed, "id": issue_id},
            )


def downgrade() -> None:
    # The old titles are not recoverable, and nothing depends on them.
    pass
