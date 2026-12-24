"""The evidence the web app shows before the owner quietens something."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.db import schema
from panoptes.pipeline import patterns
from seed import DAY, Seed


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


@pytest.fixture
async def place(seed: Seed) -> dict[str, int]:
    source = await seed.source("web-1")
    stream = await seed.stream(source, "caddy")
    issue = await seed.issue(source, stream, "WARN retrying", status="open", topic="Retries")
    calm = await seed.issue(source, stream, "WARN slow", status="open")
    await seed.insert(
        schema.issue_events,
        issue_id=issue,
        at_ms=seed.now_ms - DAY,
        type="alert_sent",
        detail={},
    )
    return {"source": source, "stream": stream, "issue": issue, "calm": calm}


async def post(client: AsyncClient, body: Any) -> Any:
    return await client.post("/api/evidence", json=body, headers=await csrf_headers(client))


async def test_an_issues_evidence(
    signed_in: AsyncClient, seed: Seed, place: dict[str, int]
) -> None:
    await seed.insert(
        schema.fixes,
        issue_id=place["issue"],
        resolved_ms=seed.now_ms - 2 * DAY,
        at_ms=seed.now_ms - 2 * DAY,
        text="Turned the retries off.",
    )
    found = await signed_in.get(f"/api/issues/{place['issue']}/evidence")
    assert found.status_code == 200
    assert found.json() == {
        "issue_id": place["issue"],
        "matters": True,
        "always_raised": False,
        "outages": None,
        "beside": None,
        "alerts": {"times": 1, "latest_ms": seed.now_ms - DAY},
        "alerts_30d": 1,
        "worse": None,
        "fix_noted": True,
        "will_fix": False,
        "days_seen": 0,
        "returns": 0,
        # Older than the hub keeps a resolved issue's history, or null.
        "kept_days": None,
        "windows": [],
        # No model is set up, so there is nobody to ask.
        "questions_left": 0,
        "questions": 12,
    }
    # That there is a note is all it says of it.
    assert "retries off" not in found.text.lower()


async def test_an_issue_older_than_what_is_kept_says_how_far_back_it_reads(
    signed_in: AsyncClient, seed: Seed, place: dict[str, int]
) -> None:
    await seed.update(schema.issues, place["calm"], first_seen_ms=seed.now_ms - 200 * DAY)
    found = await signed_in.get(f"/api/issues/{place['calm']}/evidence")
    assert (found.json()["matters"], found.json()["kept_days"]) == (False, 90)


async def test_no_such_issue(signed_in: AsyncClient) -> None:
    for wanted in ("404", "x"):
        found = await signed_in.get(f"/api/issues/{wanted}/evidence")
        assert (found.status_code, found.json()) == (404, {"detail": "No such issue."})


async def test_it_needs_a_session(client: AsyncClient, place: dict[str, int]) -> None:
    assert (await client.get(f"/api/issues/{place['issue']}/evidence")).status_code == 401


async def test_a_selection_a_rule_and_a_pin(signed_in: AsyncClient, place: dict[str, int]) -> None:
    ids = [place["issue"], place["calm"]]
    selected = await post(signed_in, {"what": "issues", "issue_ids": [*ids, 9_999]})
    assert selected.status_code == 200, selected.text
    body = selected.json()
    assert (body["issues"], body["open"], body["alerts"], body["worth_total"]) == (2, 2, 1, 1)
    assert body["services"] == ["caddy on web-1"]
    [worth] = body["worth"]
    assert worth["issue"] == {"id": place["issue"], "name": "Retries", "on": "caddy on web-1"}
    assert worth["evidence"]["alerts"]["times"] == 1
    assert not body["cut_short"]

    rule = (await post(signed_in, {"what": "rule", "value": "slow"})).json()
    assert (rule["issues"], rule["worth"]) == (1, [])
    whole = (await post(signed_in, {"what": "rule", "stream_id": place["stream"]})).json()
    assert whole["issues"] == 2
    pin = (await post(signed_in, {"what": "pin", "stream_id": place["stream"]})).json()
    assert pin["issues"] == 2


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"what": "rule", "value": "("}, patterns.UNREADABLE),
        ({"what": "rule", "value": ".*"}, patterns.MATCHES_EVERYTHING),
        ({"what": "rule"}, "Choose the stream to ignore."),
        ({"what": "pin"}, "No such stream."),
        ({"what": "pin", "stream_id": 404}, "No such stream."),
        ({"what": "issues", "issue_ids": []}, "Give 1 to 1000 issues, each once."),
        ({"what": "issues", "issue_ids": [1, 1]}, "Give 1 to 1000 issues, each once."),
    ],
)
async def test_what_it_refuses(signed_in: AsyncClient, body: Any, detail: str) -> None:
    refused = await post(signed_in, body)
    assert (refused.status_code, refused.json()["detail"]) == (422, detail)


async def test_the_preview_changes_nothing(
    signed_in: AsyncClient, seed: Seed, place: dict[str, int]
) -> None:
    await post(signed_in, {"what": "rule", "value": "retrying"})
    row = await signed_in.get(f"/api/issues/{place['issue']}")
    assert row.json()["status"] == "open"
    assert (await signed_in.get("/api/ignore-rules")).json() == {"rules": []}
