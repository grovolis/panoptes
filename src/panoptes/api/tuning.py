"""What the Tuning page reads of its own: how much each of its tabs holds with what the rules
took today, the pins behind its Severity tab, every host's routines in one answer, and the
scorecard, the ledger and the week's spot check of its Learning tab."""

import dataclasses
from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from panoptes.api.answers import remembered
from panoptes.api.params import choice, path_id, whole_number
from panoptes.api.routines import from_param, routines_of
from panoptes.notify.alerts import digest_zone_or_utc
from panoptes.store import ledger, scorecard, spot_checks, tuning
from panoptes.store.notify import get_notification_settings
from panoptes.store.settings import get_pipeline_settings

DAY_START_RANGE = "day_start_ms must be within the last 48 hours."
SCORECARD_DAYS = "days must be 7, 30 or 90."
DEFAULT_SCORECARD_DAYS = 30
LEDGER_OFFSET = "offset must be a whole number from 0 to 100000."
LEDGER_LIMIT = f"limit must be a whole number from 1 to {ledger.MAX_PAGE}."
_MAX_LEDGER_OFFSET = 100_000
NO_SUCH_CHECK = "No such check."
ALREADY_ANSWERED = "This check has already been answered."
_DAY_MS = 86_400_000
_LOOK_BACK_MS = 2 * _DAY_MS
# How far back the tally of answered checks looks.
_TALLY_MS = 90 * _DAY_MS

router = APIRouter()


@router.get("/api/tuning")
@remembered(60)
async def counts(request: Request) -> JSONResponse:
    now_ms: int = request.app.state.clock()
    # The page sends its own local midnight; without one, the last 24 hours stand in for today.
    day_start_ms = whole_number(
        request, "day_start_ms", now_ms - _LOOK_BACK_MS, now_ms, DAY_START_RANGE
    )
    if day_start_ms is None:
        day_start_ms = now_ms - _DAY_MS
    async with request.app.state.engine.connect() as conn:
        found = await tuning.read_counts(conn, now_ms)
        today = await tuning.read_today(conn, day_start_ms)
    return JSONResponse({"counts": dataclasses.asdict(found), "today": dataclasses.asdict(today)})


@router.get("/api/tuning/severity")
@remembered(None)
async def severity(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = await tuning.read_pins(conn)
    return JSONResponse(dataclasses.asdict(found))


@router.get("/api/tuning/routines")
@remembered(60)
async def routines(request: Request) -> JSONResponse:
    """Every host that has a routine or is offered one, each with what its own read answers."""
    now_ms: int = request.app.state.clock()
    from_ms = from_param(request, now_ms)
    async with request.app.state.engine.connect() as conn:
        hosts = [
            {"id": host.id, "name": host.name} | await routines_of(conn, host.id, from_ms, now_ms)
            for host in await tuning.routine_hosts(conn)
        ]
    return JSONResponse({"from_ms": from_ms, "now_ms": now_ms, "hosts": hosts})


@router.get("/api/tuning/scorecard")
@remembered(60)
async def read_scorecard(request: Request) -> JSONResponse:
    """Every alert delivered in the period and what became of it."""
    asked = choice(request, "days", tuple(str(p) for p in scorecard.PERIODS), SCORECARD_DAYS)
    days = DEFAULT_SCORECARD_DAYS if asked is None else int(asked)
    async with request.app.state.engine.connect() as conn:
        kept = (await get_pipeline_settings(conn)).keep_resolved_days
        found = await scorecard.read_scorecard(
            conn, now_ms=request.app.state.clock(), days=days, keep_resolved_days=kept
        )
    return JSONResponse(dataclasses.asdict(found))


@router.get("/api/tuning/ledger")
@remembered(None)
async def read_ledger(request: Request) -> JSONResponse:
    """A page of every standing change to how Panoptes judges, the newest first."""
    offset = whole_number(request, "offset", 0, _MAX_LEDGER_OFFSET, LEDGER_OFFSET)
    limit = whole_number(request, "limit", 1, ledger.MAX_PAGE, LEDGER_LIMIT)
    async with request.app.state.engine.connect() as conn:
        found = await ledger.read_ledger(
            conn, offset=offset or 0, limit=ledger.MAX_PAGE if limit is None else limit
        )
    return JSONResponse(dataclasses.asdict(found))


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: Literal["right", "missed"]


def _check_body(check: spot_checks.SpotCheck) -> dict[str, object]:
    # The title and the names are text from a log, which the page shows as text.
    return {
        "id": check.id,
        "issue_id": check.issue_id,
        "title": check.title,
        "source": check.source,
        "stream": check.stream,
        "answer": check.answer,
        "answered_ms": check.answered_ms,
    }


@router.get("/api/tuning/spot-checks")
async def read_spot_checks(request: Request) -> JSONResponse:
    """The week's spot check, as the night drew it, and how the answered ones have gone."""
    now_ms: int = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        zone = digest_zone_or_utc(await get_notification_settings(conn))
        week = spot_checks.week_of(now_ms, zone)
        checks = await spot_checks.this_week(conn, week)
        tally = await spot_checks.tally(conn, now_ms - _TALLY_MS)
    monday = datetime.combine(date.fromisoformat(week), datetime.min.time(), tzinfo=zone)
    return JSONResponse(
        {
            "week_start_ms": round(monday.timestamp() * 1000),
            "checks": [_check_body(check) for check in checks],
            "checked": tally.checked,
            "missed": tally.missed,
        }
    )


@router.post("/api/tuning/spot-checks/{check_id}")
async def answer_spot_check(request: Request, check_id: str, body: Answer) -> JSONResponse:
    """Say whether a silence was right. "Should have reached me" also pins the issue to the
    digest, as the owner's own pin."""
    wanted = path_id(check_id, NO_SUCH_CHECK)
    async with request.app.state.engine.begin() as conn:
        kept = await spot_checks.answer(conn, wanted, body.answer, request.app.state.clock())
    if kept is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_CHECK)
    if isinstance(kept, bool):
        raise HTTPException(status_code=409, detail=ALREADY_ANSWERED)
    return JSONResponse(_check_body(kept))
