import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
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
        "severity": None,
        "stream_pin": None,
        "alert_sent_ms": None,
        "summary": None,
        "fold": None,
    }
    first = body["issues"][0]
    assert (first["id"], first["stream"], first["hard_rule"], first["level"]) == (
        observed,
        None,
        True,
        None,
    )


async def test_the_list_folds_over_every_page_and_gives_the_hubs_totals(
    signed_in: AsyncClient, seed: Seed
) -> None:
    house = await seed.source("house", kind="home_assistant")
    docker = await seed.source()
    stream = await seed.stream(docker, "app")
    await seed.issue(docker, stream, "ERROR other")
    repairs = [
        await seed.observation(
            house,
            None,
            f"repair:sensor:issue_{n}",
            status="new",
            verdict={"summary": "A unit changed."},
        )
        for n in range(12)
    ]
    body = (await signed_in.get("/api/issues", params={"limit": 5})).json()
    assert [i["id"] for i in body["issues"]] == repairs[:-6:-1]
    key = f"{house}:repair:new"
    assert [(i["fold"], i["summary"]) for i in body["issues"]] == [(key, "A unit changed.")] * 5
    assert body["folds"] == [
        {"key": key, "label": "12 repairs are open in Home Assistant", "count": 12}
    ]
    want = {"open": 13, "hosts": 2, "needs": 13, "can_wait": 0}
    assert body["totals"] == want
    two = (await signed_in.get("/api/issues", params={"q": "issue_1"})).json()
    # issue_1, issue_10 and issue_11 are still three of a kind.
    assert [f["count"] for f in two["folds"]] == [3]
    one = (await signed_in.get("/api/issues", params={"q": "issue_2"})).json()
    assert one["folds"] == []
    assert one["totals"] == want
    resolved = (await signed_in.get("/api/issues", params={"status": "resolved"})).json()
    assert (resolved["issues"], resolved["folds"], resolved["totals"]) == ([], [], want)


async def test_the_totals_count_an_unreachable_host_and_an_unread_stream(
    signed_in: AsyncClient, seed: Seed
) -> None:
    far = await seed.source("far", unreachable_since_ms=seed.now_ms - 20 * MIN, last_error="Gone.")
    await seed.observation(far, None, "unreachable", hard_rule=True)
    near = await seed.source("near")
    await seed.stream(near, "broken", last_error="The log broke off.")
    totals = (await signed_in.get("/api/issues")).json()["totals"]
    dashboard = (await signed_in.get("/api/dashboard")).json()
    assert totals["needs"] == dashboard["verdict"]["needs"] == 2


