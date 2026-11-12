import time
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.docker import FakeContainer, FakeDocker
from panoptes.db import schema
from panoptes.pipeline.runner import run_once
from panoptes.sources.docker import DockerSource
from panoptes.store.model import set_model_settings
from panoptes.store.settings import VOLUME_PRESETS, set_pipeline_settings
from seed import DAY, MIN, H, Seed


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped a day past the wall clock, so the passes in
    # these tests run at the time they run.
    return Clock(time.time_ns() // 1_000_000)


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def review(client: AsyncClient) -> dict[str, Any]:
    r = await client.get("/api/learning")
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def end(client: AsyncClient, source_id: int | str) -> Response:
    return await client.post(f"/api/learning/{source_id}/end", headers=await csrf_headers(client))


async def verdict(client: AsyncClient) -> dict[str, Any]:
    r = await client.get("/api/dashboard")
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def learning_source(seed: Seed, name: str = "nas", **values: Any) -> int:
    row: dict[str, Any] = {
        "created_ms": seed.now_ms - DAY,
        "learning_until_ms": seed.now_ms + 2 * DAY,
    }
    return await seed.source(name, **(row | values))


async def test_review_lists_learning_patterns_by_count(signed_in: AsyncClient, seed: Seed) -> None:
    nas = await learning_source(seed)
    app = await seed.stream(nas, "app")
    db = await seed.stream(nas, "db")
    few = await seed.issue(nas, app, "ERROR few", count=2, during_learning=True)
    many = await seed.issue(nas, app, "ERROR many", count=90, level=50, during_learning=True)
    mid = await seed.issue(nas, db, "WARN mid", count=7, level=30, during_learning=True)

    body = await review(signed_in)
    assert set(body) == {"sources", "patterns", "total", "triage_estimate"}
    assert body["sources"] == [
        {
            "id": nas,
            "name": "nas",
            "learning": True,
            "until_ms": seed.now_ms + 2 * DAY,
            "started_ms": seed.now_ms - DAY,
        }
    ]
    assert [p["issue_id"] for p in body["patterns"]] == [many, mid, few]
    assert body["total"] == 3
    assert body["patterns"][0] == {
        "issue_id": many,
        "title": "ERROR many",
        "count": 90,
        "level": 50,
        "first_seen_ms": seed.now_ms - 5 * MIN - H,
        "last_seen_ms": seed.now_ms - 5 * MIN,
        "source": {"id": nas, "name": "nas"},
        "stream": {"id": app, "name": "app"},
    }


async def test_review_leaves_out_what_was_not_learned(signed_in: AsyncClient, seed: Seed) -> None:
    nas = await learning_source(seed)
    stream = await seed.stream(nas, "app")
    kept = await seed.issue(nas, stream, "ERROR kept", during_learning=True)
    await seed.issue(nas, stream, "ERROR resolved", during_learning=True, status="resolved")
    await seed.issue(nas, stream, "ERROR later", during_learning=False)
    await seed.observation(nas, stream, "unhealthy", during_learning=True)

    body = await review(signed_in)
    assert [p["issue_id"] for p in body["patterns"]] == [kept]
    assert body["total"] == 1


async def test_learning_review_prices_the_rest(signed_in: AsyncClient, seed: Seed) -> None:
    async with seed.engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "anthropic"}}, box=BOX)
    nas = await learning_source(seed)
    app = await seed.stream(nas, "app")
    db = await seed.stream(nas, "db")
    await seed.issue(nas, app, "ERROR one", during_learning=True)
    await seed.issue(nas, app, "WARN two", level=30, during_learning=True)
    await seed.issue(nas, db, "ERROR three", during_learning=True)
    await seed.issue(nas, db, "ERROR resolved", during_learning=True, status="resolved")
    await seed.issue(nas, db, "ERROR later", during_learning=False)
    # Triaged already, so not part of the rest.
    await seed.issue(
        nas,
        db,
        "ERROR triaged",
        during_learning=True,
        status="open",
        triaged_ms=seed.now_ms - MIN,
        verdict={"by": "model"},
    )

    body = await review(signed_in)
    assert body["total"] == 4
    est = body["triage_estimate"]
    assert est["groups"] == 3 and est["requests"] == 2
    assert est["cost_usd"] is not None and float(est["cost_usd"]) > 0
    assert est["cost_unknown"] is None


