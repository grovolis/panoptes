from datetime import timedelta, timezone
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.db import schema
from panoptes.store import quiet_hours
from panoptes.store.notify import set_notification_settings
from seed import Seed

NO_SUCH = {"detail": "No such quiet hours."}


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def add(engine: AsyncEngine, clock: Clock, origin: str = "owner", **scope: int) -> int:
    async with engine.begin() as conn:
        return await quiet_hours.add(
            conn,
            **scope,
            weekdays=0b0010101,
            start_minute=90,
            minutes=120,
            now_ms=clock.now_ms,
            origin=origin,
        )


async def delete(client: AsyncClient, row: int | str) -> Any:
    return await client.delete(f"/api/quiet-hours/{row}", headers=await csrf_headers(client))


async def test_lists_a_stream_and_a_source_with_the_digests_zone(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine, clock: Clock
) -> None:
    source = await seed.source("nas")
    stream = await seed.stream(source, "backup")
    other = await seed.source("pi")
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"digest_timezone": "Europe/London"})
    first = await add(engine, clock, "suggestion", stream_id=stream)
    second = await add(engine, clock, source_id=other)

    r = await signed_in.get("/api/quiet-hours")

    assert r.status_code == 200, r.text
    assert r.json() == {
        "zone": "Europe/London",
        "quiet_hours": [
            {
                "id": first,
                "scope": "stream",
                "source_id": source,
                "stream_id": stream,
                "name": "backup",
                "host": "nas",
                "weekdays": 0b0010101,
                "start_minute": 90,
                "minutes": 120,
                "origin": "suggestion",
            },
            {
                "id": second,
                "scope": "source",
                "source_id": other,
                "stream_id": None,
                "name": "pi",
                "host": "pi",
                "weekdays": 0b0010101,
                "start_minute": 90,
                "minutes": 120,
                "origin": "owner",
            },
        ],
    }


async def test_nothing_set_is_an_empty_list(signed_in: AsyncClient) -> None:
    r = await signed_in.get("/api/quiet-hours")
    assert r.status_code == 200
    assert r.json()["quiet_hours"] == []


async def test_an_unreadable_zone_is_named_utc(
    signed_in: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(name: str) -> None:
        raise KeyError(name)

    monkeypatch.setattr("panoptes.notify.alerts.digest_zone", unreadable)
    assert (await signed_in.get("/api/quiet-hours")).json()["zone"] == "UTC"


@pytest.mark.parametrize(("hours", "name"), [(5.5, "UTC+05:30"), (-3, "UTC-03:00")])
async def test_a_server_zone_without_a_name_is_given_as_its_offset(
    signed_in: AsyncClient, monkeypatch: pytest.MonkeyPatch, hours: float, name: str
) -> None:
    fixed = timezone(timedelta(hours=hours))
    monkeypatch.setattr("panoptes.notify.alerts.digest_zone", lambda _name: fixed)
    assert (await signed_in.get("/api/quiet-hours")).json()["zone"] == name


async def test_delete_removes_the_row_then_says_there_is_none(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine, clock: Clock
) -> None:
    source = await seed.source()
    row = await add(engine, clock, source_id=source)

    r = await delete(signed_in, row)
    assert (r.status_code, r.content) == (204, b"")
    assert (await signed_in.get("/api/quiet-hours")).json()["quiet_hours"] == []

    r = await delete(signed_in, row)
    assert (r.status_code, r.json()) == (404, NO_SUCH)


@pytest.mark.parametrize("raw", ["0", "abc", "-1", "99999999999999999999"])
async def test_an_id_that_cannot_be_one_is_not_found(signed_in: AsyncClient, raw: str) -> None:
    r = await delete(signed_in, raw)
    assert (r.status_code, r.json()) == (404, NO_SUCH)


async def test_delete_releases_what_the_hours_held(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine, clock: Clock
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "backup")
    row = await add(engine, clock, stream_id=stream)
    held = await seed.issue(
        source,
        stream,
        "held",
        quiet_hours_id=row,
        quiet_until_ms=clock.now_ms + 3_600_000,
    )

    assert (await delete(signed_in, row)).status_code == 204

    async with engine.connect() as conn:
        found = (
            await conn.execute(
                sa.select(schema.issues.c.quiet_hours_id, schema.issues.c.quiet_until_ms).where(
                    schema.issues.c.id == held
                )
            )
        ).one()
    assert tuple(found) == (None, None)


async def test_both_routes_need_a_session(
    client: AsyncClient, seed: Seed, engine: AsyncEngine, clock: Clock
) -> None:
    source = await seed.source()
    row = await add(engine, clock, source_id=source)

    assert (await client.get("/api/quiet-hours")).status_code == 401
    refused = await client.delete(f"/api/quiet-hours/{row}")
    assert refused.status_code in (401, 403)

    async with engine.connect() as conn:
        assert len(await quiet_hours.listing(conn)) == 1
