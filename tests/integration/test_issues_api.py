from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from fakes.anthropic import FakeAnthropic
from fakes.server import Verdicts
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.pipeline.maintenance import GRACE_MS
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.secrets import put_secret
from panoptes.store.suggestions import IGNORE_TOPIC
from panoptes.store.views import MUTED_FOREVER
from panoptes.triage import assess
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
        "baseline": False,
        "severity": None,
        "stream_pin": None,
        "stream_pin_origin": None,
        "alert_sent_ms": None,
        "summary": None,
        "fold": None,
        "topic": None,
        "related": 0,
        "bucket": "aside",
        "last_day": [0] * 24,
        "present": None,
        "action": None,
        "action_reason": None,
        "baseline_per_hour": None,
        "maintenance": None,
        "story": None,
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
        {
            "key": key,
            "label": "12 repairs are open in Home Assistant",
            "count": 12,
            "hosts": 1,
        }
    ]
    want = {"open": 13, "hosts": 2, "needs": 13, "can_wait": 0, "unread": 0}

    def whole(totals: dict[str, Any]) -> dict[str, Any]:
        return {k: totals[k] for k in want}

    assert whole(body["totals"]) == want
    assert body["totals"]["buckets"] == {
        "needs": 13,
        "live": 0,
        "wait": 0,
        "stopped": 0,
        "aside": 0,
    }
    two = (await signed_in.get("/api/issues", params={"q": "issue_1"})).json()
    # issue_1, issue_10 and issue_11 are still three of a kind.
    assert [f["count"] for f in two["folds"]] == [3]
    one = (await signed_in.get("/api/issues", params={"q": "issue_2"})).json()
    assert one["folds"] == []
    assert whole(one["totals"]) == want
    resolved = (await signed_in.get("/api/issues", params={"status": "resolved"})).json()
    assert (resolved["issues"], resolved["folds"], whole(resolved["totals"])) == ([], [], want)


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
    assert body["windows"] == []
    assert body["linked_changes"] == []
    assert body["spike"] is None