async def test_learning_estimate_leaves_out_what_a_pass_would_not_send(
    signed_in: AsyncClient, seed: Seed
) -> None:
    async with seed.engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "anthropic"}}, box=BOX)
        await set_pipeline_settings(conn, VOLUME_PRESETS["frugal"])
    nas = await learning_source(seed)
    app = await seed.stream(nas, "app")
    quiet = await seed.stream(nas, "quiet", pin="ignore")
    await seed.issue(nas, app, "ERROR sent", during_learning=True)
    await seed.issue(nas, app, "WARN below", level=30, during_learning=True)
    await seed.issue(nas, app, "WARN hard", level=30, hard_rule=True, during_learning=True)
    await seed.issue(nas, app, "ERROR pinned", pin="ignore", during_learning=True)
    await seed.issue(nas, quiet, "ERROR stream pinned", during_learning=True)
    await seed.issue(nas, app, "ERROR muted", muted_until_ms=seed.now_ms + H, during_learning=True)
    await seed.issue(
        nas, app, "ERROR was muted", muted_until_ms=seed.now_ms - H, during_learning=True
    )
    est = (await review(signed_in))["triage_estimate"]
    assert (est["groups"], est["requests"]) == (3, 1)


async def test_learning_review_says_when_the_cost_is_unknown(
    signed_in: AsyncClient, seed: Seed
) -> None:
    async with seed.engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "openai"}}, box=BOX)
    nas = await learning_source(seed)
    app = await seed.stream(nas, "app")
    await seed.issue(nas, app, "ERROR one", during_learning=True)
    est = (await review(signed_in))["triage_estimate"]
    assert est == {"groups": 1, "requests": 1, "cost_usd": None, "cost_unknown": "unpriced"}


async def test_review_is_bounded_and_counts_them_all(signed_in: AsyncClient, seed: Seed) -> None:
    nas = await learning_source(seed)
    stream = await seed.stream(nas, "app")
    async with seed.engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.issues),
            [
                {
                    "source_id": nas,
                    "stream_id": stream,
                    "kind": "log",
                    "key": f"log:{n}",
                    "title": f"ERROR {n}",
                    "level": 40,
                    "status": "untriaged",
                    "first_seen_ms": seed.now_ms - H,
                    "last_seen_ms": seed.now_ms,
                    "count": n,
                    "episode_started_ms": seed.now_ms - H,
                    "returns": [],
                    "during_learning": True,
                }
                for n in range(1, 61)
            ],
        )
    body = await review(signed_in)
    assert (len(body["patterns"]), body["total"]) == (50, 60)
    assert [p["count"] for p in body["patterns"]] == list(range(60, 10, -1))


async def test_review_with_nothing_learned(signed_in: AsyncClient, seed: Seed) -> None:
    assert await review(signed_in) == {
        "sources": [],
        "patterns": [],
        "total": 0,
        "triage_estimate": {
            "groups": 0,
            "requests": 0,
            "cost_usd": None,
            "cost_unknown": "no_provider",
        },
    }
    nas = await seed.source()
    body = await review(signed_in)
    assert body["patterns"] == []
    assert [(s["id"], s["learning"]) for s in body["sources"]] == [(nas, False)]


