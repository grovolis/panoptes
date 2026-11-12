"""Verdicts in the database: settling the issues a pass found, writing what triage decided, and
keeping each issue's effective severity in step with the owner's pins."""

from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_events, issues, streams
from panoptes.pipeline.lifecycle import AWAITING_VERDICT, Status
from panoptes.triage.severity import Severity

# Well inside SQLite's limit on the parameters of one statement.
_CHUNK = 500
_UNSETTLED = (str(Status.NEW), str(Status.RETURNED))


@dataclass(frozen=True)
class Verdict:
    # The pins over `base` when triage decided; what is stored is the pins when it is written.
    severity: Severity
    model_severity: Severity | None
    summary: str
    cause: str
    next_step: str
    # `model`, `template`, `rule`, `owner` or `fallback`.
    by: str
    note: str | None
    model: str | None
    # The severity before any pin, kept so that a pin can change without another triage.
    base: Severity


def _effective(base: object) -> object:
    """The issue's pin, else its stream's, else `base`, as SQL over the row being updated."""
    stream_pin = select(streams.c.pin).where(streams.c.id == issues.c.stream_id).scalar_subquery()
    return func.coalesce(issues.c.pin, stream_pin, base)


def _chunks(ids: Collection[int]) -> list[list[int]]:
    wanted = list(ids)
    return [wanted[start : start + _CHUNK] for start in range(0, len(wanted), _CHUNK)]


async def settle_untriaged(conn: AsyncConnection, issue_ids: Collection[int] | None = None) -> int:
    """Settle new and returned issues as untriaged, all of them or only those named; how many."""
    where = [issues.c.status.in_(_UNSETTLED)]
    if issue_ids is None:
        result = await conn.execute(
            update(issues).where(*where).values(status=str(Status.UNTRIAGED))
        )
        return result.rowcount
    settled = 0
    for chunk in _chunks(issue_ids):
        result = await conn.execute(
            update(issues)
            .where(*where, issues.c.id.in_(chunk))
            .values(status=str(Status.UNTRIAGED))
        )
        settled += result.rowcount
    return settled


async def write_verdict(
    conn: AsyncConnection,
    issue_id: int,
    read_status: str,
    verdict: Verdict,
    *,
    reason: str,
    baseline: bool,
    alert: bool,
    now_ms: int,
) -> bool:
    """Keep a verdict, only if the issue's status is still the one triage read; whether it was
    kept. A pending issue becomes open."""
    status = Status(read_status)
    settled = Status.OPEN if status in AWAITING_VERDICT else status
    body = {
        "summary": verdict.summary,
        "cause": verdict.cause,
        "next_step": verdict.next_step,
        "by": verdict.by,
        "model_severity": None if verdict.model_severity is None else str(verdict.model_severity),
        "note": verdict.note,
        "model": verdict.model,
        "at_ms": now_ms,
        "base": str(verdict.base),
    }
    # The pins are read in the same statement, so that one set meanwhile is not written over.
    result = await conn.execute(
        update(issues)
        .where(issues.c.id == issue_id, issues.c.status == str(status))
        .values(
            status=str(settled),
            verdict=body,
            severity=_effective(str(verdict.base)),
            triaged_ms=now_ms,
        )
        .returning(issues.c.severity)
    )
    severity = result.scalar()
    if severity is None:
        return False
    detail = {
        "severity": severity,
        "by": verdict.by,
        "reason": reason,
        "baseline": baseline,
        "alert": alert,
    }
    await conn.execute(
        insert(issue_events).values(issue_id=issue_id, at_ms=now_ms, type="verdict", detail=detail)
    )
    return True


async def refresh_severity(conn: AsyncConnection, issue_ids: Collection[int]) -> None:
    """Derive the severity again from each verdict's base and the pins as they are now. An issue
    with no verdict keeps none."""
    base = issues.c.verdict["base"].as_string()
    for chunk in _chunks(issue_ids):
        await conn.execute(
            update(issues)
            .where(issues.c.id.in_(chunk), issues.c.verdict.is_not(None))
            .values(severity=_effective(base))
        )
