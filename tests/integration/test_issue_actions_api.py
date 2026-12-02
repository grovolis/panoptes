import time
from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.docker import FakeContainer, FakeDocker
from panoptes.db import schema
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.docker import DockerSource
from panoptes.store.views import MUTED_FOREVER
from seed import DAY, MIN, Seed

ACTIONS: list[tuple[str, dict[str, Any] | None]] = [
    ("mute", {"for_minutes": 60}),
    ("unmute", None),
    ("pin", {"pin": "alert"}),
    ("resolve", None),
    ("ignore", None),
]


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


async def act(
    client: AsyncClient, issue_id: int | str, action: str, body: dict[str, Any] | None = None
) -> Response:
    return await client.post(
        f"/api/issues/{issue_id}/{action}", json=body, headers=await csrf_headers(client)
    )


async def needs(client: AsyncClient) -> list[int | None]:
    r = await client.get("/api/dashboard")
    assert r.status_code == 200, r.text
    return [n["issue_id"] for n in r.json()["needs"]]


async def row(engine: AsyncEngine, issue_id: int) -> Any:
    async with engine.connect() as conn:
        return (
            await conn.execute(sa.select(schema.issues).where(schema.issues.c.id == issue_id))
        ).one()


async def events(engine: AsyncEngine, issue_id: int) -> list[tuple[str, dict[str, Any]]]:
    e = schema.issue_events.c
    async with engine.connect() as conn:
        rows = await conn.execute(
            sa.select(e.type, e.detail).where(e.issue_id == issue_id).order_by(e.id)
        )
        return [(t, dict(d)) for t, d in rows]


async def test_mute_for_a_day_then_it_lapses(
    signed_in: AsyncClient, seed: Seed, clock: Clock
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR x")
    assert await needs(signed_in) == [issue]

    r = await act(signed_in, issue, "mute", {"for_minutes": 24 * 60})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["id"], body["muted"], body["muted_until_ms"]) == (issue, True, clock.now_ms + DAY)
    assert await needs(signed_in) == []

    clock.advance(DAY)
    after = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert (after["muted"], after["muted_until_ms"]) == (False, seed.now_ms + DAY)
    assert await needs(signed_in) == [issue]


