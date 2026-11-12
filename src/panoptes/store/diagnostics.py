"""The recent runs, as the diagnostics page lists them."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import model_calls, runs
from panoptes.model.spend import usd_text
from panoptes.store.model import unpriced_call


@dataclass(frozen=True)
class RunRow:
    id: int
    started_ms: int
    finished_ms: int | None
    events_read: int
    candidates: int
    new_issues: int
    triaged: int
    cost_usd: str
    cost_known: bool
    digest_items: int
    alerts: int
    errors: list[str]


async def recent_runs(conn: AsyncConnection, limit: int = 50) -> list[RunRow]:
    """Newest first, unfinished runs included."""
    c = runs.c
    rows = await conn.execute(
        select(
            c.id,
            c.started_ms,
            c.finished_ms,
            c.events_read,
            c.candidates,
            c.new_issues,
            c.triaged,
            c.model_cost_micro,
            unpriced_call(model_calls.c.run_id == c.id).label("unpriced"),
            c.digest_items,
            c.alerts,
            c.error,
        )
        .order_by(c.id.desc())
        .limit(limit)
    )
    return [
        RunRow(
            id=row.id,
            started_ms=row.started_ms,
            finished_ms=row.finished_ms,
            events_read=row.events_read,
            candidates=row.candidates,
            new_issues=row.new_issues,
            triaged=row.triaged,
            cost_usd=usd_text(row.model_cost_micro),
            cost_known=not row.unpriced,
            digest_items=row.digest_items,
            alerts=row.alerts,
            # A run's error column is its sentences, one to a line.
            errors=[] if row.error is None else row.error.split("\n"),
        )
        for row in rows
    ]
