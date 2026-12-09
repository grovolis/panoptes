"""who decided a suggestion, and the trial a change made alone may be on

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    ("decided_by", sa.Text()),
    ("trial_until_ms", sa.BigInteger()),
    ("trial_ended_ms", sa.BigInteger()),
    ("trial_end", sa.Text()),
)


def upgrade() -> None:
    # Every decision made before this was the owner's, which an empty `decided_by` is read as.
    # A pin's and quiet hours' origin are plain text, so the new origin `trial` needs no change.
    for name, kind in _COLUMNS:
        op.add_column("suggestions", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    # The version before knows no trial and would show its origin as the owner's own, and has
    # nothing that ends one: what is on trial stays, as a suggestion the owner accepted.
    op.execute("UPDATE streams SET pin_origin = 'suggestion' WHERE pin_origin = 'trial'")
    op.execute("UPDATE quiet_hours SET origin = 'suggestion' WHERE origin = 'trial'")
    # Lost: who decided each suggestion and how each trial ended.
    for name, _ in _COLUMNS:
        op.drop_column("suggestions", name)
