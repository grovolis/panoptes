from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.db import schema
from seed import Seed

INVALID = {"detail": "The request is not valid."}
NO_SUCH_WATCH = {"detail": "No such watch."}
NO_SUCH_ISSUE = {"detail": "No such issue."}
NOT_OFFERED = {"detail": "This issue cannot be watched that way."}


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


@pytest.fixture
async def place(seed: Seed) -> dict[str, int]:
    source = await seed.source("db-1")
    stream = await seed.stream(source, "backup")
    issue = await seed.issue(
        source,
        stream,
        "Backup finished with skipped files",
        status="open",
        severity="digest",
        verdict={"base": "digest", "summary": ""},
        topic="Backup warnings",
    )
    return {"source": source, "stream": stream, "issue": issue}


async def post(client: AsyncClient, body: Any) -> Any:
    return await client.post("/api/watches", json=body, headers=await csrf_headers(client))


def watch(issue: int, **changes: Any) -> dict[str, Any]:
    return {"issue_id": issue, "scope": "issue", "loud": "alert", "cadence": "once"} | changes


async def severity(engine: AsyncEngine, issue: int) -> str | None:
    async with engine.connect() as conn:
        found: str | None = await conn.scalar(
            sa.select(schema.issues.c.severity).where(schema.issues.c.id == issue)
        )
        return found


async def test_an_issue_offers_its_ways_and_its_watches(
    signed_in: AsyncClient, place: dict[str, int]
) -> None:
    r = await signed_in.get(f"/api/issues/{place['issue']}/watch")
    assert r.status_code == 200, r.text
    body = r.json()
    offered = [{"scope": o["scope"], "title": o["title"]} for o in body["options"]]
    assert body | {"options": offered} == {
        "options": [
            {"scope": "issue", "title": "Backup warnings"},
            {"scope": "topic_host", "title": "Backup warnings"},
            {"scope": "topic", "title": "Backup warnings"},
            {"scope": "stream", "title": "backup"},
        ],
        "watches": [],
    }
    made = (await post(signed_in, watch(place["issue"], scope="stream"))).json()
    r = await signed_in.get(f"/api/issues/{place['issue']}/watch")
    assert [w["id"] for w in r.json()["watches"]] == [made["id"]]
    for missing in ("999", "0", "x"):
        r = await signed_in.get(f"/api/issues/{missing}/watch")
        assert (r.status_code, r.json()) == (404, NO_SUCH_ISSUE)


async def test_make_list_change_and_remove(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock, place: dict[str, int]
) -> None:
    r = await post(
        signed_in,
        watch(place["issue"], cadence="back", through_quiet=True, reason="Copies matter."),
    )
    assert r.status_code == 201, r.text
    made = r.json()
    assert made == {
        "id": made["id"],
        "scope": "issue",
        "title": "Backup warnings",
        "host": {"id": place["source"], "name": "db-1"},
        "service": {"id": place["stream"], "name": "backup"},
        "topic": None,
        "loud": "alert",
        "cadence": "back",
        "every_minutes": None,
        "through_quiet": True,
        "reason": "Copies matter.",
        "origin": "owner",
        "from_issue_id": place["issue"],
        "created_ms": clock.now_ms,
        "changed_ms": clock.now_ms,
        "matched": 0,
        "alerted_anyway": 0,
    }
    assert await severity(engine, place["issue"]) == "alert"
    # Listed with what it matched in the last 30 days: the one issue, which Panoptes itself had
    # put in the digest.
    listed = made | {"matched": 1, "alerted_anyway": 0}
    assert (await signed_in.get("/api/watches")).json() == {"watches": [listed]}

    r = await signed_in.patch(
        f"/api/watches/{made['id']}",
        json={"loud": "digest", "cadence": "once"},
        headers=await csrf_headers(signed_in),
    )
    assert r.status_code == 200, r.text
    assert (r.json()["loud"], r.json()["reason"], r.json()["through_quiet"]) == (
        "digest",
        None,
        False,
    )
    assert await severity(engine, place["issue"]) == "digest"

    r = await signed_in.delete(f"/api/watches/{made['id']}", headers=await csrf_headers(signed_in))
    assert r.status_code == 204
    assert (await signed_in.get("/api/watches")).json() == {"watches": []}
    for method in ("patch", "delete"):
        r = await signed_in.request(
            method.upper(),
            f"/api/watches/{made['id']}",
            json={"loud": "alert", "cadence": "once"} if method == "patch" else None,
            headers=await csrf_headers(signed_in),
        )
        assert (r.status_code, r.json()) == (404, NO_SUCH_WATCH)


