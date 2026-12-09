"""The routines of a host, for the Hosts panel: the accepted ones with their runs, and the ones
offered on the Tuning page; and the owner's rename, choice of how a miss is told, and forgetting.

A routine's name is the owner's, shown on the panel only: it is never sent to a model or put in a
notification, which name the stream instead.
"""

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.api.params import path_id, whole_number
from panoptes.api.sources import (
    NOT_USED_HERE,
    UNKNOWN,
    json_object,
    refused,
)
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.routines import Schedule
from panoptes.store import pipeline as store
from panoptes.store import routines as routine_store
from panoptes.store.routines import ON_MISS, Run

MAX_NAME = 60
_DAY_MS = 86_400_000
# A week, and a day more for a page whose midnight six days back is further than seven days ago.
FROM_DAYS = 8

NO_SUCH_SOURCE = "No such source."
NO_SUCH_ROUTINE = "No such routine."
FROM = f"from_ms must be within the last {FROM_DAYS} days."
NAME = f"Must be 1 to {MAX_NAME} printable characters."
NAME_LOOKS_PRIVATE = (
    "This looks like an address or a secret, so it was not saved. Enter a name for the routine."
)
CHOICE = "Must be digest or alert."

router = APIRouter()


def _schedule(s: Schedule) -> dict[str, int | str | None]:
    return s.as_dict()


def _run(run: Run | None) -> dict[str, Any] | None:
    if run is None:
        return None
    return {
        "slot_ms": run.slot_ms,
        "start_ms": run.start_ms,
        "end_ms": run.end_ms,
        "state": run.state,
    }


def from_param(request: Request, now_ms: int) -> int:
    """Where the runs begin: the page's own midnight six days back, or a week ago without one."""
    from_ms = whole_number(request, "from_ms", now_ms - FROM_DAYS * _DAY_MS, now_ms, FROM)
    return now_ms - 7 * _DAY_MS if from_ms is None else from_ms


async def routines_of(
    conn: AsyncConnection, source_id: int, from_ms: int, now_ms: int
) -> dict[str, Any]:
    """A host's routines with their runs since `from_ms`, and those offered and not yet
    decided."""
    accepted = await routine_store.for_source(conn, source_id)
    ids = [r.id for r in accepted]
    runs = await routine_store.runs_since(conn, ids, from_ms)
    last = await routine_store.last_runs(conn, ids)
    names = await routine_store.stream_names(conn, [r.stream_id for r in accepted])
    issues = await routine_store.open_issues(conn, ids, now_ms)
    offered = await routine_store.offered(conn, source_id)
    return {
        "routines": [
            {
                "id": r.id,
                "name": r.name,
                "stream": {"id": r.stream_id, "name": names.get(r.stream_id, "")},
                "schedule": _schedule(r.schedule),
                "usual_minutes": r.usual_minutes,
                "long_minutes": r.long_minutes,
                "on_miss": r.on_miss,
                "runs": [_run(run) for run in runs[r.id]],
                "last_run": _run(last.get(r.id)),
                "issue": issues.get(r.id),
            }
            for r in accepted
        ],
        "offered": [
            {
                "suggestion_id": o.suggestion_id,
                "name": o.name,
                "stream": {"id": o.stream_id, "name": o.stream_name},
                "schedule": _schedule(o.schedule),
            }
            for o in offered
        ],
    }


@router.get("/api/sources/{source_id}/routines")
async def source_routines(source_id: str, request: Request) -> JSONResponse:
    """The host's routines with their runs since `from_ms`, which the page sends as its own
    midnight six days back, and those offered and not yet decided."""
    found_id = path_id(source_id, NO_SUCH_SOURCE)
    now_ms: int = request.app.state.clock()
    from_ms = from_param(request, now_ms)
    async with request.app.state.engine.connect() as conn:
        if await store.get_source(conn, found_id) is None:
            raise HTTPException(status_code=404, detail=NO_SUCH_SOURCE)
        found = await routines_of(conn, found_id, from_ms, now_ms)
    return JSONResponse({"from_ms": from_ms, "now_ms": now_ms} | found)


def name_problem(value: object) -> str | None:
    if not isinstance(value, str):
        return NAME
    name = value.strip()
    if not (0 < len(name) <= MAX_NAME and name.isprintable()):
        return NAME
    # The name is stored unsealed and shown, so a token or an address pasted into it is refused.
    if Redactor().redact(name) != name:
        return NAME_LOOKS_PRIVATE
    return None


@router.patch("/api/routines/{routine_id}")
async def change_routine(routine_id: str, request: Request) -> Response:
    wanted = path_id(routine_id, NO_SUCH_ROUTINE)
    changes = await json_object(request)
    problems: dict[str, str] = {}
    for name, value in changes.items():
        if name == "name":
            if (problem := name_problem(value)) is not None:
                problems[name] = problem
        elif name == "on_miss":
            if value not in ON_MISS:
                problems[name] = CHOICE
        else:
            problems[UNKNOWN] = NOT_USED_HERE
    if problems:
        return refused(problems)
    async with request.app.state.engine.begin() as conn:
        if await routine_store.get(conn, wanted) is None:
            raise HTTPException(status_code=404, detail=NO_SUCH_ROUTINE)
        if "name" in changes:
            await routine_store.rename(conn, wanted, changes["name"].strip())
        if "on_miss" in changes:
            await routine_store.set_on_miss(conn, wanted, changes["on_miss"])
    return Response(status_code=204)


@router.delete("/api/routines/{routine_id}")
async def forget_routine(routine_id: str, request: Request) -> Response:
    wanted = path_id(routine_id, NO_SUCH_ROUTINE)
    async with request.app.state.engine.begin() as conn:
        if not await routine_store.forget(conn, wanted, request.app.state.clock()):
            raise HTTPException(status_code=404, detail=NO_SUCH_ROUTINE)
    return Response(status_code=204)
