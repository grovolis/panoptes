"""The dashboard in one read: the verdict, what needs attention, every source and stream, today's
funnel, the recent activity, what can wait and when the next digest comes; and the issues its
timeline draws."""

import dataclasses

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncConnection
from starlette.datastructures import State

from panoptes.api.heartbeat import read_summary
from panoptes.api.params import whole_number
from panoptes.digest.schedule import next_digest_ms
from panoptes.model.status import model_status
from panoptes.store.activity import HOURS
from panoptes.store.history import MAX_WEEK_HOURS, sent_by_hour, volume_by_source
from panoptes.store.notify import get_notification_settings
from panoptes.store.settings import get_pipeline_settings
from panoptes.store.views import read_dashboard, read_timeline

DAY_START_RANGE = "day_start_ms must be within the last 48 hours."
TIMELINE_HOURS_PROBLEM = f"hours must be a whole number from 1 to {MAX_WEEK_HOURS}."
_DAY_MS = 86_400_000
_LOOK_BACK_MS = 2 * _DAY_MS

router = APIRouter()


async def current_interval(request: Request, conn: AsyncConnection) -> int:
    return await scheduled_interval(request.app.state, conn)


async def scheduled_interval(state: State, conn: AsyncConnection) -> int:
    """The interval the schedule is sleeping for, which may be the one before a change that it
    has not read yet; the setting when no schedule runs."""
    scheduler = getattr(state, "scheduler", None)
    if scheduler is None:
        return (await get_pipeline_settings(conn)).interval_seconds
    return int(scheduler.interval_seconds)


@router.get("/api/dashboard")
async def dashboard(request: Request) -> JSONResponse:
    now_ms: int = request.app.state.clock()
    # The page sends its own local midnight; without one, the last 24 hours stand in for today.
    day_start_ms = whole_number(
        request, "day_start_ms", now_ms - _LOOK_BACK_MS, now_ms, DAY_START_RANGE
    )
    if day_start_ms is None:
        day_start_ms = now_ms - _DAY_MS
    async with request.app.state.engine.connect() as conn:
        # The next run follows the interval the schedule is sleeping for, which may be the one
        # before a change that it has not read yet.
        interval = await current_interval(request, conn)
        found = await read_dashboard(
            conn, now_ms=now_ms, day_start_ms=day_start_ms, interval_seconds=interval
        )
        status = await model_status(conn, request.app.state.box, now_ms)
        digest_ms = next_digest_ms(now_ms, await get_notification_settings(conn))
        beat = await read_summary(conn)
    return JSONResponse(
        dataclasses.asdict(found)
        | {"model": dataclasses.asdict(status), "next_digest_ms": digest_ms, "heartbeat": beat}
    )


@router.get("/api/timeline")
async def timeline(request: Request) -> JSONResponse:
    """The overview's timeline of the last `hours` clock hours, 24 unless asked, the current one
    last: its issues, each source's lines read and what was sent to the model in each hour."""
    now_ms: int = request.app.state.clock()
    hours = whole_number(request, "hours", 1, MAX_WEEK_HOURS, TIMELINE_HOURS_PROBLEM) or HOURS
    async with request.app.state.engine.connect() as conn:
        found = await read_timeline(conn, now_ms=now_ms, hours=hours)
        volume = await volume_by_source(conn, now_ms=now_ms, hours=hours)
        sent = await sent_by_hour(conn, now_ms=now_ms, hours=hours)
    return JSONResponse(
        {
            "first_hour_ms": found.first_hour_ms,
            "hours": hours,
            "now_ms": now_ms,
            "volume": [{"source_id": s, "events": events} for s, events in volume.items()],
            "sent": sent,
            "issues": [
                dataclasses.asdict(row) | {"resolved_ms": resolved_ms}
                for row, resolved_ms in found.issues
            ],
            "left_out": found.left_out,
        }
    )
