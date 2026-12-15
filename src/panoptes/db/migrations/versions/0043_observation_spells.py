"""an observation's episodes, which its count now counts instead of the passes that saw it

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "observation_spells",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "issue_id",
            sa.Integer(),
            sa.ForeignKey("issues.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("started_ms", sa.BigInteger(), nullable=False),
        sa.Column("last_seen_ms", sa.BigInteger(), nullable=False),
        sa.Column("open", sa.Boolean(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_observation_spells_issue_id_started_ms",
        "observation_spells",
        ["issue_id", "started_ms"],
    )
    # A kill or a failed run is counted each time it happens, so only the findings that last are
    # counted again. The passes that saw one are not kept, only its returns: each began an episode
    # after the first, which is the best count of its episodes there is.
    op.execute(
        "UPDATE issues SET count = 1 + (SELECT count(*) FROM issue_events "
        "WHERE issue_events.issue_id = issues.id AND issue_events.type = 'returned') "
        "WHERE kind = 'observation' AND key != 'obs:oom_killed' "
        "AND key NOT LIKE 'obs:automation_error:%' AND key NOT LIKE 'obs:script_error:%'"
    )
    # What is still going on goes on in an episode of its own since it last began.
    op.execute(
        "INSERT INTO observation_spells (issue_id, started_ms, last_seen_ms, open) "
        "SELECT id, episode_started_ms, last_seen_ms, 1 FROM issues "
        "WHERE kind = 'observation' AND status != 'resolved' AND key != 'obs:oom_killed' "
        "AND key NOT LIKE 'obs:automation_error:%' AND key NOT LIKE 'obs:script_error:%'"
    )


def downgrade() -> None:
    # Lost: each observation's episodes. Its count stays a count of them, and grows by a pass again.
    op.drop_index("ix_observation_spells_issue_id_started_ms", table_name="observation_spells")
    op.drop_table("observation_spells")
