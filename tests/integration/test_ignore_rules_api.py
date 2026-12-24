from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.db import schema
from panoptes.pipeline import patterns
from panoptes.store import actions, matching
from panoptes.store.pipeline import note_rule_matches
from seed import DAY, MIN, H, Seed


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def add(client: AsyncClient, body: dict[str, Any]) -> Response:
    return await client.post("/api/ignore-rules", json=body, headers=await csrf_headers(client))


async def delete(client: AsyncClient, rule: int | str) -> Response:
    return await client.delete(f"/api/ignore-rules/{rule}", headers=await csrf_headers(client))


async def rules(client: AsyncClient) -> list[dict[str, Any]]:
    r = await client.get("/api/ignore-rules")
    assert r.status_code == 200, r.text
    found: list[dict[str, Any]] = r.json()["rules"]
    return found


async def test_regex_rule_round_trip_and_delete(signed_in: AsyncClient, clock: Clock) -> None:
    r = await add(signed_in, {"kind": "regex", "value": r"(?i)deprecated api v\d", "note": "noisy"})
    assert r.status_code == 201, r.text
    rule = r.json()
    assert rule.pop("resolved") == 0
    assert rule == {
        "id": rule["id"],
        "kind": "regex",
        "value": r"(?i)deprecated api v\d",
        "stream": None,
        "note": "noisy",
        "created_ms": clock.now_ms,
        "problem": None,
        "issue": None,
        "host": None,
        "matches": 0,
        "last_matched_ms": None,
        "counted_from_ms": clock.now_ms,
    }
    assert await rules(signed_in) == [rule]

    r = await delete(signed_in, rule["id"])
    assert (r.status_code, r.content) == (204, b"")
    assert await rules(signed_in) == []
    r = await delete(signed_in, rule["id"])
    assert r.status_code == 404
    assert r.json() == {"detail": "No such rule."}


async def test_stream_rule_and_a_regex_for_one_stream(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    whole = (await add(signed_in, {"kind": "stream", "stream_id": stream})).json()
    assert (whole["kind"], whole["value"], whole["stream"], whole["note"]) == (
        "stream",
        "",
        {"id": stream, "name": "app"},
        None,
    )
    scoped = (await add(signed_in, {"kind": "regex", "value": "job", "stream_id": stream})).json()
    assert scoped["stream"] == {"id": stream, "name": "app"}
    assert (whole["host"], scoped["host"]) == ("nas", "nas")
    assert [r["id"] for r in await rules(signed_in)] == [whole["id"], scoped["id"]]


async def test_a_rule_says_how_much_it_has_ignored_and_when_it_last_did(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine
) -> None:
    now = seed.now_ms
    used = (await add(signed_in, {"kind": "regex", "value": "health"})).json()["id"]
    old = await seed.insert(
        schema.ignore_rules,
        kind="regex",
        value="deprecated",
        created_ms=now - 90 * DAY,
        counted_from_ms=now - 40 * DAY,
    )
    async with engine.begin() as conn:
        await note_rule_matches(conn, {used: 3}, now - H)
        await note_rule_matches(conn, {used: 4}, now - MIN)
    found = {r["id"]: r for r in await rules(signed_in)}
    assert (found[used]["matches"], found[used]["last_matched_ms"]) == (7, now - MIN)
    assert found[used]["counted_from_ms"] == now
    # A rule from before the counters is counted from when they began, not from when it was made.
    assert (found[old]["matches"], found[old]["last_matched_ms"]) == (0, None)
    assert found[old]["counted_from_ms"] == now - 40 * DAY


async def test_a_rules_problem_is_shown(signed_in: AsyncClient, seed: Seed) -> None:
    await seed.insert(
        schema.ignore_rules,
        kind="regex",
        value="(a+)+$",
        created_ms=seed.now_ms,
        problem="This pattern took too long on a log line and was passed over.",
    )
    [rule] = await rules(signed_in)
    assert rule["problem"] == "This pattern took too long on a log line and was passed over."


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"kind": "regex"}, "Write the pattern to ignore."),
        ({"kind": "regex", "value": ""}, "Write the pattern to ignore."),
        ({"kind": "regex", "value": "x" * 301}, "Keep the pattern to 300 characters."),
        (
            {"kind": "regex", "value": "(unclosed"},
            "This is not a pattern Panoptes can read. Check its brackets and escapes.",
        ),
        (
            {"kind": "regex", "value": ".*"},
            "This pattern matches every line, so it would ignore everything.",
        ),
        ({"kind": "stream"}, "Choose the stream to ignore."),
        ({"kind": "stream", "stream_id": 999}, "No such stream."),
        ({"kind": "stream", "stream_id": 0}, "No such stream."),
        ({"kind": "stream", "stream_id": 2**70}, "No such stream."),
        ({"kind": "regex", "value": "job", "stream_id": 999}, "No such stream."),
        ({"kind": "regex", "value": "job", "note": "n" * 201}, "Keep the note to 200 characters."),
        ({"kind": "fingerprint", "value": "0" * 32}, "The request is not valid."),
        ({"kind": "regex", "value": 5}, "The request is not valid."),
        ({"kind": "stream", "stream_id": "1"}, "The request is not valid."),
        ({"kind": "regex", "value": "job", "extra": 1}, "The request is not valid."),
    ],
)
async def test_a_wrong_rule_is_refused_plainly(
    signed_in: AsyncClient, body: dict[str, Any], detail: str
) -> None:
    r = await add(signed_in, body)
    assert r.status_code == 422
    assert r.json() == {"detail": detail}
    assert await rules(signed_in) == []