async def test_mute_until_unmuted_and_unmute(
    signed_in: AsyncClient, seed: Seed, clock: Clock
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")
    body = (await act(signed_in, issue, "mute", {"for_minutes": None})).json()
    assert (body["muted"], body["muted_until_ms"]) == (True, None)
    assert (await row(seed.engine, issue)).muted_until_ms == MUTED_FOREVER
    clock.advance(2 * DAY)
    assert await needs(signed_in) == []

    body = (await act(signed_in, issue, "unmute")).json()
    assert (body["muted"], body["muted_until_ms"]) == (False, None)
    assert (await row(seed.engine, issue)).muted_until_ms is None
    assert await needs(signed_in) == [issue]


@pytest.mark.parametrize(
    "body",
    [
        {"for_minutes": 0},
        {"for_minutes": -5},
        {"for_minutes": 525_601},
    ],
)
async def test_mute_out_of_range_is_refused_plainly(
    signed_in: AsyncClient, seed: Seed, body: dict[str, Any]
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")
    r = await act(signed_in, issue, "mute", body)
    assert r.status_code == 422
    assert r.json() == {"detail": "Mute for 1 minute to 365 days, or until you unmute it."}
    assert (await row(seed.engine, issue)).muted_until_ms is None


@pytest.mark.parametrize(
    ("action", "body"),
    [
        ("mute", {}),
        ("mute", {"for_minutes": "60"}),
        ("mute", {"for_minutes": True}),
        ("mute", {"for_minutes": 1.5}),
        ("pin", {}),
        ("pin", {"pin": "always"}),
    ],
)
async def test_a_body_that_is_not_the_right_shape_is_422(
    signed_in: AsyncClient, seed: Seed, action: str, body: dict[str, Any]
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")
    r = await act(signed_in, issue, action, body)
    assert r.status_code == 422
    assert r.json() == {"detail": "The request is not valid."}


async def test_mute_at_the_bounds(signed_in: AsyncClient, seed: Seed, clock: Clock) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")
    for minutes in (1, 525_600):
        body = (await act(signed_in, issue, "mute", {"for_minutes": minutes})).json()
        assert body["muted_until_ms"] == clock.now_ms + minutes * MIN


async def test_pin_ignore_leaves_the_needs_list(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")
    body = (await act(signed_in, issue, "pin", {"pin": "ignore"})).json()
    assert body["pin"] == "ignore"
    assert await needs(signed_in) == []
    # The same pin again changes nothing and says nothing.
    await act(signed_in, issue, "pin", {"pin": "ignore"})
    for pin in ("digest", "alert", None):
        assert (await act(signed_in, issue, "pin", {"pin": pin})).json()["pin"] == pin
    assert await needs(signed_in) == [issue]
    assert await events(seed.engine, issue) == [
        ("pinned", {"pin": "ignore", "from": None, "by": "owner"}),
        ("pinned", {"pin": "digest", "from": "ignore", "by": "owner"}),
        ("pinned", {"pin": "alert", "from": "digest", "by": "owner"}),
        ("pinned", {"pin": None, "from": "alert", "by": "owner"}),
    ]
    detail = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert [e["type"] for e in detail["events"]] == ["pinned"] * 4


async def test_resolve_by_hand(signed_in: AsyncClient, seed: Seed, clock: Clock) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x", clear_runs=1)
    body = (await act(signed_in, issue, "resolve")).json()
    assert body["status"] == "resolved"
    stored = await row(seed.engine, issue)
    assert (stored.resolved_ms, stored.clear_runs) == (clock.now_ms, 0)
    assert await needs(signed_in) == []
    # Resolving again leaves it as it is, and says it changed nothing.
    assert body["changed"] is True
    assert (await act(signed_in, issue, "resolve")).json() == body | {"changed": False}
    assert await events(seed.engine, issue) == [("resolved", {"by": "owner", "from": "untriaged"})]


# --- with the pipeline -------------------------------------------------------------------------


class Watched:
    def __init__(self, engine: AsyncEngine, clock: Clock, docker: FakeDocker, source_id: int):
        self.engine = engine
        self.clock = clock
        self.docker = docker
        self.source_id = source_id
        self.app = docker.add(FakeContainer(id="1" * 12 + "0" * 52, name="app"))

    def log(self, *texts: str) -> None:
        for n, text in enumerate(texts):
            at_ns = (self.clock.now_ms - MIN) * 1_000_000 + n * 1_000
            self.app.lines.append((at_ns, False, text.encode()))

    async def run(self, source: DockerSource) -> RunSummary:
        summary = await run_once(
            self.engine, {self.source_id: source}, now_ms=self.clock.now_ms, box=BOX
        )
        assert summary.errors == ()
        return summary


@pytest.fixture
async def watched(
    seed: Seed, clock: Clock, docker: tuple[FakeDocker, DockerSource]
) -> AsyncIterator[tuple[Watched, DockerSource]]:
    fake, source = docker
    yield Watched(seed.engine, clock, fake, await seed.source("local")), source


async def only_issue(engine: AsyncEngine) -> Any:
    async with engine.connect() as conn:
        [found] = (await conn.execute(sa.select(schema.issues))).all()
    return found


async def test_resolved_issue_that_recurs_returns(
    signed_in: AsyncClient, watched: tuple[Watched, DockerSource]
) -> None:
    host, source = watched
    host.log("ERROR job 4 failed")
    await host.run(source)
    issue = await only_issue(host.engine)
    assert (await act(signed_in, issue.id, "resolve")).json()["status"] == "resolved"

    host.clock.advance(5 * MIN)
    host.log("ERROR job 5 failed")
    await host.run(source)
    body = (await signed_in.get(f"/api/issues/{issue.id}")).json()
    # It came back; with no model to triage it, a returned issue waits as untriaged.
    assert (body["status"], body["count"]) == ("untriaged", 2)
    assert [e["type"] for e in body["events"]] == ["returned", "resolved", "created"]
    assert await needs(signed_in) == [issue.id]


async def test_ignore_pattern_stops_counting_next_run(
    signed_in: AsyncClient, watched: tuple[Watched, DockerSource]
) -> None:
    host, source = watched
    host.log("ERROR job 4 failed")
    await host.run(source)
    issue = await only_issue(host.engine)

    r = await act(signed_in, issue.id, "ignore")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "resolved"
    # A second request changes nothing, and adds no rule to name.
    again = (await act(signed_in, issue.id, "ignore")).json()
    assert again.pop("rule_id") is None
    assert body.pop("rule_id") is not None
    assert again == body
    rules = (await signed_in.get("/api/ignore-rules")).json()["rules"]
    assert [(r["kind"], r["value"], r["stream"]["id"], r["issue"]) for r in rules] == [
        ("fingerprint", issue.key, issue.stream_id, {"id": issue.id, "title": issue.title})
    ]
    assert await events(host.engine, issue.id) == [("created", {}), ("ignored", {"by": "owner"})]

    host.clock.advance(5 * MIN)
    host.log("ERROR job 5 failed", "ERROR job 6 failed")
    summary = await host.run(source)
    assert (summary.candidates, summary.known_or_ignored, summary.new_issues) == (2, 1, 0)
    after = await only_issue(host.engine)
    assert (after.count, after.status) == (issue.count, "resolved")


async def test_ignoring_again_resolves_an_issue_that_is_open(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")
    assert (await act(signed_in, issue, "ignore")).json()["status"] == "resolved"
    await seed.update(schema.issues, issue, status="untriaged", resolved_ms=None)

    body = (await act(signed_in, issue, "ignore")).json()
    assert body["status"] == "resolved"
    assert body["rule_id"] is None
    assert (await act(signed_in, issue, "ignore")).json() == body
    assert len((await signed_in.get("/api/ignore-rules")).json()["rules"]) == 1
    assert await events(seed.engine, issue) == [("ignored", {"by": "owner"})] * 2


async def test_ignore_names_the_rule_it_added(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")

    body = (await act(signed_in, issue, "ignore")).json()

    rules = (await signed_in.get("/api/ignore-rules")).json()["rules"]
    assert [r["id"] for r in rules] == [body["rule_id"]]


async def test_ignore_of_a_pattern_already_ruled_names_none(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")
    assert (await act(signed_in, issue, "ignore")).json()["rule_id"] is not None
    assert (await act(signed_in, issue, "reopen")).json()["status"] != "resolved"

    body = (await act(signed_in, issue, "ignore")).json()

    assert body["rule_id"] is None
    assert body["status"] == "resolved"


async def test_ignoring_an_observation_is_409(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for issue in (
        await seed.observation(source, stream, "restart_loop", hard_rule=True),
        await seed.observation(source, None, "unreachable", hard_rule=True),
    ):
        r = await act(signed_in, issue, "ignore")
        assert r.status_code == 409
        assert r.json() == {"detail": "Only a log pattern can be ignored. Mute this issue instead."}
        assert (await row(seed.engine, issue)).status == "untriaged"
    assert (await signed_in.get("/api/ignore-rules")).json() == {"rules": []}


async def test_each_action_changes_only_that_issue(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    target = await seed.issue(source, stream, "ERROR target")
    others = [
        await seed.issue(source, stream, "ERROR other"),
        await seed.issue(source, await seed.stream(source, "db"), "ERROR target"),
        await seed.observation(source, stream, "restart_loop"),
    ]
    before = [await row(seed.engine, other) for other in others]
    for action, body in ACTIONS:
        r = await act(signed_in, target, action, body)
        assert r.status_code == 200, (action, r.text)
        assert r.json()["id"] == target
    assert [await row(seed.engine, other) for other in others] == before
    for other in others:
        assert await events(seed.engine, other) == []
    changed = await row(seed.engine, target)
    assert (changed.status, changed.pin) == ("resolved", "alert")


@pytest.mark.parametrize(("action", "body"), ACTIONS)
@pytest.mark.parametrize("path", ["404", "0", "x", "9" * 30])
async def test_an_action_on_an_unknown_issue_is_404(
    signed_in: AsyncClient, action: str, body: dict[str, Any] | None, path: str
) -> None:
    r = await act(signed_in, path, action, body)
    assert r.status_code == 404
    assert r.json() == {"detail": "No such issue."}


async def test_actions_need_the_csrf_token(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")
    before = await row(seed.engine, issue)
    requests = [(f"/api/issues/{issue}/{action}", body) for action, body in ACTIONS]
    requests.append(("/api/ignore-rules", {"kind": "regex", "value": "job"}))
    for path, body in requests:
        r = await signed_in.post(path, json=body)
        assert r.status_code == 403, path
        assert r.json() == {"detail": "This page is out of date. Reload it and try again."}
    rule = await seed.insert(schema.ignore_rules, kind="regex", value="job", created_ms=seed.now_ms)
    r = await signed_in.delete(f"/api/ignore-rules/{rule}")
    assert r.status_code == 403
    assert await row(seed.engine, issue) == before
    assert len((await signed_in.get("/api/ignore-rules")).json()["rules"]) == 1


async def test_actions_need_a_session(client: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")
    for action, body in ACTIONS:
        r = await act(client, issue, action, body)
        assert r.status_code == 401
    assert (await client.get("/api/ignore-rules")).status_code == 401


async def test_mute_and_unmute_are_in_the_history(
    signed_in: AsyncClient, seed: Seed, clock: Clock
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")

    await act(signed_in, issue, "mute", {"for_minutes": 60})
    until = clock.now_ms + 60 * MIN
    assert await events(seed.engine, issue) == [("muted", {"by": "owner", "until_ms": until})]

    await act(signed_in, issue, "mute", {"for_minutes": 60})
    assert len(await events(seed.engine, issue)) == 1

    clock.advance(MIN)
    await act(signed_in, issue, "mute", {"for_minutes": 60})
    assert (await events(seed.engine, issue))[-1] == (
        "muted",
        {"by": "owner", "until_ms": clock.now_ms + 60 * MIN},
    )

    await act(signed_in, issue, "unmute")
    assert (await events(seed.engine, issue))[-1] == ("unmuted", {"by": "owner"})
    count = len(await events(seed.engine, issue))
    await act(signed_in, issue, "unmute")
    assert len(await events(seed.engine, issue)) == count


async def test_unmuting_a_mute_that_has_lapsed_writes_nothing(
    signed_in: AsyncClient, seed: Seed, clock: Clock
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")
    await act(signed_in, issue, "mute", {"for_minutes": 1})
    clock.advance(2 * MIN)
    await act(signed_in, issue, "unmute")
    assert [t for t, _ in await events(seed.engine, issue)] == ["muted"]
    assert (await row(seed.engine, issue)).muted_until_ms is None


async def test_reopen_puts_a_resolved_issue_back_as_it_was(
    signed_in: AsyncClient, seed: Seed, clock: Clock
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x", status="worse")
    before = await row(seed.engine, issue)
    await act(signed_in, issue, "resolve")
    body = (await act(signed_in, issue, "reopen")).json()
    assert (body["status"], body["changed"]) == ("worse", True)
    stored = await row(seed.engine, issue)
    assert (stored.status, stored.resolved_ms, stored.episode_started_ms) == (
        "worse",
        None,
        before.episode_started_ms,
    )
    assert await events(seed.engine, issue) == [
        ("resolved", {"by": "owner", "from": "worse"}),
        ("reopened", {"by": "owner"}),
    ]
    # Reopening is not news: nothing waits to alert.
    async with seed.engine.connect() as conn:
        queued = await conn.execute(sa.select(sa.func.count()).select_from(schema.alert_queue))
        assert queued.scalar_one() == 0


async def test_reopen_of_an_issue_not_resolved_changes_nothing(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x", status="open")
    body = (await act(signed_in, issue, "reopen")).json()
    assert (body["status"], body["changed"]) == ("open", False)
    assert await events(seed.engine, issue) == []


async def test_reopen_of_an_issue_resolved_another_way_opens_it(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(
        source, await seed.stream(source, "app"), "ERROR x", status="resolved", resolved_ms=1
    )
    body = (await act(signed_in, issue, "reopen")).json()
    assert body["status"] == "open"


async def test_reopen_of_no_such_issue_is_404(signed_in: AsyncClient) -> None:
    assert (await act(signed_in, 999, "reopen")).status_code == 404


async def test_a_reason_is_kept_with_a_resolve_a_mute_and_an_ignore(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    resolved = await seed.issue(source, stream, "ERROR a", status="open")
    muted = await seed.issue(source, stream, "ERROR b", status="open")
    ignored = await seed.issue(source, stream, "ERROR c", status="open")
    assert (
        await act(signed_in, resolved, "resolve", {"reason": "  Fixed the cable.  "})
    ).status_code == 200
    assert (
        await act(signed_in, muted, "mute", {"for_minutes": 60, "reason": "Planned work"})
    ).status_code == 200
    assert (await act(signed_in, ignored, "ignore", {"reason": "Vendor noise"})).status_code == 200
    assert (await events(seed.engine, resolved))[0][1]["reason"] == "Fixed the cable."
    assert (await events(seed.engine, muted))[0][1]["reason"] == "Planned work"
    assert [d.get("reason") for t, d in await events(seed.engine, ignored) if t == "ignored"] == [
        "Vendor noise"
    ]
    async with seed.engine.connect() as conn:
        note = await conn.scalar(sa.select(schema.ignore_rules.c.note))
    assert note == "Vendor noise"


async def test_a_reason_is_optional_and_bounded(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR a", status="open")
    assert (await act(signed_in, issue, "resolve", {"reason": "   "})).status_code == 200
    assert "reason" not in (await events(seed.engine, issue))[0][1]
    other = await seed.issue(source, stream, "ERROR b", status="open")
    r = await act(signed_in, other, "resolve", {"reason": "x" * 301})
    assert (r.status_code, r.json()) == (422, {"detail": "reason must be at most 300 characters."})


async def test_a_reason_can_be_added_to_the_last_resolve_afterwards(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR a", status="open")
    await act(signed_in, issue, "resolve")
    r = await act(signed_in, issue, "reason", {"reason": "Replaced the disk."})
    assert r.status_code == 200
    assert (await events(seed.engine, issue))[-1] == (
        "resolved",
        {"by": "owner", "from": "open", "reason": "Replaced the disk."},
    )


async def test_a_reason_needs_an_action_of_the_owners_to_go_with(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR a", status="open")
    r = await act(signed_in, issue, "reason", {"reason": "Why"})
    assert (r.status_code, r.json()) == (
        409,
        {"detail": "There is no resolve, mute or ignore of yours to give a reason for."},
    )
    assert (await act(signed_in, 999, "reason", {"reason": "Why"})).status_code == 404
    empty = await act(signed_in, issue, "reason", {"reason": " "})
    assert empty.status_code == 422