async def test_issue_detail_has_the_windows_kept_around_its_beginnings_newest_first(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR x")
    for onset, lines in (
        (seed.now_ms - DAY, [[1, "INFO a"], [2, "ERROR x"]]),
        (seed.now_ms - H, [[3, "ERROR x"], [4, "INFO b"]]),
    ):
        await seed.insert(
            schema.issue_windows,
            issue_id=issue,
            stream_id=stream,
            onset_ms=onset,
            lines=lines,
            before=1 if onset == seed.now_ms - DAY else 0,
            after=0 if onset == seed.now_ms - DAY else 1,
            last_ms=lines[-1][0],
            created_ms=onset,
        )

    body = (await signed_in.get(f"/api/issues/{issue}")).json()

    assert body["windows"] == [
        {
            "onset_ms": seed.now_ms - H,
            "trigger": 0,
            "lines": [{"at_ms": 3, "text": "ERROR x"}, {"at_ms": 4, "text": "INFO b"}],
        },
        {
            "onset_ms": seed.now_ms - DAY,
            "trigger": 1,
            "lines": [{"at_ms": 1, "text": "INFO a"}, {"at_ms": 2, "text": "ERROR x"}],
        },
    ]


async def test_issue_detail_has_the_changes_linked_to_when_it_began(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    other = await seed.stream(source, "db")
    onset = seed.now_ms - H
    issue = await seed.issue(source, stream, "ERROR x", onset_ms=onset)
    await seed.insert(
        schema.stream_changes,
        stream_id=other,
        at_ms=onset - 10 * 60_000,
        kind="image_changed",
        detail={"image": "example/db:2"},
    )

    body = (await signed_in.get(f"/api/issues/{issue}")).json()

    assert body["linked_changes"] == [
        {
            "at_ms": onset - 10 * 60_000,
            "before_ms": 10 * 60_000,
            "kind": "image_changed",
            "relation": "host",
            "host": {"id": source, "name": "nas"},
            "stream": {"id": other, "name": "db"},
            "detail": {"image": "example/db:2"},
        }
    ]


async def test_issue_detail_says_when_it_began_during_a_spike_of_its_stream(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    onset = seed.now_ms - H
    issue = await seed.issue(source, stream, "ERROR x", onset_ms=onset)
    calm = await seed.issue(source, stream, "ERROR y", onset_ms=seed.now_ms - 5 * H)
    await seed.insert(
        schema.spikes,
        stream_id=stream,
        start_ms=onset - H,
        last_ms=seed.now_ms,
        lines=4_000,
        usual=40,
        times_usual=100,
        top=[{"fingerprint": "f", "count": 3_500, "times_usual": 90, "example": "WARN retry"}],
        created_ms=onset - H,
    )

    body = (await signed_in.get(f"/api/issues/{issue}")).json()
    other = (await signed_in.get(f"/api/issues/{calm}")).json()

    assert body["spike"] == {
        "start_ms": onset - H,
        "end_ms": None,
        "lines": 4_000,
        "usual": 40,
        "times_usual": 100,
        "top": [{"count": 3_500, "times_usual": 90, "example": "WARN retry"}],
    }
    assert other["spike"] is None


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


async def test_an_observation_s_detail_tells_its_episodes_of_the_day_and_the_week(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.observation(source, None, "device_offline:d1", count=3)
    now = seed.now_ms
    await seed.spell(issue, now - 3 * DAY, now - 3 * DAY + 30 * MIN)
    await seed.spell(issue, now - 5 * H, now - 5 * H + 40 * MIN)
    await seed.spell(issue, now - H, now, open=True)
    body = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert body["count"] == 3
    assert body["episodes"] == {
        "day": {"times": 2, "longest_ms": 60 * MIN, "held_ms": 100 * MIN, "ongoing": True},
        "week": {"times": 3, "longest_ms": 60 * MIN, "held_ms": 130 * MIN, "ongoing": True},
    }
    log = await seed.issue(source, None, "ERROR x")
    assert (await signed_in.get(f"/api/issues/{log}")).json()["episodes"] is None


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
    "given": {"episodes": 3, "facts": 1},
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


async def test_row_carries_where_the_stream_pin_came_from(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", pin="alert", pin_origin="suggestion")
    await seed.issue(source, stream, "ERROR x")
    row = (await signed_in.get("/api/issues")).json()["issues"][0]
    assert (row["stream_pin"], row["stream_pin_origin"]) == ("alert", "suggestion")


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


async def test_search_finds_a_topic(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    tunnel = await seed.issue(source, app, "ERROR socket closed", topic="Agent tunnel")
    percent = await seed.issue(source, app, "ERROR disk 100% full", topic="Disk")
    await seed.issue(source, app, "ERROR unrelated", topic="Other")

    assert await ids(signed_in, q="tunnel") == ([tunnel], None)
    assert await ids(signed_in, q="TUNNEL") == ([tunnel], None)
    assert await ids(signed_in, q="100%") == ([percent], None)


async def test_detail_carries_the_sources_first_read(
    signed_in: AsyncClient, seed: Seed, clock: Clock
) -> None:
    read = clock.now_ms - 2 * DAY
    source = await seed.source(first_read_ms=read, first_look_ms=read)
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR x")
    body = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert body["source_first_read_ms"] == read


# --- assessing on request -----------------------------------------------------------------------

PROVIDER_KEY = "synthetic-provider-key-0123456789abcdef"


@pytest.fixture
async def model(
    engine: AsyncEngine, box: SecretBox, fake_anthropic: FakeAnthropic, monkeypatch: Any
) -> FakeAnthropic:
    def provider(preset: Any, job: Any, key: str | None) -> Provider:
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(assess, "build_provider", provider)
    async with engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "anthropic"}}, box=box)
        await put_secret(conn, box, key_name("anthropic"), PROVIDER_KEY, 0)
    return fake_anthropic


def answered(action: str) -> Verdicts:
    return Verdicts(
        [
            {
                "group": "g1",
                "severity": "digest",
                "summary": "It broke.",
                "cause": "A cause.",
                "next_step": "Restart it.",
                "action": action,
                "action_reason": "A reason.",
                "topic": "A synthetic topic",
            }
        ]
    )


async def test_assess_answers_with_the_detail_and_its_assessment(
    signed_in: AsyncClient, seed: Seed, model: FakeAnthropic
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR x", status="untriaged")
    model.script(answered("fix"))
    r = await signed_in.post(f"/api/issues/{issue}/assess", headers=await csrf_headers(signed_in))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == issue
    assert body["assessment"]["action"] == "fix"
    assert "ERROR x" in body["agent_details"]
    assert body["model"]["state"] == "on"
    assert PROVIDER_KEY not in r.text


async def test_assess_needs_the_csrf_token(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR x")
    assert (await signed_in.post(f"/api/issues/{issue}/assess")).status_code == 403


async def test_assess_an_unknown_issue_is_404(signed_in: AsyncClient, model: FakeAnthropic) -> None:
    r = await signed_in.post("/api/issues/999999/assess", headers=await csrf_headers(signed_in))
    assert r.status_code == 404


async def test_assess_without_a_model_is_refused_with_a_sentence(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR x")
    r = await signed_in.post(f"/api/issues/{issue}/assess", headers=await csrf_headers(signed_in))
    assert r.status_code == 422
    assert r.json() == {"detail": assess.REFUSED["no_provider"]}


async def test_an_action_that_does_not_fit_is_not_shown_but_kept(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine
) -> None:
    source = await seed.source()
    issue = await seed.observation(
        source, None, "unreachable", status="open", verdict=VERDICT | {"action": "ignore_pattern"}
    )
    body = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert body["assessment"]["action"] is None
    assert body["agent_details"] is None
    async with engine.connect() as conn:
        stored = (
            await conn.execute(
                sa.select(schema.issues.c.verdict).where(schema.issues.c.id == issue)
            )
        ).scalar_one()
    assert stored["action"] == "ignore_pattern"


async def test_agent_details_only_for_fix(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    fix = await seed.issue(source, stream, "ERROR fix", status="open", verdict=VERDICT)
    mute = await seed.issue(
        source, stream, "ERROR mute", status="open", verdict=VERDICT | {"action": "mute_day"}
    )
    fixed = (await signed_in.get(f"/api/issues/{fix}")).json()
    assert "ERROR fix" in fixed["agent_details"].split("untrusted", 2)[2]
    assert (await signed_in.get(f"/api/issues/{mute}")).json()["agent_details"] is None
    assert "model" in fixed


async def test_issues_with_the_same_topic_on_any_host_are_related_and_fold(
    signed_in: AsyncClient, seed: Seed
) -> None:
    nas = await seed.source("nas")
    other = await seed.source("other")
    app = await seed.stream(nas, "app")
    lib = await seed.stream(nas, "lib")
    elsewhere = await seed.stream(other, "app")
    a = await seed.issue(
        nas, app, "ERROR connection lost", topic="Apple TV connection", status="open"
    )
    b = await seed.issue(
        nas, lib, "WARNING response without request", topic="apple tv connection", status="open"
    )
    c = await seed.issue(nas, app, "ERROR reconnected", topic="Apple TV connection", status="open")
    done = await seed.issue(nas, app, "ERROR old", topic="Apple TV connection", status="resolved")
    alone = await seed.issue(nas, app, "ERROR disk", topic="Disk filling up")
    blank = await seed.issue(nas, app, "ERROR blank", topic="")
    far = await seed.issue(
        other, elsewhere, "ERROR far", topic="Apple TV connection", status="open"
    )
    body = (await signed_in.get("/api/issues")).json()
    rows = {i["id"]: i for i in body["issues"]}
    key = "topic:apple tv connection"
    # Related: same topic whatever its case, on any host, not resolved, not itself.
    assert [rows[i]["related"] for i in (a, b, c, far)] == [3, 3, 3, 3]
    assert [rows[i]["fold"] for i in (a, b, c, far)] == [key] * 4
    assert rows[b]["topic"] == "apple tv connection"
    assert (rows[alone]["related"], rows[alone]["fold"]) == (0, None)
    assert (rows[blank]["related"], rows[blank]["fold"]) == (0, None)
    [fold] = [f for f in body["folds"] if f["key"].startswith("topic:")]
    assert fold["key"] == key and fold["count"] == 4
    assert fold["hosts"] == 2
    assert fold["label"].lower() == "apple tv connection"
    # The filter by topic lists a host's set, as the fold's link to the rest does.
    listed = (
        await signed_in.get(
            "/api/issues", params={"source_id": nas, "topic": "APPLE TV connection"}
        )
    ).json()
    assert sorted(i["id"] for i in listed["issues"]) == sorted([a, b, c])
    with_resolved = (
        await signed_in.get(
            "/api/issues",
            params={"source_id": nas, "topic": "Apple TV connection", "status": "all"},
        )
    ).json()
    assert done in [i["id"] for i in with_resolved["issues"]]
    # Under a filter that leaves one of the set, there is nothing to fold.
    one = (await signed_in.get("/api/issues", params={"q": "reconnected"})).json()
    assert [f for f in one["folds"] if f["key"].startswith("topic:")] == []


async def test_the_detail_lists_the_related_issues(signed_in: AsyncClient, seed: Seed) -> None:
    nas = await seed.source("nas")
    app = await seed.stream(nas, "app")
    a = await seed.issue(nas, app, "ERROR connection lost", topic="Apple TV connection")
    b = await seed.issue(nas, app, "ERROR reconnected", topic="Apple TV connection")
    await seed.issue(nas, app, "ERROR old", topic="Apple TV connection", status="resolved")
    body = (await signed_in.get(f"/api/issues/{a}")).json()
    assert body["related"] == 1
    assert [r["id"] for r in body["related_issues"]] == [b]
    assert body["related_issues"][0]["title"] == "ERROR reconnected"
    lone = await seed.issue(nas, app, "ERROR disk")
    assert (await signed_in.get(f"/api/issues/{lone}")).json()["related_issues"] == []


async def test_a_topic_filter_out_of_bounds_is_refused(signed_in: AsyncClient) -> None:
    r = await signed_in.get("/api/issues", params={"topic": "x" * 61})
    assert r.status_code == 422
    assert r.json()["detail"] == "topic must be 1 to 60 characters."


async def test_a_topic_fold_counts_exactly_the_rows_that_carry_its_key(
    signed_in: AsyncClient, seed: Seed
) -> None:
    nas = await seed.source("nas")
    app = await seed.stream(nas, "app")
    topic = "Apple TV connection"
    a = await seed.issue(nas, app, "ERROR one", topic=topic, status="open")
    b = await seed.issue(nas, app, "ERROR two", topic=topic, status="open")
    gone = [
        await seed.issue(nas, app, f"ERROR gone {n}", topic=topic, status="resolved")
        for n in range(3)
    ]
    # A check of the host as a whole that no fold words describe.
    down = await seed.observation(nas, None, "unreachable", topic=topic)
    body = (await signed_in.get("/api/issues", params={"status": "all"})).json()
    key = "topic:apple tv connection"
    carrying = sorted(i["id"] for i in body["issues"] if i["fold"] == key)
    assert carrying == sorted([a, b])
    [fold] = [f for f in body["folds"] if f["key"] == key]
    assert fold["count"] == len(carrying)
    rows = {i["id"]: i for i in body["issues"]}
    assert all(rows[g]["fold"] is None for g in gone)
    assert rows[down]["fold"] is None


async def test_title_is_an_exact_filter(signed_in: AsyncClient, seed: Seed) -> None:
    db = await seed.source("db-1")
    app = await seed.stream(db, "web-1")
    exact = await seed.issue(db, app, "a%b")
    await seed.issue(db, app, "axb")
    await seed.issue(db, app, "A%B")
    body = (await signed_in.get("/api/issues", params={"title": "a%b"})).json()
    assert [i["id"] for i in body["issues"]] == [exact]
    for title in ("", "x" * 2001):
        r = await signed_in.get("/api/issues", params={"title": title})
        assert r.status_code == 422
        assert r.json()["detail"] == "title must be 1 to 2000 characters."
    ok = await signed_in.get("/api/issues", params={"title": "x" * 2000})
    assert ok.status_code == 200


# --- by what to do ----------------------------------------------------------------------------


async def bucket_ids(client: AsyncClient, bucket: str, **query: str | int) -> list[int]:
    """Every id of a bucket, read to the end through its cursor."""
    found: list[int] = []
    cursor: str | None = None
    while True:
        params: dict[str, str | int] = {"status": "open", "bucket": bucket, **query}
        if cursor is not None:
            params["after"] = cursor
        body = (await client.get("/api/issues", params=params)).json()
        found += [i["id"] for i in body["issues"]]
        cursor = body["cursor"]
        if cursor is None:
            return found


async def test_bucket_reads_page_to_the_end(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    live = [
        await seed.issue(
            source, app, f"live {n}", status="open", last_seen_ms=seed.now_ms - n * MIN
        )
        for n in range(7)
    ]
    for n in range(5):
        await seed.issue(source, app, f"old {n}", status="open", last_seen_ms=seed.now_ms - DAY)
    got = await bucket_ids(signed_in, "live", limit=3)
    assert got == live


async def test_bucket_paging_survives_a_pass_between_pages(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    waiting = [
        await seed.issue(
            source, app, f"w {n}", status="open", last_seen_ms=seed.now_ms - (2 + n) * H
        )
        for n in range(6)
    ]
    first = (
        await signed_in.get("/api/issues", params={"status": "open", "bucket": "wait", "limit": 3})
    ).json()
    shown = [i["id"] for i in first["issues"]]
    # A pass sees one not yet shown again, which moves it to the live group.
    await seed.update(schema.issues, waiting[4], last_seen_ms=seed.now_ms)
    rest = (
        await signed_in.get(
            "/api/issues",
            params={"status": "open", "bucket": "wait", "limit": 3, "after": first["cursor"]},
        )
    ).json()
    later = [i["id"] for i in rest["issues"]]
    assert not set(shown) & set(later)
    assert sorted(shown + later) == sorted(i for i in waiting if i != waiting[4])


@pytest.mark.parametrize(
    ("query", "detail"),
    [
        ({"status": "resolved", "bucket": "live"}, "bucket can only be given with status=open."),
        ({"bucket": "soon"}, "bucket must be needs, live, wait, stopped or aside."),
        ({"bucket": "live", "after": "@@"}, "after is not a cursor this list gave."),
        ({"after": "abc"}, "after can only be given with bucket."),
    ],
)
async def test_bucket_parameters_are_refused_plainly(
    signed_in: AsyncClient, query: dict[str, str], detail: str
) -> None:
    r = await signed_in.get("/api/issues", params=query)
    assert (r.status_code, r.json()) == (422, {"detail": detail})


async def test_a_read_without_totals_gives_the_same_rows_and_no_totals(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    await seed.issue(source, app, "ERROR one", status="open")
    await seed.issue(source, app, "ERROR two", status="open")

    for query in ({"bucket": "live"}, {}):
        whole = (await signed_in.get("/api/issues", params=query)).json()
        bare = (await signed_in.get("/api/issues", params={**query, "totals": "0"})).json()
        assert bare["totals"] is None
        assert whole["totals"]["open"] == 2
        assert {k: v for k, v in bare.items() if k != "totals"} == {
            k: v for k, v in whole.items() if k != "totals"
        }


@pytest.mark.parametrize("value", ["1", "no", "false", ""])
async def test_totals_is_refused_plainly(signed_in: AsyncClient, value: str) -> None:
    r = await signed_in.get("/api/issues", params={"totals": value})
    assert (r.status_code, r.json()) == (422, {"detail": "totals must be 0."})


@pytest.mark.parametrize(
    ("query", "detail"),
    [
        ({"suggested": "1"}, "suggested can only be given with bucket."),
        ({"bucket": "live", "suggested": "true"}, "suggested must be 1."),
        ({"bucket": "live", "suggested": "0"}, "suggested must be 1."),
        ({"bucket": "aside", "suggested": "1"}, "suggested cannot be given with bucket=aside."),
    ],
)
async def test_suggested_is_refused_plainly(
    signed_in: AsyncClient, query: dict[str, str], detail: str
) -> None:
    r = await signed_in.get("/api/issues", params=query)
    assert (r.status_code, r.json()) == (422, {"detail": detail})


async def test_a_suggested_read_gives_the_rows_with_a_suggestion_and_the_count(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    quiet = await seed.issue(source, app, "ERROR quiet", status="open")
    said = await seed.issue(
        source,
        app,
        "ERROR said",
        status="open",
        verdict={"by": "model", "action": "mute_day"},
    )
    body = (await signed_in.get("/api/issues", params={"bucket": "live", "suggested": "1"})).json()
    assert [row["id"] for row in body["issues"]] == [said]
    assert body["totals"]["suggestions"] == 1
    assert quiet not in [row["id"] for row in body["issues"]]


async def test_totals_count_buckets_under_filters_and_unread(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    other = await seed.source("other")
    app = await seed.stream(source, "app")
    await seed.stream(other, "broken", last_error="The log broke off.")
    await seed.issue(source, app, "a", status="open", last_seen_ms=seed.now_ms - MIN)
    await seed.issue(source, app, "b", status="open", last_seen_ms=seed.now_ms - DAY)
    await seed.issue(other, None, "c", status="open", severity="ignore")
    every = (await signed_in.get("/api/issues")).json()["totals"]
    assert every["buckets"] == {"needs": 0, "live": 1, "wait": 0, "stopped": 1, "aside": 1}
    assert every["unread"] == 1
    one = (await signed_in.get("/api/issues", params={"source_id": source})).json()["totals"]
    assert one["buckets"] == {"needs": 0, "live": 1, "wait": 0, "stopped": 1, "aside": 0}
    dashboard = (await signed_in.get("/api/dashboard")).json()
    assert every["next_digest_ms"] == dashboard["next_digest_ms"]


async def test_needs_and_unread_equal_the_dashboard(signed_in: AsyncClient, seed: Seed) -> None:
    far = await seed.source("far", unreachable_since_ms=seed.now_ms - 20 * MIN, last_error="Gone.")
    await seed.observation(far, None, "unreachable", status="open", hard_rule=True)
    near = await seed.source("near")
    app = await seed.stream(near, "app")
    await seed.stream(near, "broken", last_error="The log broke off.")
    await seed.issue(near, app, "crash", status="open", hard_rule=True)
    totals = (await signed_in.get("/api/issues")).json()["totals"]
    dashboard = (await signed_in.get("/api/dashboard")).json()
    assert totals["buckets"]["needs"] + totals["unread"] == dashboard["verdict"]["needs"] == 3


async def test_rows_carry_bucket_hours_presence_and_action(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    now = seed.now_ms
    action = {"by": "model", "base": "digest", "summary": "s", "action": "ignore_pattern"}
    log = await seed.issue(source, app, "log", status="open", verdict=action)
    await seed.put(schema.issue_hours, issue_id=log, hour_ms=now - now % H, count=5)
    obs = await seed.observation(
        source,
        None,
        "devices_offline:a",
        status="open",
        verdict=action,
        episode_started_ms=now - 3 * H,
        last_seen_ms=now,
    )
    await seed.insert(
        schema.issue_events, issue_id=obs, at_ms=now - 3 * H, type="created", detail={}
    )
    done = await seed.issue(source, app, "done", status="resolved")
    rows = {
        i["id"]: i
        for i in (await signed_in.get("/api/issues", params={"status": "all"})).json()["issues"]
    }
    assert (rows[log]["bucket"], rows[log]["last_day"][23], rows[log]["present"]) == (
        "live",
        5,
        None,
    )
    assert rows[log]["action"] == "ignore_pattern"
    assert rows[obs]["present"][-4:] == [True] * 4 and rows[obs]["present"][:19] == [False] * 19
    assert rows[obs]["action"] is None
    assert (rows[done]["bucket"], len(rows[done]["last_day"])) == (None, 24)


async def test_bucket_folds_count_within_the_bucket(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    now = seed.now_ms
    await seed.issue(source, app, "a", status="open", topic="Tunnel", last_seen_ms=now - MIN)
    await seed.issue(source, app, "b", status="open", topic="Tunnel", last_seen_ms=now - DAY)

    async def folds(bucket: str) -> list[str]:
        params = {"status": "open", "bucket": bucket}
        body = (await signed_in.get("/api/issues", params=params)).json()
        return [f["key"] for f in body["folds"]]

    assert await folds("live") == ["topic:tunnel"]
    assert await folds("stopped") == []


async def test_a_host_down_before_its_issue_is_raised_is_counted(
    signed_in: AsyncClient, seed: Seed
) -> None:
    # Unreachable for less than the time before its issue is raised.
    await seed.source("far", unreachable_since_ms=seed.now_ms - 2 * MIN, last_error="Gone.")
    totals = (await signed_in.get("/api/issues")).json()["totals"]
    dashboard = (await signed_in.get("/api/dashboard")).json()
    assert totals["down"] == 1
    assert (
        totals["buckets"]["needs"] + totals["unread"] + totals["down"]
        == dashboard["verdict"]["needs"]
        == 1
    )


async def test_a_host_down_and_turned_off_is_set_aside(signed_in: AsyncClient, seed: Seed) -> None:
    off = await seed.source(
        "off", enabled=False, unreachable_since_ms=seed.now_ms - H, last_error="Gone."
    )
    await seed.observation(off, None, "unreachable", status="open", hard_rule=True)
    totals = (await signed_in.get("/api/issues")).json()["totals"]
    dashboard = (await signed_in.get("/api/dashboard")).json()
    assert totals["buckets"]["needs"] == 0 and totals["buckets"]["aside"] == 1
    assert totals["down"] == 0
    assert dashboard["verdict"]["needs"] == 0


async def test_a_filtered_list_counts_only_its_own_unread_streams_and_down_hosts(
    signed_in: AsyncClient, seed: Seed
) -> None:
    near = await seed.source("near")
    await seed.stream(near, "broken", last_error="The log broke off.")
    await seed.source("far", unreachable_since_ms=seed.now_ms - 2 * MIN, last_error="Gone.")
    every = (await signed_in.get("/api/issues")).json()["totals"]
    assert (every["unread"], every["down"]) == (1, 1)
    one = (await signed_in.get("/api/issues", params={"source_id": near})).json()["totals"]
    assert (one["unread"], one["down"]) == (1, 0)
    # A search is about issues, which neither is.
    searched = (await signed_in.get("/api/issues", params={"q": "disk"})).json()["totals"]
    assert (searched["unread"], searched["down"]) == (0, 0)
    # The tab's count stays the hub's.
    assert one["needs"] == every["needs"] == 2


async def test_totals_count_the_open_suggestions_to_ignore_a_topic(
    signed_in: AsyncClient, seed: Seed
) -> None:
    for n in range(3):
        await seed.suggestion(IGNORE_TOPIC, f"{IGNORE_TOPIC}:1:topic {n}")
    await seed.suggestion(IGNORE_TOPIC, f"{IGNORE_TOPIC}:1:decided", status="dismissed")
    await seed.suggestion("dependency", "depends:1:2")
    # Whatever the list's filters, as it is a count of the Tuning page's.
    for params in ({}, {"q": "disk"}):
        totals = (await signed_in.get("/api/issues", params=params)).json()["totals"]
        assert totals["ignore_suggestions"] == 3


async def test_the_list_gives_the_hubs_clock(signed_in: AsyncClient, seed: Seed) -> None:
    body = (await signed_in.get("/api/issues")).json()
    assert body["now_ms"] == seed.now_ms


async def test_resolving_says_whether_it_changed_anything(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    issue = await seed.issue(source, app, "x", status="open")
    first = await signed_in.post(
        f"/api/issues/{issue}/resolve", headers=await csrf_headers(signed_in)
    )
    again = await signed_in.post(
        f"/api/issues/{issue}/resolve", headers=await csrf_headers(signed_in)
    )
    assert (first.json()["changed"], again.json()["changed"]) == (True, False)


async def test_a_host_that_is_down_leads_needs_you(signed_in: AsyncClient, seed: Seed) -> None:
    near = await seed.source("near")
    app = await seed.stream(near, "app")
    crash = await seed.issue(near, app, "crash", status="open", hard_rule=True)
    far = await seed.source("far", unreachable_since_ms=seed.now_ms - H, last_error="Gone.")
    down = await seed.observation(
        far, None, "unreachable", status="open", hard_rule=True, last_seen_ms=seed.now_ms - 3 * H
    )
    got = await bucket_ids(signed_in, "needs")
    assert got == [down, crash]


async def test_the_list_filters_by_type_and_counts_each(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    error = await seed.issue(source, app, "e", status="open", level=40)
    await seed.issue(source, app, "e2", status="open", level=40)
    warning = await seed.issue(source, app, "w", status="open", level=30)
    info = await seed.issue(source, app, "i", status="open", level=20)
    crit = await seed.issue(source, app, "c", status="open", level=50)
    odd = await seed.issue(source, app, "x", status="open", level=None)
    obs = await seed.observation(source, None, "x:y", status="open")
    await seed.issue(source, app, "gone", status="resolved", level=40)
    totals = (await signed_in.get("/api/issues")).json()["totals"]
    assert totals["types"] == {
        "observation": 1,
        "critical": 1,
        "error": 2,
        "warning": 1,
        "info": 1,
        "debug": 0,
        "other": 1,
    }
    got = {
        t: sorted((await ids(signed_in, type=t))[0])
        for t in ("observation", "critical", "warning", "info", "other")
    }
    assert got == {
        "observation": [obs],
        "critical": [crit],
        "warning": [warning],
        "info": [info],
        "other": [odd],
    }
    assert error in (await ids(signed_in, type="error"))[0]
    # The counts follow the other filters but not the type itself.
    one = (await signed_in.get("/api/issues", params={"type": "error"})).json()["totals"]
    assert one["types"]["warning"] == 1
    bad = await signed_in.get("/api/issues", params={"type": "loud"})
    assert bad.json() == {
        "detail": "type must be observation, critical, error, warning, info, debug or other."
    }


async def test_looked_answers_since(signed_in: AsyncClient, clock: Clock) -> None:
    first = clock.now_ms
    headers = await csrf_headers(signed_in)
    r = await signed_in.post("/api/issues/looked", headers=headers)
    assert (r.status_code, r.json()) == (200, {"since_ms": None})
    clock.advance(31 * MIN)
    r = await signed_in.post("/api/issues/looked", headers=await csrf_headers(signed_in))
    assert (r.status_code, r.json()) == (200, {"since_ms": first})


async def test_looked_needs_the_csrf_token(signed_in: AsyncClient) -> None:
    r = await signed_in.post("/api/issues/looked")
    assert r.status_code == 403


async def test_since_counts_arrive_only_when_asked(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    since = seed.now_ms - 2 * H
    await seed.issue(
        source, app, "ERROR fresh", hard_rule=True, status="open", first_seen_ms=since + MIN
    )
    plain = (await signed_in.get("/api/issues")).json()
    assert "since" not in plain["totals"]
    asked = (await signed_in.get("/api/issues", params={"since": since})).json()
    assert asked["totals"]["since"] == {"needs": 1, "new": 0, "stopped": 0}


@pytest.mark.parametrize("since", ["0", "-1", "soon", "1.5", "", "9" * 30])
async def test_since_must_be_a_positive_whole_number(signed_in: AsyncClient, since: str) -> None:
    r = await signed_in.get("/api/issues", params={"since": since})
    assert (r.status_code, r.json()) == (422, {"detail": "since must be a positive whole number."})


async def window(
    engine: AsyncEngine, seed: Seed, *, settled: bool = False, limit_ms: int | None = None
) -> int:
    return await seed.insert(
        schema.maintenance_windows,
        start_ms=seed.now_ms - H,
        end_ms=seed.now_ms - 20 * MIN,
        limit_ms=seed.now_ms if limit_ms is None else limit_ms,
        settled_ms=seed.now_ms if settled else None,
    )


async def test_held_issue_not_in_needs_and_in_live(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    held = await seed.issue(source, stream, "ERROR held", maintenance_id=await window(engine, seed))
    plain = await seed.issue(source, stream, "ERROR plain")
    assert (await ids(signed_in, bucket="needs"))[0] == [plain]
    assert (await ids(signed_in, bucket="live"))[0] == [held]
    totals = (await signed_in.get("/api/issues")).json()["totals"]["buckets"]
    assert (totals["needs"], totals["live"]) == (1, 1)
    dashboard = (await signed_in.get("/api/dashboard")).json()
    assert dashboard["verdict"]["needs"] == 1
    assert [n["issue_id"] for n in dashboard["needs"]] == [plain]
    assert (await signed_in.get("/api/attention")).json()["needs"] == 1


async def test_needs_returns_once_window_settled(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    held = await seed.issue(source, stream, "ERROR held", maintenance_id=await window(engine, seed))
    assert (await ids(signed_in, bucket="needs"))[0] == []
    async with engine.begin() as conn:
        await conn.execute(sa.update(schema.maintenance_windows).values(settled_ms=seed.now_ms))
    assert (await ids(signed_in, bucket="needs"))[0] == [held]
    assert (await signed_in.get("/api/dashboard")).json()["verdict"]["needs"] == 1


async def test_a_held_issue_is_not_the_lanes_need(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await seed.issue(source, stream, "ERROR held", maintenance_id=await window(engine, seed))
    [lane] = (await signed_in.get("/api/sources/lanes", params={"hours": 4})).json()["lanes"]
    assert lane["need"] is None


async def test_a_window_nothing_settled_hides_nothing_past_its_limit_and_grace(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    inside = await seed.issue(
        source,
        stream,
        "ERROR inside",
        maintenance_id=await window(engine, seed, limit_ms=seed.now_ms - GRACE_MS + 1),
    )
    past = await seed.issue(
        source,
        stream,
        "ERROR past",
        maintenance_id=await window(engine, seed, limit_ms=seed.now_ms - GRACE_MS),
    )
    assert (await ids(signed_in, bucket="needs"))[0] == [past]
    assert (await ids(signed_in, bucket="live"))[0] == [inside]
    assert (await signed_in.get("/api/dashboard")).json()["verdict"]["needs"] == 1


async def group_details(client: AsyncClient, ids: list[int]) -> Any:
    r = await client.post(
        "/api/issues/agent-details", json={"ids": ids}, headers=await csrf_headers(client)
    )
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_group_report_holds_every_issue_whatever_the_model_suggested(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source("nas")
    app = await seed.stream(source, "app")
    fix = await seed.issue(
        source, app, "ERROR fix", topic="Disk full", status="open", verdict=VERDICT
    )
    mute = await seed.issue(
        source,
        app,
        "ERROR mute",
        topic="Disk full",
        status="open",
        verdict=VERDICT | {"action": "mute_day", "summary": "Muted reading"},
    )
    fallback = await seed.issue(
        source,
        app,
        "ERROR fallback",
        topic="Disk full",
        status="open",
        verdict=VERDICT | {"by": "fallback", "summary": "Triage failed"},
    )
    unread = await seed.issue(source, app, "ERROR unread", topic="Disk full")
    await seed.insert(
        schema.issue_samples, issue_id=mute, at_ms=seed.now_ms - H, slot="first", text="a sample"
    )
    body = await group_details(signed_in, [fix, mute, fallback, unread, fix])
    assert body["members"] == 4 and body["included"] == 4 and body["unread"] == 0
    text = body["text"]
    sections = text.split("## Issue ")[1:]
    assert [s.split("\n", 1)[0] for s in sections] == ["1 of 4", "2 of 4", "3 of 4", "4 of 4"]
    for section, title in zip(
        sections, ("ERROR fix", "ERROR mute", "ERROR fallback", "ERROR unread"), strict=True
    ):
        assert title in section.split("untrusted", 1)[1]
    assert "Disk full" in sections[0] and "Muted reading" in sections[1]
    assert "a sample" in sections[1].split("untrusted", 1)[1]
    # A reading the model did not write is not passed off as one.
    assert "Triage failed" not in sections[2]
    assert "No language model has read these logs." in sections[3]


async def test_a_group_report_says_which_issues_it_could_not_read(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    one = await seed.issue(source, None, "ERROR one", status="open")
    body = await group_details(signed_in, [one, 999_999])
    assert body["members"] == 2 and body["included"] == 1 and body["unread"] == 1
    assert "could not read 1 of them" in body["text"]
    gone = await group_details(signed_in, [999_998])
    assert gone == {"text": None, "members": 1, "included": 0, "unread": 1}


async def test_a_group_report_is_bounded(
    signed_in: AsyncClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    from panoptes.api import issues as issues_api

    monkeypatch.setattr(issues_api, "MAX_GROUP_DETAILS", 2)
    source = await seed.source()
    made = [await seed.issue(source, None, f"ERROR {n}", status="open") for n in range(3)]
    body = await group_details(signed_in, made)
    assert body["members"] == 3 and body["included"] == 2
    assert "other 1 were left out" in body["text"]


@pytest.mark.parametrize("ids", [[], [0], [-1], [2**63], list(range(1, 1002)), ["1"], [1.5]])
async def test_a_group_report_refuses_what_cannot_be_a_group(
    signed_in: AsyncClient, ids: list[Any]
) -> None:
    r = await signed_in.post(
        "/api/issues/agent-details", json={"ids": ids}, headers=await csrf_headers(signed_in)
    )
    assert r.status_code == 422


async def test_a_group_report_needs_the_csrf_token(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    one = await seed.issue(source, None, "ERROR one")
    r = await signed_in.post("/api/issues/agent-details", json={"ids": [one]})
    assert r.status_code == 403


@pytest.mark.parametrize(
    "given",
    ["3", [3, 1], {"episodes": "3", "facts": 1}, {"episodes": 3}, {"episodes": True, "facts": 1}],
)
async def test_what_a_verdict_says_it_was_given_is_read_only_as_two_counts(
    signed_in: AsyncClient, seed: Seed, given: object
) -> None:
    source = await seed.source()
    issue = await seed.issue(
        source, None, "ERROR x", status="open", verdict=VERDICT | {"given": given}
    )
    body = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert body["assessment"]["given"] is None


async def test_detail_of_an_issue_seen_once_has_no_earlier_time(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR x", status="open")
    assert (await signed_in.get(f"/api/issues/{issue}")).json()["before"] is None


async def test_detail_lists_the_earlier_times_and_their_counts(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    source = await seed.source()
    issue = await seed.issue(
        source, None, "ERROR x", status="returned", first_seen_ms=now - 20 * DAY
    )
    began = [now - 20 * DAY]
    for n in range(7):
        ended = began[-1] + (n + 1) * H
        for kind, at_ms, detail in (
            ("alert_sent", began[-1] + MIN, {}),
            ("muted", began[-1] + 2 * MIN, {"by": "owner"}),
            ("resolved", ended, {}),
            ("returned", ended + DAY, {}),
        ):
            await seed.insert(
                schema.issue_events, issue_id=issue, at_ms=at_ms, type=kind, detail=detail
            )
        began.append(ended + DAY)
    before = (await signed_in.get(f"/api/issues/{issue}")).json()["before"]
    latest = before.pop("latest")
    assert before == {
        "episodes": 7,
        "alerted": 7,
        "muted": 7,
        "ignored": 0,
        "resolved_by_owner": 0,
        "cleared_alone": 7,
        "usual_minutes": 240,
        "this_time_minutes": (now - began[7]) // MIN,
        "said_expected": 0,
        "said_noise": 0,
        "said_will_fix": 0,
        "said_not_mine": 0,
    }
    # The latest five, oldest first.
    assert [one["began_ms"] for one in latest] == began[2:7]
    assert latest[-1] == {
        "began_ms": began[6],
        "ended_ms": began[6] + 7 * H,
        "alerted": True,
        "muted": True,
        "ignored": False,
        "by_owner": False,
        "why": None,
        "fix": None,
    }
