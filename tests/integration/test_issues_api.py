import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from panoptes.store.views import MUTED_FOREVER
from seed import DAY, MIN, H, Seed


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def ids(client: AsyncClient, **query: str | int) -> tuple[list[int], int | None]:
    r = await client.get("/api/issues", params=query)
    assert r.status_code == 200, r.text
    body = r.json()
    return [i["id"] for i in body["issues"]], body["next"]


async def test_issue_list_filters_and_pages(signed_in: AsyncClient, seed: Seed) -> None:
    near = await seed.source("near")
    far = await seed.source("far")
    stream = await seed.stream(near, "app")
    errors = [await seed.issue(near, stream, f"ERROR {n}") for n in range(3)]
    warning = await seed.issue(near, stream, "WARNING w", level=30)
    done = await seed.issue(near, stream, "ERROR done", status="resolved")
    down = await seed.observation(far, None, "unreachable", hard_rule=True)

    assert await ids(signed_in) == ([down, warning, *reversed(errors)], None)
    assert await ids(signed_in, status="open") == ([down, warning, *reversed(errors)], None)
    assert await ids(signed_in, status="resolved") == ([done], None)
    assert await ids(signed_in, status="all", limit=2) == ([down, done], done)
    assert await ids(signed_in, status="all", limit=2, before_id=done) == (
        [warning, errors[2]],
        errors[2],
    )
    assert await ids(signed_in, status="all", limit=2, before_id=errors[2]) == (
        [errors[1], errors[0]],
        None,
    )
    assert await ids(signed_in, source_id=far) == ([down], None)
    assert await ids(signed_in, kind="log", min_level=40) == (list(reversed(errors)), None)
    assert await ids(signed_in, kind="observation") == ([down], None)


async def test_issue_row_has_every_field(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(
        source, stream, "ERROR x", muted_until_ms=MUTED_FOREVER, pin="digest", flapping=True
    )
    observed = await seed.observation(source, None, "unreachable", hard_rule=True)
    body = (await signed_in.get("/api/issues")).json()
    assert body["issues"][1] == {
        "id": issue,
        "title": "ERROR x",
        "kind": "log",
        "status": "untriaged",
        "hard_rule": False,
        "level": 40,
        "count": 1,
        "first_seen_ms": seed.now_ms - 5 * MIN - H,
        "last_seen_ms": seed.now_ms - 5 * MIN,
        "source": {"id": source, "name": "nas"},
        "stream": {"id": stream, "name": "app"},
        "muted_until_ms": None,
        "muted": True,
        "pin": "digest",
        "flapping": True,
        "during_learning": False,
    }
    first = body["issues"][0]
    assert (first["id"], first["stream"], first["hard_rule"], first["level"]) == (
        observed,
        None,
        True,
        None,
    )


@pytest.mark.parametrize(
    ("query", "detail"),
    [
        ({"status": "closed"}, "status must be open, resolved or all."),
        ({"kind": "metric"}, "kind must be log or observation."),
        ({"limit": 0}, "limit must be a whole number from 1 to 200."),
        ({"limit": 201}, "limit must be a whole number from 1 to 200."),
        ({"limit": "ten"}, "limit must be a whole number from 1 to 200."),
        ({"min_level": 51}, "min_level must be a whole number from 0 to 50."),
        ({"source_id": 0}, "source_id must be a positive whole number."),
        ({"source_id": "2" * 30}, "source_id must be a positive whole number."),
        ({"before_id": -3}, "before_id must be a positive whole number."),
    ],
)
async def test_issue_list_refuses_bad_parameters_plainly(
    signed_in: AsyncClient, query: dict[str, str | int], detail: str
) -> None:
    r = await signed_in.get("/api/issues", params=query)
    assert r.status_code == 422
    assert r.json() == {"detail": detail}


async def test_issue_detail_has_24_hours_with_zeros_and_its_changes(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR x")
    hour = seed.now_ms - seed.now_ms % H
    async with seed.engine.begin() as conn:
        await conn.execute(
            schema.issue_hours.insert().values(issue_id=issue, hour_ms=hour - 2 * H, count=4)
        )
    await seed.insert(
        schema.issue_samples, issue_id=issue, at_ms=seed.now_ms - H, slot="first", text="ERROR x"
    )
    await seed.insert(
        schema.issue_events,
        issue_id=issue,
        at_ms=seed.now_ms - H,
        type="created",
        detail={},
    )
    await seed.insert(
        schema.stream_changes,
        stream_id=stream,
        at_ms=seed.now_ms - 2 * DAY,
        kind="image_changed",
        detail={"image": "example/app:2"},
    )
    r = await signed_in.get(f"/api/issues/{issue}")
    assert r.status_code == 200
    body = r.json()
    listed = (await signed_in.get("/api/issues")).json()["issues"][0]
    assert {k: body[k] for k in listed} == listed
    assert body["samples"] == [{"at_ms": seed.now_ms - H, "slot": "first", "text": "ERROR x"}]
    assert len(body["hours"]) == 24
    assert body["hours"][-3] == {"hour_ms": hour - 2 * H, "count": 4}
    assert body["hours"][-1] == {"hour_ms": hour, "count": 0}
    assert body["baseline_per_hour"] is None
    assert body["events"] == [{"at_ms": seed.now_ms - H, "type": "created", "detail": {}}]
    assert body["changes"] == [
        {
            "at_ms": seed.now_ms - 2 * DAY,
            "kind": "image_changed",
            "detail": {"image": "example/app:2"},
        }
    ]
    assert body["assessment"] is None


@pytest.mark.parametrize("path", ["404", "0", "x", "9" * 30, "-1"])
async def test_unknown_issue_is_404(signed_in: AsyncClient, path: str) -> None:
    r = await signed_in.get(f"/api/issues/{path}")
    assert r.status_code == 404
    assert r.json() == {"detail": "No such issue."}


async def test_routes_need_a_session(client: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR x")
    for path in ("/api/dashboard", "/api/issues", f"/api/issues/{issue}"):
        r = await client.get(path)
        assert r.status_code == 401
        assert r.json() == {"detail": "Sign in first."}