@pytest.mark.parametrize(
    ("query", "detail"),
    [
        ({"status": "closed"}, "status must be open, resolved or all."),
        ({"kind": "metric"}, "kind must be log or observation."),
        ({"severity": "loud"}, "severity must be alert, digest or ignore."),
        ({"limit": 0}, "limit must be a whole number from 1 to 200."),
        ({"limit": 201}, "limit must be a whole number from 1 to 200."),
        ({"limit": "ten"}, "limit must be a whole number from 1 to 200."),
        ({"min_level": 51}, "min_level must be a whole number from 0 to 50."),
        ({"source_id": 0}, "source_id must be a positive whole number."),
        ({"source_id": "2" * 30}, "source_id must be a positive whole number."),
        ({"before_id": -3}, "before_id must be a positive whole number."),
        ({"stream_id": 0}, "stream_id must be a positive whole number."),
        ({"stream_id": "app"}, "stream_id must be a positive whole number."),
        ({"stream_id": 2**63}, "stream_id must be a positive whole number."),
        ({"q": ""}, "q must be 1 to 100 characters."),
        ({"q": "x" * 101}, "q must be 1 to 100 characters."),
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


async def test_detail_says_when_the_problem_was_logged_beside_when_it_was_seen(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR x")
    # The backlog of a first pass: logged yesterday evening, seen at the pass.
    logged = seed.now_ms - DAY + H
    for slot, at_ms in (("recent", logged + 7 * 60_000), ("first", logged)):
        await seed.insert(
            schema.issue_samples, issue_id=issue, at_ms=at_ms, slot=slot, text="ERROR x"
        )
    body = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert body["first_logged_ms"] == logged
    assert body["last_logged_ms"] == logged + 7 * 60_000
    assert body["first_logged_ms"] < body["first_seen_ms"]


async def test_detail_without_samples_has_no_logged_times(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.observation(source, None, "stopped")
    body = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert body["first_logged_ms"] is None
    assert body["last_logged_ms"] is None


async def test_a_change_at_a_containers_creation_time_shows_for_an_issue_first_seen_later(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR x")
    created = seed.now_ms - 3 * H
    await seed.insert(
        schema.stream_changes,
        stream_id=stream,
        at_ms=created,
        kind="created",
        detail={"image": "example/app:2"},
    )
    body = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert [(c["at_ms"], c["kind"]) for c in body["changes"]] == [(created, "created")]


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


VERDICT = {
    "summary": "Disk full",
    "cause": "Logs fill /var",
    "next_step": "Rotate logs",
    "by": "model",
    "model": "claude-haiku-5-5",
    "note": None,
    "at_ms": 1_000,
    "model_severity": "alert",
    "base": "alert",
    "action": "fix",
    "action_reason": "The disk will fill again.",
}


async def test_detail_carries_the_verdict(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.issue(
        source, None, "ERROR x", status="open", severity="alert", verdict=VERDICT
    )
    body = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert body["severity"] == "alert"
    assert body["assessment"] == VERDICT
    assert "verdict" not in body


async def test_a_verdict_missing_keys_reads_them_as_null(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(
        source, None, "ERROR x", status="open", severity="digest", verdict={"summary": "Rare"}
    )
    body = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert body["assessment"] == dict.fromkeys(VERDICT) | {"summary": "Rare"}


async def test_a_verdict_that_is_not_an_object_reads_as_none(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR x", status="open", verdict=["odd"])
    assert (await signed_in.get(f"/api/issues/{issue}")).json()["assessment"] is None


async def test_detail_without_a_verdict_has_no_assessment(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR x")
    body = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert body["assessment"] is None and body["severity"] is None


async def test_list_filters_by_severity(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await seed.issue(source, stream, "ERROR a", status="open", severity="alert")
    digest = await seed.issue(source, stream, "ERROR b", status="open", severity="digest")
    ignored = await seed.issue(source, stream, "ERROR c", status="open", severity="ignore")
    await seed.issue(source, stream, "ERROR d")
    assert await ids(signed_in, severity="digest", status="all") == ([digest], None)
    assert await ids(signed_in, severity="ignore") == ([ignored], None)


async def test_row_carries_the_stream_pin(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR x")
    r = await signed_in.post(
        f"/api/streams/{stream}/pin", json={"pin": "digest"}, headers=await csrf_headers(signed_in)
    )
    assert r.status_code == 200, r.text
    row = (await signed_in.get("/api/issues")).json()["issues"][0]
    assert (row["id"], row["stream_pin"], row["pin"]) == (issue, "digest", None)


async def test_row_and_detail_carry_when_the_alert_was_sent(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR x", episode_started_ms=seed.now_ms - H)
    for at_ms in (seed.now_ms - 2 * H, seed.now_ms - 30 * MIN, seed.now_ms - 10 * MIN):
        await seed.insert(
            schema.issue_events,
            issue_id=issue,
            at_ms=at_ms,
            type="alert_sent",
            detail={"notification_id": 1},
        )
    listed = (await signed_in.get("/api/issues")).json()["issues"][0]
    detail = (await signed_in.get(f"/api/issues/{issue}")).json()
    # The newest of this episode's; the one before the episode began belongs to the last.
    assert listed["alert_sent_ms"] == detail["alert_sent_ms"] == seed.now_ms - 10 * MIN
    assert [e["type"] for e in detail["events"]] == ["alert_sent", "alert_sent", "alert_sent"]


async def test_issues_filter_by_stream_and_text(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    proxy = await seed.stream(source, "proxy")
    refused = await seed.issue(source, app, "ERROR Connection refused")
    other = await seed.issue(source, proxy, "WARNING upstream connection refused again")
    percent = await seed.issue(source, app, "ERROR disk 100% full")
    underscore = await seed.issue(source, app, "ERROR job_id missing")
    plain = await seed.issue(source, app, "ERROR jobXid missing")
    slash = await seed.issue(source, app, "ERROR path C:\\temp gone")

    assert await ids(signed_in, stream_id=proxy) == ([other], None)
    assert await ids(signed_in, stream_id=app, q="refused") == ([refused], None)
    assert await ids(signed_in, q="REFUSED") == ([other, refused], None)
    assert await ids(signed_in, q="100%") == ([percent], None)
    assert await ids(signed_in, q="%") == ([percent], None)
    assert await ids(signed_in, q="job_id") == ([underscore], None)
    assert await ids(signed_in, q="_") == ([underscore], None)
    assert plain not in (await ids(signed_in, q="job_id"))[0]
    assert await ids(signed_in, q="\\") == ([slash], None)
    assert await ids(signed_in, q="x" * 100) == ([], None)


async def test_detail_carries_the_sources_learning_end(
    signed_in: AsyncClient, seed: Seed, clock: Clock
) -> None:
    until = clock.now_ms + 2 * DAY
    source = await seed.source(learning_until_ms=until)
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR x")
    body = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert body["source_learning_until_ms"] == until
