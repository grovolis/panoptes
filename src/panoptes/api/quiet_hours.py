"""The quiet hours that hold alerts back, for the Learning page to list and the owner to remove."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from panoptes.api.params import path_id
from panoptes.notify.alerts import digest_zone_or_utc
from panoptes.store import quiet_hours
from panoptes.store.notify import NotificationSettings, get_notification_settings

NO_SUCH_HOURS = "No such quiet hours."

router = APIRouter()


def zone_name(settings: NotificationSettings, now_ms: int) -> str:
    """The name of the zone the hours are read in, which is UTC whenever the alerts fall back to
    it for a zone they cannot read."""
    zone = digest_zone_or_utc(settings)
    if zone is UTC:
        return "UTC"
    if settings.digest_timezone:
        return settings.digest_timezone
    if isinstance(zone, ZoneInfo) and zone.key is not None:
        return zone.key
    # The server's own zone, read from a file that does not name it.
    offset = datetime.fromtimestamp(now_ms / 1000, zone).utcoffset() or timedelta()
    minutes = int(offset.total_seconds()) // 60
    sign = "+" if minutes >= 0 else "-"
    return f"UTC{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


@router.get("/api/quiet-hours")
async def listing(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = await quiet_hours.named(conn)
        settings = await get_notification_settings(conn)
    return JSONResponse(
        {
            "zone": zone_name(settings, request.app.state.clock()),
            "quiet_hours": [
                {
                    "id": item.hours.id,
                    "scope": "stream" if item.hours.stream_id is not None else "source",
                    "source_id": item.host_id,
                    "stream_id": item.hours.stream_id,
                    "name": item.name,
                    "host": item.host,
                    "weekdays": item.hours.weekdays,
                    "start_minute": item.hours.start_minute,
                    "minutes": item.hours.minutes,
                    "origin": item.hours.origin,
                }
                for item in found
            ],
        }
    )


@router.delete("/api/quiet-hours/{quiet_hours_id}")
async def delete_quiet_hours(request: Request, quiet_hours_id: str) -> Response:
    wanted = path_id(quiet_hours_id, NO_SUCH_HOURS)
    async with request.app.state.engine.begin() as conn:
        if not await quiet_hours.remove(conn, wanted):
            raise HTTPException(status_code=404, detail=NO_SUCH_HOURS)
    return Response(status_code=204)
