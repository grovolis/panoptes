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


async def test_a_one_tap_why_is_kept_with_a_resolve_a_mute_and_an_ignore(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    resolved = await seed.issue(source, stream, "ERROR a", status="open")
    muted = await seed.issue(source, stream, "ERROR b", status="open")
    ignored = await seed.issue(source, stream, "ERROR c", status="open")
    assert (await act(signed_in, resolved, "resolve", {"why": "expected"})).status_code == 200
    body = {"for_minutes": 60, "why": "will_fix", "reason": "Ordering a disk"}
    assert (await act(signed_in, muted, "mute", body)).status_code == 200
    assert (await act(signed_in, ignored, "ignore", {"why": "noise"})).status_code == 200
    assert (await events(seed.engine, resolved))[0][1]["why"] == "expected"
    kept = (await events(seed.engine, muted))[0][1]
    assert (kept["why"], kept["reason"]) == ("will_fix", "Ordering a disk")
    assert [d.get("why") for t, d in await events(seed.engine, ignored) if t == "ignored"] == [
        "noise"
    ]


async def test_an_action_without_a_why_keeps_none(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR a", status="open")
    assert (await act(signed_in, issue, "mute", {"for_minutes": 60})).status_code == 200
    assert "why" not in (await events(seed.engine, issue))[0][1]


@pytest.mark.parametrize("why", ["because", "", 1, ["noise"]])
async def test_a_why_is_one_of_the_four(signed_in: AsyncClient, seed: Seed, why: object) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR a", status="open")
    for action, body in (
        ("mute", {"for_minutes": 60, "why": why}),
        ("resolve", {"why": why}),
        ("ignore", {"why": why}),
        ("reason", {"why": why}),
    ):
        assert (await act(signed_in, issue, action, body)).status_code == 422, action
    assert await events(seed.engine, issue) == []


async def test_a_why_can_be_given_after_the_action_with_or_without_words(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR a", status="open")
    assert (await act(signed_in, issue, "resolve")).status_code == 200
    assert (await act(signed_in, issue, "reason", {"why": "not_mine"})).status_code == 200
    assert (await events(seed.engine, issue))[0][1] == {
        "by": "owner",
        "from": "open",
        "why": "not_mine",
    }
    r = await act(signed_in, issue, "reason", {"why": "expected", "reason": "Planned work"})
    assert r.status_code == 200
    kept = (await events(seed.engine, issue))[0][1]
    assert (kept["why"], kept["reason"]) == ("expected", "Planned work")
    assert (await act(signed_in, issue, "reason", {})).status_code == 422


async def alerted(seed: Seed, source: int, stream: int, title: str, **values: Any) -> int:
    """An open log issue that alerted five days ago."""
    issue = await seed.issue(source, stream, title, status="open", **values)
    await seed.insert(
        schema.issue_events,
        issue_id=issue,
        at_ms=seed.now_ms - 5 * DAY,
        type="alert_sent",
        detail={},
    )
    return issue


async def test_the_third_quietened_alert_is_answered_with_the_offer(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source("build-1")
    stream = await seed.stream(source, "runner-1")
    issues = [await alerted(seed, source, stream, f"cache pruned {n}") for n in range(3)]
    first = await act(signed_in, issues[0], "mute", {"for_minutes": 60})
    second = await act(signed_in, issues[1], "ignore")
    assert "offer" not in first.json() and "offer" not in second.json()
    third = (await act(signed_in, issues[2], "mute", {"for_minutes": 60, "why": "noise"})).json()
    offer = third["offer"]
    assert set(offer) == {"id", "revision", "title", "why", "stream"}
    assert offer["title"] == "Send the log issues of runner-1 to the digest only"
    assert offer["why"] == "3 alerts in 30 days; after 3 of them you muted or ignored the issue."
    assert offer["stream"] == {"id": stream, "name": "runner-1"}
    # It is the suggestion itself, to be accepted or dismissed as one.
    [shown] = (await signed_in.get("/api/suggestions")).json()["open"]
    assert (shown["id"], shown["revision"], shown["kind"]) == (
        offer["id"],
        offer["revision"],
        "calibration",
    )
    accepted = await signed_in.post(
        f"/api/suggestions/{offer['id']}/accept",
        json={"revision": offer["revision"]},
        headers=await csrf_headers(signed_in),
    )
    assert accepted.status_code == 200, accepted.text
    assert (accepted.json()["status"], accepted.json()["decided_by"]) == ("accepted", "owner")
    pinned = await row(seed.engine, issues[0])
    assert pinned.stream_id == stream
    async with seed.engine.connect() as conn:
        found = (
            await conn.execute(
                sa.select(schema.streams.c.pin, schema.streams.c.pin_origin).where(
                    schema.streams.c.id == stream
                )
            )
        ).one()
    assert (found.pin, found.pin_origin) == ("digest", "suggestion")


async def test_a_pin_down_is_answered_with_the_offer_and_a_pin_up_is_not(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issues = [await alerted(seed, source, stream, f"noise {n}") for n in range(3)]
    for issue in issues[:2]:
        await act(signed_in, issue, "mute", {"for_minutes": 60})
    assert "offer" not in (await act(signed_in, issues[2], "pin", {"pin": "alert"})).json()
    assert "offer" in (await act(signed_in, issues[2], "pin", {"pin": "digest"})).json()


async def test_a_mute_that_says_the_owner_is_dealing_with_it_brings_no_offer(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issues = [await alerted(seed, source, stream, f"real {n}") for n in range(3)]
    for issue in issues:
        answer = await act(signed_in, issue, "mute", {"for_minutes": 60, "why": "will_fix"})
        assert "offer" not in answer.json()
    assert (await signed_in.get("/api/suggestions")).json()["open"] == []


async def test_just_this_once_is_a_dismissal_and_the_offer_does_not_come_back(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issues = [await alerted(seed, source, stream, f"noise {n}") for n in range(3)]
    for issue in issues[:2]:
        await act(signed_in, issue, "mute", {"for_minutes": 60})
    offer = (await act(signed_in, issues[2], "mute", {"for_minutes": 60})).json()["offer"]
    dismissed = await signed_in.post(
        f"/api/suggestions/{offer['id']}/dismiss",
        json={"revision": offer["revision"]},
        headers=await csrf_headers(signed_in),
    )
    assert dismissed.status_code == 200
    # A fourth alert quietened: the condition still holds, and the owner's no still stands.
    fourth = await alerted(seed, source, stream, "noise 3")
    assert "offer" not in (await act(signed_in, fourth, "mute", {"for_minutes": 60})).json()


async def test_a_hard_rule_or_a_problem_of_the_host_brings_no_offer(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for n in range(3):
        await alerted(seed, source, stream, f"noise {n}")
        await act(signed_in, n + 1, "mute", {"for_minutes": 60})
    hard = await alerted(seed, source, stream, "killed", hard_rule=True)
    host = await seed.observation(source, None, "unreachable", status="open")
    # The stream's own condition holds, but neither of these says anything of its log issues.
    assert "offer" not in (await act(signed_in, hard, "mute", {"for_minutes": 60})).json()
    assert "offer" not in (await act(signed_in, host, "mute", {"for_minutes": 60})).json()


# --- many at once, as the list acts on a selection ------------------------------------------

BULK = "/api/issues/actions"


async def bulk(client: AsyncClient, body: dict[str, Any]) -> Response:
    return await client.post(BULK, json=body, headers=await csrf_headers(client))


async def three(seed: Seed) -> list[int]:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    return [await seed.issue(source, stream, f"ERROR job {n} failed") for n in range(3)]


def comparable(issue_row: Any) -> tuple[Any, ...]:
    # Everything an action writes to the issue itself.
    return (issue_row.status, issue_row.pin, issue_row.muted_until_ms, issue_row.resolved_ms)


def without_ids(found: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    return [(t, {k: v for k, v in d.items() if k != "rule_id"}) for t, d in found]


@pytest.mark.parametrize(
    ("action", "extra"),
    [
        ("resolve", {"reason": "fixed the cron", "why": "will_fix"}),
        ("mute", {"for_minutes": 60, "why": "noise"}),
        ("mute", {"for_minutes": None}),
        ("pin", {"pin": "digest"}),
        ("ignore", {"reason": "harmless"}),
    ],
)
async def test_many_at_once_fare_as_each_would_alone(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    seed: Seed,
    action: str,
    extra: dict[str, Any],
) -> None:
    alone = await three(seed)
    together = await three(seed)
    for issue in alone:
        r = await act(signed_in, issue, action, extra)
        assert r.status_code == 200, r.text
    r = await bulk(signed_in, {"action": action, "ids": together, **extra})
    assert r.status_code == 200, r.text
    results = r.json()["results"]
    assert [res["id"] for res in results] == together
    assert all(res["outcome"] == "done" for res in results)
    for one, other in zip(alone, together, strict=True):
        assert comparable(await row(engine, other)) == comparable(await row(engine, one))
        assert without_ids(await events(engine, other)) == without_ids(await events(engine, one))
    # Each result carries the row as it is now, as a single action's answer does.
    assert all(res["issue"]["id"] == res["id"] for res in results)


async def test_unmute_and_reopen_in_bulk(signed_in: AsyncClient, seed: Seed) -> None:
    ids = await three(seed)
    assert (await bulk(signed_in, {"action": "mute", "ids": ids, "for_minutes": 60})).is_success
    r = await bulk(signed_in, {"action": "unmute", "ids": ids})
    assert [res["issue"]["muted"] for res in r.json()["results"]] == [False] * 3
    assert (await bulk(signed_in, {"action": "resolve", "ids": ids})).is_success
    r = await bulk(signed_in, {"action": "reopen", "ids": ids})
    assert [res["outcome"] for res in r.json()["results"]] == ["done"] * 3
    # Back as each was before the resolve.
    assert [res["issue"]["status"] for res in r.json()["results"]] == ["untriaged"] * 3


async def test_one_already_done_is_skipped_and_one_unknown_fails_alone(
    signed_in: AsyncClient, engine: AsyncEngine, seed: Seed
) -> None:
    ids = await three(seed)
    assert (await act(signed_in, ids[1], "resolve")).status_code == 200
    r = await bulk(signed_in, {"action": "resolve", "ids": [ids[0], ids[1], 999_999, ids[2]]})
    assert r.status_code == 200, r.text
    outcomes = [(res["id"], res["outcome"], res.get("detail")) for res in r.json()["results"]]
    assert outcomes == [
        (ids[0], "done", None),
        (ids[1], "skipped", None),
        (999_999, "failed", "No such issue."),
        (ids[2], "done", None),
    ]
    assert [(await row(engine, i)).status for i in ids] == ["resolved"] * 3


async def test_an_observation_cannot_be_ignored_and_stops_nothing(
    signed_in: AsyncClient, engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    observation = await seed.observation(source, stream, "restart_loop")
    pattern = await seed.issue(source, stream, "ERROR x")
    r = await bulk(signed_in, {"action": "ignore", "ids": [observation, pattern]})
    assert [(res["outcome"], res.get("detail")) for res in r.json()["results"]] == [
        ("failed", "Only a log pattern can be ignored. Mute this issue instead."),
        ("done", None),
    ]
    assert (await row(engine, observation)).status != "resolved"
    assert await events(engine, observation) == []
    assert (await row(engine, pattern)).status == "resolved"


async def test_the_offer_comes_once_for_its_stream(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source("build-1")
    stream = await seed.stream(source, "runner-1")
    issues = [await alerted(seed, source, stream, f"cache pruned {n}") for n in range(4)]
    r = await bulk(signed_in, {"action": "mute", "ids": issues, "for_minutes": 60})
    offers = [res["issue"]["offer"] for res in r.json()["results"] if "offer" in res["issue"]]
    assert len(offers) == 1
    assert offers[0]["stream"] == {"id": stream, "name": "runner-1"}


@pytest.mark.parametrize(
    "body",
    [
        {"action": "resolve", "ids": []},
        {"action": "resolve", "ids": list(range(1, 1002))},
        {"action": "explode", "ids": [1]},
        {"action": "mute", "ids": [1]},
        {"action": "pin", "ids": [1]},
        {"action": "mute", "ids": [1], "for_minutes": 0},
        {"action": "resolve", "ids": [1, 1]},
        {"action": "resolve", "ids": ["1"]},
        {"action": "resolve", "ids": [1], "reason": "x" * 301},
    ],
)
async def test_a_request_that_is_not_right_changes_nothing(
    signed_in: AsyncClient, engine: AsyncEngine, seed: Seed, body: dict[str, Any]
) -> None:
    ids = await three(seed)
    before = [comparable(await row(engine, i)) for i in ids]
    r = await bulk(signed_in, body)
    assert r.status_code == 422, (body, r.text)
    assert [comparable(await row(engine, i)) for i in ids] == before


async def test_bulk_needs_a_session_and_the_csrf_token(
    client: AsyncClient, account: Owner, seed: Seed
) -> None:
    ids = await three(seed)
    body = {"action": "resolve", "ids": ids}
    assert (await client.post(BULK, json=body)).status_code in (401, 403)
    assert (await sign_in(client, account)).status_code == 200
    r = await client.post(BULK, json=body)
    assert r.status_code == 403
