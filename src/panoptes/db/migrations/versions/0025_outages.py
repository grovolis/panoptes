"""outages, the periods a host could not be read

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _backfill() -> None:
    """The periods the stored events tell of, as the reach line drew them until now.

    Before this revision only the observation of a host out of reach was kept, raised some minutes
    after the host went and resolved some passes after it came back, so a past period starts and
    ends where that observation did. The present outage is known exactly, from the source itself;
    an observation still open for a host read since ends at its last read. A source turned off is
    not read, so it is neither in reach nor out of it, and nothing is open for it.
    """
    bind = op.get_bind()
    present = {
        row.id: (row.unreachable_since_ms if row.enabled else None, row.last_ok_ms)
        for row in bind.execute(
            sa.text("SELECT id, enabled, unreachable_since_ms, last_ok_ms FROM sources")
        )
    }
    events = bind.execute(
        sa.text(
            "SELECT i.source_id, e.issue_id, e.at_ms, e.type FROM issue_events e"
            " JOIN issues i ON i.id = e.issue_id"
            " WHERE i.kind = 'observation' AND i.key = 'obs:unreachable'"
            " AND i.stream_id IS NULL AND e.type IN ('created', 'returned', 'resolved')"
            " ORDER BY e.issue_id, e.at_ms, e.id"
        )
    )
    periods: list[dict[str, int | None]] = []
    opened: dict[int, tuple[int, int]] = {}
    for source_id, issue_id, at_ms, type_ in events:
        if type_ != "resolved":
            opened.setdefault(issue_id, (source_id, at_ms))
        elif issue_id in opened:
            source, start = opened.pop(issue_id)
            periods.append({"source_id": source, "start_ms": start, "end_ms": at_ms})
    for source_id, start in opened.values():
        since, last_ok = present.get(source_id, (None, None))
        if since is not None:
            continue
        if last_ok is not None and last_ok > start:
            periods.append({"source_id": source_id, "start_ms": start, "end_ms": last_ok})
    for source_id, (since, _) in present.items():
        if since is not None:
            periods.append({"source_id": source_id, "start_ms": since, "end_ms": None})
    if periods:
        bind.execute(
            sa.text(
                "INSERT INTO outages (source_id, start_ms, end_ms)"
                " VALUES (:source_id, :start_ms, :end_ms)"
            ),
            periods,
        )


def upgrade() -> None:
    op.create_table(
        "outages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("start_ms", sa.BigInteger(), nullable=False),
        sa.Column("end_ms", sa.BigInteger()),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_outages_source_id", "outages", ["source_id"])
    op.create_index(
        "ux_outages_open",
        "outages",
        ["source_id"],
        unique=True,
        sqlite_where=sa.text("end_ms IS NULL"),
    )
    _backfill()


def downgrade() -> None:
    # Lost: the periods out of reach that the issues' events did not record, and those whose
    # issues have since been pruned.
    op.drop_index("ux_outages_open", table_name="outages")
    op.drop_index("ix_outages_source_id", table_name="outages")
    op.drop_table("outages")
