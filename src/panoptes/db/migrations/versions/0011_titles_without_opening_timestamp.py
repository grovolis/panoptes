"""log issues are titled without the timestamp that opens their template's first bracket

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-18
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen here, as the migration must keep meaning what it did when it was written.
_LEADING_TIMESTAMP = re.compile(r"(?:\[<ts>\]|\(<ts>\)|<ts>)[\s:,|\-]*")
_OPENING_TIMESTAMP = re.compile(r"\[<ts>[ \t]+(?=[^\]\s])")


def _title_of(title: str) -> str:
    rest = title
    while True:
        if (found := _LEADING_TIMESTAMP.match(rest)) is not None:
            rest = rest[found.end() :]
        elif (found := _OPENING_TIMESTAMP.match(rest)) is not None:
            rest = "[" + rest[found.end() :]
        else:
            return rest or title


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, title FROM issues WHERE kind = 'log' AND title LIKE '[<ts>%'")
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