async def test_a_note_at_the_limit_is_kept(signed_in: AsyncClient) -> None:
    r = await add(signed_in, {"kind": "regex", "value": "job", "note": "n" * 200})
    assert r.status_code == 201
    assert r.json()["note"] == "n" * 200


@pytest.mark.parametrize("path", ["404", "0", "x", "9" * 30])
async def test_deleting_an_unknown_rule_is_404(signed_in: AsyncClient, path: str) -> None:
    r = await delete(signed_in, path)
    assert r.status_code == 404
    assert r.json() == {"detail": "No such rule."}


async def test_the_list_is_bounded(signed_in: AsyncClient, seed: Seed) -> None:
    async with seed.engine.begin() as conn:
        await conn.execute(
            schema.ignore_rules.insert(),
            [{"kind": "regex", "value": f"job {n}", "created_ms": seed.now_ms} for n in range(501)],
        )
    found = await rules(signed_in)
    assert len(found) == 500
    assert found[0]["value"] == "job 0"


async def sample(seed: Seed, issue: int, text: str, slot: str = "recent") -> None:
    await seed.insert(schema.issue_samples, issue_id=issue, at_ms=seed.now_ms, slot=slot, text=text)


async def state(engine: AsyncEngine, issue: int) -> tuple[str, list[tuple[str, dict[str, Any]]]]:
    async with engine.connect() as conn:
        status = (
            await conn.execute(sa.select(schema.issues.c.status).where(schema.issues.c.id == issue))
        ).scalar_one()
        e = schema.issue_events.c
        rows = await conn.execute(
            sa.select(e.type, e.detail).where(e.issue_id == issue).order_by(e.id)
        )
        return status, [(t, dict(d)) for t, d in rows]


