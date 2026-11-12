from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.db import schema
from panoptes.store.triage import Verdict, write_verdict
from panoptes.triage.severity import Severity
from seed import Seed


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def pin(client: AsyncClient, stream_id: int | str, body: Any) -> Response:
    return await client.post(
        f"/api/streams/{stream_id}/pin", json=body, headers=await csrf_headers(client)
    )


async def column(engine: AsyncEngine, table: sa.Table, name: str, row_id: int) -> Any:
    async with engine.connect() as conn:
        return (
            await conn.execute(sa.select(table.c[name]).where(table.c.id == row_id))
        ).scalar_one()


async def triage(seed: Seed, issue_id: int, base: Severity) -> None:
    v = Verdict(
        severity=base,
        model_severity=base,
        summary="s",
        cause="c",
        next_step="n",
        by="model",
        note=None,
        model="example-model",
        base=base,
    )
    async with seed.engine.begin() as conn:
        assert await write_verdict(
            conn, issue_id, "new", v, reason="new", baseline=False, alert=False, now_ms=seed.now_ms
        )


@pytest.mark.parametrize("value", ["alert", "digest", "ignore", None])
async def test_stream_pin_route(signed_in: AsyncClient, seed: Seed, value: str | None) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    r = await pin(signed_in, stream, {"pin": value})
    assert r.status_code == 200, r.text
    assert r.json() == {"id": stream, "pin": value}
    assert await column(seed.engine, schema.streams, "pin", stream) == value


async def test_a_stream_pin_refreshes_the_severity_of_its_triaged_issues(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    other = await seed.stream(source, "db")
    triaged = await seed.issue(source, stream, "ERROR a", status="new")
    own_pin = await seed.issue(source, stream, "ERROR b", status="new", pin="alert")
    untriaged = await seed.issue(source, stream, "ERROR c")
    elsewhere = await seed.issue(source, other, "ERROR d", status="new")
    for issue in (triaged, own_pin, elsewhere):
        await triage(seed, issue, Severity.DIGEST)
    assert (await pin(signed_in, stream, {"pin": "ignore"})).status_code == 200
    severity = [
        await column(seed.engine, schema.issues, "severity", i)
        for i in (triaged, own_pin, untriaged, elsewhere)
    ]
    assert severity == ["ignore", "alert", None, "digest"]
    assert (await pin(signed_in, stream, {"pin": None})).status_code == 200
    assert await column(seed.engine, schema.issues, "severity", triaged) == "digest"


@pytest.mark.parametrize("path", ["999", "0", "x", "-1", "1.5", "99999999999999999999"])
async def test_an_unknown_stream_is_404(signed_in: AsyncClient, path: str) -> None:
    r = await pin(signed_in, path, {"pin": "alert"})
    assert r.status_code == 404
    assert r.json() == {"detail": "No such stream."}


@pytest.mark.parametrize("body", [{"pin": "loud"}, {}, {"pin": "alert", "extra": 1}, None])
async def test_a_wrong_body_is_refused(signed_in: AsyncClient, seed: Seed, body: Any) -> None:
    stream = await seed.stream(await seed.source(), "app")
    r = await pin(signed_in, stream, body)
    assert r.status_code == 422
    assert await column(seed.engine, schema.streams, "pin", stream) is None


async def test_the_stream_pin_needs_the_csrf_token(signed_in: AsyncClient, seed: Seed) -> None:
    stream = await seed.stream(await seed.source(), "app")
    r = await signed_in.post(f"/api/streams/{stream}/pin", json={"pin": "alert"})
    assert r.status_code == 403
    assert r.json() == {"detail": "This page is out of date. Reload it and try again."}
    assert await column(seed.engine, schema.streams, "pin", stream) is None


async def test_the_stream_pin_needs_a_session(client: AsyncClient, seed: Seed) -> None:
    stream = await seed.stream(await seed.source(), "app")
    r = await pin(client, stream, {"pin": "alert"})
    assert r.status_code == 401