@pytest.mark.parametrize(
    "changes",
    [
        {"scope": "host"},
        {"issue_id": "1"},
        {"issue_id": True},
        {"loud": 1},
        {"cadence": None},
        {"every_minutes": "60"},
        {"through_quiet": "yes"},
        {"reason": 5},
        {"colour": "red"},
    ],
)
async def test_a_body_of_the_wrong_shape_is_refused(
    signed_in: AsyncClient, place: dict[str, int], changes: dict[str, Any]
) -> None:
    r = await post(signed_in, watch(place["issue"]) | changes)
    assert (r.status_code, r.json()) == (422, INVALID)


@pytest.mark.parametrize(
    ("changes", "sentence"),
    [
        ({"loud": "shout"}, "Choose how loud and how often."),
        ({"every_minutes": 60}, "Choose how loud and how often."),
        ({"cadence": "again"}, "Choose how loud and how often."),
        ({"cadence": "lasts", "every_minutes": 120}, "Choose how loud and how often."),
        ({"reason": "x" * 501}, "A reason can be at most 500 characters."),
    ],
)
async def test_a_wrong_choice_is_refused_in_a_sentence(
    signed_in: AsyncClient, place: dict[str, int], changes: dict[str, Any], sentence: str
) -> None:
    r = await post(signed_in, watch(place["issue"]) | changes)
    assert (r.status_code, r.json()) == (422, {"detail": sentence})


@pytest.mark.parametrize(("cadence", "every"), [("again", 360), ("escalate", 120), ("lasts", 30)])
async def test_a_timed_watch_is_made_with_its_wait(
    signed_in: AsyncClient, place: dict[str, int], cadence: str, every: int
) -> None:
    r = await post(signed_in, watch(place["issue"], cadence=cadence, every_minutes=every))
    assert r.status_code == 201, r.text
    assert (r.json()["cadence"], r.json()["every_minutes"]) == (cadence, every)


async def test_a_reason_holding_a_secret_is_refused_without_repeating_it(
    signed_in: AsyncClient, place: dict[str, int]
) -> None:
    secret = "ghp_" + "b" * 36
    r = await post(signed_in, watch(place["issue"], reason=f"My token is {secret}"))
    assert r.status_code == 422
    assert secret not in r.text
    assert "key or a secret" in r.json()["detail"]


async def test_a_scope_the_issue_does_not_offer_is_refused(
    signed_in: AsyncClient, seed: Seed, place: dict[str, int]
) -> None:
    bare = await seed.issue(place["source"], None, "Host unreachable", status="open", topic="")
    for scope in ("topic", "topic_host", "stream"):
        r = await post(signed_in, watch(bare, scope=scope))
        assert (r.status_code, r.json()) == (422, NOT_OFFERED)


async def test_an_issue_that_is_not_there(signed_in: AsyncClient) -> None:
    for issue in (999, 0, 2**63):
        r = await post(signed_in, watch(issue))
        assert (r.status_code, r.json()) == (404, NO_SUCH_ISSUE)


async def test_a_reason_is_kept_as_text(signed_in: AsyncClient, place: dict[str, int]) -> None:
    reason = '<img src=x onerror="alert(1)"> & "quotes"'
    r = await post(signed_in, watch(place["issue"], reason=reason))
    assert r.status_code == 201, r.text
    assert r.headers["content-type"].startswith("application/json")
    assert (await signed_in.get("/api/watches")).json()["watches"][0]["reason"] == reason


async def test_needs_a_session(client: AsyncClient) -> None:
    assert (await client.get("/api/watches")).status_code == 401


async def test_each_way_to_watch_says_what_it_would_have_matched(
    signed_in: AsyncClient, seed: Seed, place: dict[str, int]
) -> None:
    other = await seed.stream(place["source"], "other")
    away = await seed.source("web-1")
    far = await seed.stream(away, "backup")
    judged = {"status": "open", "verdict": {"base": "alert", "summary": ""}}
    await seed.issue(place["source"], other, "a", topic="backup WARNINGS", **judged)
    await seed.issue(away, far, "b", topic="Backup warnings", **judged)
    old = seed.now_ms - 31 * 86_400_000
    await seed.issue(place["source"], place["stream"], "c", last_seen_ms=old, **judged)
    found = (await signed_in.get(f"/api/issues/{place['issue']}/watch")).json()
    assert {o["scope"]: (o["matched"], o["alerted_anyway"]) for o in found["options"]} == {
        "issue": (1, 0),
        "topic_host": (2, 1),
        "topic": (3, 2),
        "stream": (1, 0),
    }
    # The same as the watch then says of itself.
    for scope in ("issue", "topic_host", "topic", "stream"):
        assert (await post(signed_in, watch(place["issue"], scope=scope))).status_code == 201
    listed = (await signed_in.get("/api/watches")).json()["watches"]
    assert {w["scope"]: (w["matched"], w["alerted_anyway"]) for w in listed} == {
        o["scope"]: (o["matched"], o["alerted_anyway"]) for o in found["options"]
    }