async def test_ending_learning_moves_the_verdict_and_new_issues_are_not_learning(
    signed_in: AsyncClient, seed: Seed, clock: Clock, docker: tuple[FakeDocker, DockerSource]
) -> None:
    fake, docker_source = docker
    nas = await learning_source(seed, "local")
    app = fake.add(FakeContainer(id="1" * 12 + "0" * 52, name="app"))

    async def read(*texts: str) -> None:
        for n, text in enumerate(texts):
            at_ns = (clock.now_ms - MIN) * 1_000_000 + n * 1_000
            app.lines.append((at_ns, False, text.encode()))
        summary = await run_once(seed.engine, {nas: docker_source}, now_ms=clock.now_ms, box=BOX)
        assert summary.errors == ()

    await read("ERROR job 4 failed")
    first = (await review(signed_in))["patterns"]
    assert [p["title"] for p in first] == ["ERROR job <n> failed"]
    before = await verdict(signed_in)
    assert before["verdict"]["state"] == "learning"
    assert [s["source_id"] for s in before["verdict"]["learning"]] == [nas]
    assert before["needs"] == []

    r = await end(signed_in, nas)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "id": nas,
        "name": "local",
        "learning": False,
        "until_ms": clock.now_ms,
        "started_ms": clock.now_ms - DAY,
    }
    after = await verdict(signed_in)
    assert after["verdict"]["learning"] == []
    # The baseline now counts like any other issue, and the verdict says so.
    assert after["verdict"]["state"] == "attention"
    assert [n["issue_id"] for n in after["needs"]] == [first[0]["issue_id"]]
    # What was learned stays learned.
    assert [p["issue_id"] for p in (await review(signed_in))["patterns"]] == [first[0]["issue_id"]]

    clock.advance(5 * MIN)
    await read("ERROR disk 9 full")
    async with seed.engine.connect() as conn:
        rows = await conn.execute(
            sa.select(schema.issues.c.title, schema.issues.c.during_learning).order_by(
                schema.issues.c.id
            )
        )
        assert rows.all() == [("ERROR job <n> failed", True), ("ERROR disk <n> full", False)]
    assert [p["issue_id"] for p in (await review(signed_in))["patterns"]] == [first[0]["issue_id"]]


async def test_ending_learning_with_no_issues_makes_the_verdict_quiet(
    signed_in: AsyncClient, seed: Seed
) -> None:
    nas = await learning_source(seed)
    await seed.run(seed.now_ms - MIN)
    assert (await verdict(signed_in))["verdict"]["state"] == "learning"
    assert (await end(signed_in, nas)).status_code == 200
    assert (await verdict(signed_in))["verdict"]["state"] == "quiet"


async def test_ending_an_already_learned_source_changes_nothing(
    signed_in: AsyncClient, seed: Seed
) -> None:
    nas = await seed.source()
    stored = seed.now_ms - 7 * DAY
    first = await end(signed_in, nas)
    assert first.status_code == 200, first.text
    assert first.json() == {
        "id": nas,
        "name": "nas",
        "learning": False,
        "until_ms": stored,
        "started_ms": seed.now_ms - 10 * DAY,
    }
    assert (await end(signed_in, nas)).json() == first.json()
    # A source that is ending learning now is as good as learned, so ending it again is the same.
    live = await learning_source(seed, "other")
    once = await end(signed_in, live)
    assert (await end(signed_in, live)).json() == once.json()
    async with seed.engine.connect() as conn:
        found = await conn.execute(
            sa.select(schema.sources.c.id, schema.sources.c.learning_until_ms).order_by(
                schema.sources.c.id
            )
        )
        assert found.all() == [(nas, stored), (live, seed.now_ms)]


async def test_ending_learning_touches_only_that_source(signed_in: AsyncClient, seed: Seed) -> None:
    one = await learning_source(seed, "one")
    two = await learning_source(seed, "two")
    await end(signed_in, one)
    sources = {s["id"]: s["learning"] for s in (await review(signed_in))["sources"]}
    assert sources == {one: False, two: True}


@pytest.mark.parametrize("raw", ["999", "0", "-1", "x", "1.5", "99999999999999999999999"])
async def test_unknown_source_is_404(signed_in: AsyncClient, seed: Seed, raw: str) -> None:
    await seed.source()
    r = await end(signed_in, raw)
    assert r.status_code == 404, r.text
    assert r.json() == {"detail": "No such source."}


async def test_ending_learning_needs_the_token(signed_in: AsyncClient, seed: Seed) -> None:
    nas = await learning_source(seed)
    r = await signed_in.post(f"/api/learning/{nas}/end")
    assert r.status_code == 403
    assert (await review(signed_in))["sources"][0]["learning"] is True


async def test_learning_needs_a_session(client: AsyncClient, seed: Seed) -> None:
    nas = await learning_source(seed)
    assert (await client.get("/api/learning")).status_code == 401
    r = await client.post(f"/api/learning/{nas}/end", headers=await csrf_headers(client))
    assert r.status_code == 401