async def test_a_stream_rule_resolves_the_streams_open_log_issues(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    other = await seed.stream(source, "worker")
    first = await seed.issue(source, stream, "ERROR one")
    second = await seed.issue(source, stream, "ERROR two")
    done = await seed.issue(source, stream, "ERROR done", status="resolved")
    down = await seed.observation(source, stream, "unhealthy")
    elsewhere = await seed.issue(source, other, "ERROR elsewhere")

    r = await add(signed_in, {"kind": "stream", "stream_id": stream})
    assert (r.status_code, r.json()["resolved"]) == (201, 2)

    for issue in (first, second):
        status, events = await state(seed.engine, issue)
        assert (status, events[-1]) == ("resolved", ("ignored", {"by": "owner"}))
    assert (await state(seed.engine, done))[1] == []
    assert (await state(seed.engine, down))[0] != "resolved"
    assert (await state(seed.engine, elsewhere))[0] != "resolved"


async def test_a_stream_rule_without_a_stream_resolves_nothing(seed: Seed) -> None:
    # The route refuses it; the store must not read it as every stream.
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR one")
    async with seed.engine.begin() as conn:
        _, resolved = await actions.add_rule(
            conn, kind="stream", stream_id=None, value="", note=None, now_ms=seed.now_ms
        )
    assert resolved == 0
    assert (await state(seed.engine, issue))[0] != "resolved"


async def test_a_pattern_rule_resolves_matching_issues_only(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    other = await seed.stream(source, "proxy")
    by_sample = await seed.issue(source, stream, "WARNING upstream")
    await sample(seed, by_sample, "no problem here")
    await sample(seed, by_sample, "upstream timed out (110: Connection timed out)", "first")
    by_title = await seed.issue(source, other, "WARNING Connection timed out")
    neither = await seed.issue(source, stream, "ERROR disk full")
    await sample(seed, neither, "disk full")
    observation = await seed.observation(source, stream, "Connection timed out")

    r = await add(signed_in, {"kind": "regex", "value": "timed out"})
    assert (r.status_code, r.json()["resolved"]) == (201, 2)

    assert (await state(seed.engine, by_sample))[0] == "resolved"
    assert (await state(seed.engine, by_title))[1][-1] == ("ignored", {"by": "owner"})
    assert (await state(seed.engine, neither))[0] != "resolved"
    assert (await state(seed.engine, observation))[0] != "resolved"


async def test_a_pattern_rule_for_one_stream_leaves_the_others(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    other = await seed.stream(source, "proxy")
    mine = await seed.issue(source, stream, "WARNING timed out")
    theirs = await seed.issue(source, other, "WARNING timed out too")

    r = await add(signed_in, {"kind": "regex", "value": "timed out", "stream_id": stream})
    assert r.json()["resolved"] == 1
    assert (await state(seed.engine, mine))[0] == "resolved"
    assert (await state(seed.engine, theirs))[0] != "resolved"


async def test_a_pattern_rule_that_times_out_still_adds_the_rule(
    signed_in: AsyncClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    slow = await seed.issue(source, stream, "WARNING slow")
    await sample(seed, slow, "slow line")
    fast = await seed.issue(source, stream, "WARNING quick")
    await sample(seed, fast, "quick line")
    real = patterns.search

    def search(compiled: Any, text: str) -> bool:
        if text == "slow line":
            raise TimeoutError
        return real(compiled, text)

    monkeypatch.setattr(patterns, "search", search)
    r = await add(signed_in, {"kind": "regex", "value": "line"})
    assert (r.status_code, r.json()["resolved"]) == (201, 1)
    assert (await state(seed.engine, slow))[0] != "resolved"
    assert (await state(seed.engine, fast))[0] == "resolved"
    assert len(await rules(signed_in)) == 1


class Ticks:
    """A clock for the rule's deadline that moves only when a test says."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def test_a_pattern_rule_stops_at_its_deadline_inside_an_issue(
    signed_in: AsyncClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    first = await seed.issue(source, stream, "WARNING timed out")
    second = await seed.issue(source, stream, "WARNING other")
    await sample(seed, second, "nothing here", "first")
    await sample(seed, second, "but timed out here", "recent")
    ticks = Ticks()
    real = patterns.search

    def slow(compiled: Any, text: str) -> bool:
        ticks.now += 0.6
        return real(compiled, text)

    monkeypatch.setattr(actions, "_monotonic", ticks)
    monkeypatch.setattr(patterns, "search", slow)
    r = await add(signed_in, {"kind": "regex", "value": "timed out"})
    assert (r.status_code, r.json()["resolved"]) == (201, 1)
    assert len(await rules(signed_in)) == 1
    assert (await state(seed.engine, first))[0] == "resolved"
    # Its title and first sample were read; the deadline passed before the matching sample.
    assert (await state(seed.engine, second))[0] != "resolved"


async def test_a_stream_rule_stops_at_its_deadline(
    signed_in: AsyncClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issues = [await seed.issue(source, stream, f"ERROR {n}") for n in range(5)]
    ticks = Ticks()
    real = actions._ignored

    async def slow(conn: Any, issue_id: int, now_ms: int, *rest: Any) -> int:
        ticks.now += 0.4
        return int(await real(conn, issue_id, now_ms, *rest))

    monkeypatch.setattr(actions, "_monotonic", ticks)
    monkeypatch.setattr(actions, "_ignored", slow)
    r = await add(signed_in, {"kind": "stream", "stream_id": stream})
    assert (r.status_code, r.json()["resolved"]) == (201, 3)
    assert len(await rules(signed_in)) == 1
    assert [(await state(seed.engine, i))[0] == "resolved" for i in issues] == [True] * 3 + [
        False
    ] * 2


async def test_a_pattern_rule_looks_at_a_bounded_number_of_issues(
    signed_in: AsyncClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issues = [await seed.issue(source, stream, f"WARNING timed out {n}") for n in range(5)]
    monkeypatch.setattr(matching, "MAX_RULE_ISSUES", 3)
    monkeypatch.setattr(matching, "RULE_CHUNK", 2)
    r = await add(signed_in, {"kind": "regex", "value": "timed out"})
    assert r.json()["resolved"] == 3
    assert [(await state(seed.engine, i))[0] == "resolved" for i in issues] == [True] * 3 + [
        False
    ] * 2
