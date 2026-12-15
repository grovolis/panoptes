"""The daily digest: what it holds, the digest model's request and answer, the list it falls back
to, the all-clear, and how it is stored and sent."""

import asyncio
import json
import logging
from datetime import UTC
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from fakes.anthropic import FakeAnthropic
from fakes.notify import FakeSmtp, FakeWebhook
from fakes.server import RawText, Status
from panoptes.api.app import create_app
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.digest import make
from panoptes.digest.content import (
    DigestAlone,
    DigestInput,
    DigestItem,
    DigestUpgrade,
    DigestWindow,
    digest_input,
)
from panoptes.digest.make import (
    ALL_CLEAR_TEXT,
    FOOTER,
    DigestGlance,
    DigestState,
    digest_message,
    make_digest,
)
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import THINKING_TOKENS, Provider
from panoptes.notify.courier import deliver_due
from panoptes.notify.email_html import DARK
from panoptes.notify.message import Item, LaneRow, Message, Section, render
from panoptes.pipeline.redact import Redactor
from panoptes.store import digests as digests_store
from panoptes.store import spot_checks
from panoptes.store.folds import fold_label
from panoptes.store.lanes import lane_cells
from panoptes.store.maintenance import EventRef
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.notify import Assignment, add_channel, set_notification_settings
from panoptes.store.secrets import put_secret
from panoptes.store.settings import set_setting
from panoptes.store.spikes import NamedSpike, Spike
from panoptes.store.spot_checks import SpotCheck
from panoptes.store.views import Need, Ref, read_lanes, read_needs
from panoptes.triage.request import BuiltRequest, StreamRef, TriageGroup, build_request
from seed import DAY, MIN, H, Seed

# 2027-01-15T08:00:00Z, the default digest time on that day.
T = 1_800_000_000_000
NOW = T + 10_000
START = T - DAY
KEY = "test-key-not-real"
BASE = "https://panoptes.example.org"
REDACTOR = Redactor()
DIGEST = Assignment(False, True, False)
SUMMARY = {
    "broke": "The web server lost its database.",
    "still_broken": "The backup has failed twice.",
    "can_wait": "",
}


@pytest.fixture
def seed(engine: AsyncEngine) -> Seed:
    return Seed(engine, NOW)


@pytest.fixture
def model(fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch) -> FakeAnthropic:
    def provider(preset: Any, job: Any, key: str | None) -> Provider:
        # The Anthropic preset has a fixed address; the fake stands in for it.
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(make, "build_provider", provider)
    return fake_anthropic


async def configure(
    engine: AsyncEngine, box: SecretBox, *, key: bool = True, **changes: Any
) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"digest": {"preset": "anthropic"}} | changes, box=box)
        if key:
            await put_secret(conn, box, key_name("anthropic"), KEY, 0)


async def notifications(engine: AsyncEngine, **changes: Any) -> None:
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"digest_timezone": "UTC"} | changes)


async def channel(engine: AsyncEngine, box: SecretBox, url: str = "json://example.org/hook") -> int:
    async with engine.begin() as conn:
        added = await add_channel(
            conn, box, name="Mail", kind="apprise", assignment=DIGEST, url=url, now_ms=0
        )
    return added.id


async def rows(engine: AsyncEngine, table: sa.Table, *where: Any) -> list[Any]:
    async with engine.connect() as conn:
        return list(
            await conn.execute(sa.select(table).where(*where).order_by(*table.primary_key.columns))
        )


async def one_issue(seed: Seed, title: str = "Database connection refused", **values: Any) -> int:
    source = await seed.source("nas")
    stream = await seed.stream(source, "web")
    return await seed.issue(
        source,
        stream,
        title,
        status="open",
        severity="alert",
        verdict={"summary": "The web server cannot reach its database."},
        **values,
    )


def text_of(row: Any) -> tuple[str, str]:
    return render(Message.from_json(row.message), "text")


async def message_of(engine: AsyncEngine) -> Message:
    [notification] = await rows(engine, schema.notifications)
    return Message.from_json(notification.message)


async def test_items_by_category(engine: AsyncEngine, seed: Seed) -> None:
    source = await seed.source("nas")
    web = await seed.stream(source, "web")
    db = await seed.stream(source, "db")
    watched = await seed.source("pi")
    # Its first read ended within the period, so this is its first digest.
    learnt = await seed.source("nuc", first_read_ms=T - 2 * H, first_look_ms=T - 2 * H)
    new = await seed.issue(
        source, web, "new", status="open", severity="digest", episode_started_ms=T - H
    )
    worse = await seed.issue(
        source,
        db,
        "worse",
        status="worse",
        severity="alert",
        first_seen_ms=T - 3 * DAY,
        episode_started_ms=T - 3 * DAY,
        escalated_ms=T - 2 * H,
    )
    still = await seed.issue(
        source,
        web,
        "still",
        status="open",
        first_seen_ms=T - 3 * DAY,
        episode_started_ms=T - 3 * DAY,
    )
    fixed = await seed.issue(
        source,
        None,
        "fixed",
        status="resolved",
        severity="digest",
        first_seen_ms=T - 3 * DAY,
        episode_started_ms=T - 3 * DAY,
        resolved_ms=T - 5 * H,
    )
    await seed.issue(
        source,
        web,
        "fixed long ago",
        status="resolved",
        first_seen_ms=T - 9 * DAY,
        episode_started_ms=T - 9 * DAY,
        resolved_ms=T - 2 * DAY,
    )
    await seed.issue(source, web, "noise", status="open", severity="ignore")
    await seed.issue(source, web, "muted", status="open", muted_until_ms=T + DAY)
    baseline = await seed.issue(
        learnt,
        None,
        "baseline",
        status="open",
        baseline=True,
        first_seen_ms=T - 3 * DAY,
        episode_started_ms=T - 3 * DAY,
    )
    restarts = await seed.observation(
        watched, None, "restart_loop", status="open", episode_started_ms=T - H
    )
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.issue_hours),
            [
                {"issue_id": new, "hour_ms": T - H, "count": 4},
                {"issue_id": new, "hour_ms": T - 2 * DAY, "count": 50},
            ],
        )
    async with engine.connect() as conn:
        found = await digest_input(conn, START, T)
    by_id = {item.issue_id: item for item in found.items}
    assert {i: by_id[i].category for i in by_id} == {
        new: "new",
        worse: "worse",
        still: "open",
        fixed: "fixed",
        baseline: "open",
        restarts: "new",
    }
    # The ones that alert first.
    assert found.items[0].issue_id == worse
    assert by_id[baseline].already_there and not by_id[still].already_there
    assert by_id[new].count == 4 and by_id[new].stream == "web"
    assert by_id[restarts].kind == "observation" and by_id[new].kind == "log"
    assert by_id[restarts].to_json()["kind"] == "observation"
    assert by_id[fixed].stream is None and by_id[fixed].source == "nas"
    assert (found.muted, found.ignored) == (1, 1)
    assert found.counts == {
        "nas": {"web": {"new": 1, "open": 1}, "db": {"worse": 1}, "": {"fixed": 1}},
        "nuc": {"": {"open": 1}},
        "pi": {"": {"new": 1}},
    }


async def test_a_topic_is_one_line_in_each_category(engine: AsyncEngine, seed: Seed) -> None:
    a = await seed.source("nas-a")
    b = await seed.source("box-b")
    cams = [await seed.stream(a, "bridge"), await seed.stream(a, "recorder")]
    cams.append(await seed.stream(b, "bridge"))
    new = dict(status="open", severity="digest", episode_started_ms=T - H)
    dropped = [
        await seed.issue(source, stream, f"camera {n} dropped", topic=topic, **new)
        for n, (source, stream, topic) in enumerate(
            [
                (a, cams[0], "Camera stream dropped"),
                (a, cams[1], "camera stream DROPPED"),
                (b, cams[2], "Camera stream dropped"),
                (a, cams[0], "Camera stream dropped"),
            ]
        )
    ]
    # The same topic in another category is a line of its own there.
    still = await seed.issue(
        a,
        cams[0],
        "camera old",
        status="open",
        severity="digest",
        topic="Camera stream dropped",
        first_seen_ms=T - 3 * DAY,
        episode_started_ms=T - 3 * DAY,
    )
    # Without a topic, each issue is its own line.
    lone = [
        await seed.issue(
            a,
            cams[0],
            f"untold {n}",
            status="open",
            severity="digest",
            **{"episode_started_ms": T - H},
        )
        for n in range(2)
    ]
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.issue_hours),
            [{"issue_id": i, "hour_ms": T - H, "count": 5} for i in dropped],
        )
    async with engine.connect() as conn:
        found = await digest_input(conn, START, T)
    lines = [(item.category, item.topic) for item in found.items]
    assert lines.count(("new", "Camera stream dropped")) == 1
    assert len(found.items) == 4
    [line] = [item for item in found.items if item.category == "new" and item.topic]
    assert set(line.issue_ids) == set(dropped) and line.issue_id in dropped
    assert (line.issues, line.hosts, line.streams, line.count) == (4, 2, 3, 20)
    [old] = [item for item in found.items if item.category == "open"]
    assert old.issue_id == still and (old.issues, old.hosts, old.streams) == (1, 1, 1)
    assert {item.issue_id for item in found.items if item.topic is None} == set(lone)
    stored = line.to_json()
    assert (stored["issues"], stored["hosts"], stored["streams"]) == (4, 2, 3)
    assert sorted(stored["issue_ids"]) == sorted(dropped)
    # The sources' counts still count issues, and the lines account for every one of them.
    assert sum(item.issues for item in found.items) == sum(
        n for streams in found.counts.values() for by in streams.values() for n in by.values()
    )
    assert found.counts["nas-a"]["bridge"] == {"new": 4, "open": 1}


async def test_an_observation_s_item_counts_its_episodes_in_the_period(
    engine: AsyncEngine, seed: Seed
) -> None:
    house = await seed.source("house")
    offline = await seed.observation(
        house, None, "device_offline:d1", status="open", count=12, episode_started_ms=T - 3 * DAY
    )
    # One episode before the period, running into it, and three in it, the last still going.
    await seed.spell(offline, START - H, START + 20 * MIN)
    await seed.spell(offline, T - 10 * H, T - 9 * H)
    await seed.spell(offline, T - 5 * H, T - 5 * H + 40 * MIN)
    await seed.spell(offline, T - H, T, open=True)
    async with engine.connect() as conn:
        [item] = (await digest_input(conn, START, T)).items
    assert (item.count, item.longest_ms, item.held_ms) == (3, 60 * MIN, 180 * MIN)
    assert item.to_json() | {"longest_ms": 60 * MIN, "held_ms": 180 * MIN} == item.to_json()


async def test_the_first_digest_after_the_first_read_lists_its_baseline_as_already_there(
    engine: AsyncEngine, seed: Seed
) -> None:
    # Read for the first time an hour ago: what that read found began within the period, but
    # before Panoptes watched, so it is not news.
    source = await seed.source("pi", first_read_ms=T - H, first_look_ms=T - H)
    issue = await seed.issue(
        source,
        None,
        "there before",
        status="open",
        baseline=True,
        first_seen_ms=T - H,
        episode_started_ms=T - 2 * H,
    )
    async with engine.connect() as conn:
        found = await digest_input(conn, START, T)
    [item] = found.items
    assert (item.issue_id, item.category, item.already_there) == (issue, "open", True)


async def test_a_baseline_issue_that_gets_worse_after_the_first_read_is_worse(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source("pi", first_read_ms=T - 2 * DAY, first_look_ms=T - 2 * DAY)
    issue = await seed.issue(
        source,
        None,
        "worse",
        status="worse",
        baseline=True,
        first_seen_ms=T - 3 * DAY,
        episode_started_ms=T - 3 * DAY,
        escalated_ms=T - H,
    )
    async with engine.connect() as conn:
        [item] = (await digest_input(conn, START, T)).items
    # A change after the first read: news, not something already there.
    assert (item.issue_id, item.category, item.already_there) == (issue, "worse", False)


async def test_a_later_digest_no_longer_calls_a_baseline_issue_already_there(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source("pi", first_read_ms=T - 2 * DAY, first_look_ms=T - 2 * DAY)
    issue = await seed.issue(
        source,
        None,
        "still there",
        status="open",
        baseline=True,
        first_seen_ms=T - 3 * DAY,
        episode_started_ms=T - 3 * DAY,
    )
    async with engine.connect() as conn:
        [item] = (await digest_input(conn, START, T)).items
    assert (item.issue_id, item.category, item.already_there) == (issue, "open", False)


async def test_not_due_and_never_twice(engine: AsyncEngine, box: SecretBox) -> None:
    await notifications(engine)
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.kind == "all_clear"
    assert await make_digest(engine, box, NOW + MIN, redactor=REDACTOR) is None
    assert await make_digest(engine, box, T + DAY - 1, redactor=REDACTOR) is None
    [row] = await rows(engine, schema.digests)
    assert (row.period_start_ms, row.period_end_ms, row.created_ms) == (START, T, NOW)


async def test_digest_with_model(
    engine: AsyncEngine, box: SecretBox, seed: Seed, model: FakeAnthropic
) -> None:
    await notifications(engine, base_url="https://panoptes.example.org")
    await configure(engine, box)
    mail = await channel(engine, box)
    await one_issue(seed)
    model.script(RawText(json.dumps(SUMMARY)))
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and (made.kind, made.reason) == ("summary", None)
    [sent] = model.requests
    assert sent.headers["x-api-key"] == KEY
    body = sent.json
    assert body["model"] == "claude-sonnet-5-5"
    # The owner's limit is the answer's, with room for thinking on top.
    assert (body["max_tokens"], body["output_config"]["effort"]) == (
        2_048 + THINKING_TOKENS,
        "medium",
    )
    assert "tools" not in body
    data = json.loads(model.data_of(body))
    assert data["items"][0]["title"] == "Database connection refused"
    [call] = await rows(engine, schema.model_calls)
    assert (call.job, call.run_id, call.stream_id, call.outcome) == ("digest", None, None, "ok")
    assert call.cost_source == "price_table" and call.input_tokens == 120
    [digest] = await rows(engine, schema.digests)
    assert (digest.kind, digest.reason, digest.summary) == ("summary", None, SUMMARY)
    [notification] = await rows(engine, schema.notifications)
    assert (notification.kind, notification.digest_id) == ("digest", digest.id)
    title, text = text_of(notification)
    assert title == "Digest for 15 January 2027: 1 needs you"
    assert "1. web on nas: The web server cannot reach its database. (New)" in text
    # The model's texts are the web page's; the message leads with what needs the owner.
    assert "lost its database" not in text and "failed twice" not in text
    assert "By source" not in text
    assert text.endswith(f"https://panoptes.example.org/digests/{digest.id}")
    [delivery] = await rows(engine, schema.deliveries)
    assert delivery.channel_id == mail


async def test_the_digest_counts_against_the_caps_triage_shares(
    engine: AsyncEngine, box: SecretBox, seed: Seed, model: FakeAnthropic
) -> None:
    # A token cap smaller than the request: the reservation is refused and nothing is sent.
    await configure(engine, box, monthly_token_cap=1_000)
    await notifications(engine)
    await one_issue(seed)
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and (made.kind, made.reason) == ("list", "capped")
    assert model.requests == [] and await rows(engine, schema.model_calls) == []


async def test_capped_makes_a_list(
    engine: AsyncEngine, box: SecretBox, seed: Seed, model: FakeAnthropic
) -> None:
    await configure(engine, box, monthly_cap_usd="0.01")
    await notifications(engine)
    await channel(engine, box)
    await seed.call(NOW - H, None, "price_table", 10_000)
    await one_issue(seed)
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and (made.kind, made.reason) == ("list", "capped")
    assert model.requests == []
    [notification] = await rows(engine, schema.notifications)
    assert text_of(notification) == (
        "Digest for 15 January 2027: 1 needs you",
        "Needs you\n1. web on nas: The web server cannot reach its database. (New)\n\n"
        "The monthly spending cap was reached, so the digest was made as a list.",
    )


async def test_no_key_makes_a_list(
    engine: AsyncEngine, box: SecretBox, seed: Seed, model: FakeAnthropic
) -> None:
    await configure(engine, box, key=False)
    await notifications(engine)
    await one_issue(seed)
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and (made.kind, made.reason) == ("list", "no_key")
    assert model.requests == []


async def test_no_provider_makes_a_list(engine: AsyncEngine, box: SecretBox, seed: Seed) -> None:
    await notifications(engine)
    await one_issue(seed)
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and (made.kind, made.reason) == ("list", "no_provider")


async def test_hostile_answer_falls_back(
    engine: AsyncEngine, box: SecretBox, seed: Seed, model: FakeAnthropic
) -> None:
    await configure(engine, box)
    await notifications(engine)
    await one_issue(seed)
    hostile = json.dumps(SUMMARY | {"extra": "<img src=x onerror=alert(1)>"})
    model.script(RawText(hostile), RawText(hostile))
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and (made.kind, made.reason) == ("list", "invalid_answer")
    assert len(model.requests) == 2
    calls = await rows(engine, schema.model_calls)
    assert [(c.job, c.outcome) for c in calls] == [("digest", "invalid"), ("digest", "invalid")]
    [digest] = await rows(engine, schema.digests)
    assert digest.summary is None and "onerror" not in json.dumps(digest.items)


async def test_a_retry_that_answers_makes_a_summary(
    engine: AsyncEngine, box: SecretBox, seed: Seed, model: FakeAnthropic
) -> None:
    await configure(engine, box)
    await notifications(engine)
    await one_issue(seed)
    model.script(RawText("not json"), RawText(json.dumps(SUMMARY)))
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.kind == "summary" and len(model.requests) == 2


async def test_a_provider_error_makes_a_list_without_a_retry(
    engine: AsyncEngine, box: SecretBox, seed: Seed, model: FakeAnthropic
) -> None:
    await configure(engine, box)
    await notifications(engine)
    await one_issue(seed)
    model.script(Status(500))
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and (made.kind, made.reason) == ("list", "provider:unreachable")
    assert len(model.requests) == 1
    [call] = await rows(engine, schema.model_calls)
    assert (call.outcome, call.cost_micro) == ("unreachable", 0)


async def test_dry_run_makes_a_list_and_logs_the_request(
    engine: AsyncEngine,
    box: SecretBox,
    seed: Seed,
    model: FakeAnthropic,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await configure(engine, box, dry_run=True)
    await notifications(engine)
    await channel(engine, box)
    await one_issue(seed)
    kept: list[tuple[StreamRef | None, BuiltRequest]] = []

    def sink(stream: StreamRef | None, built: BuiltRequest) -> None:
        kept.append((stream, built))

    made = await make_digest(engine, box, NOW, redactor=REDACTOR, dry_run_sink=sink)
    assert made is not None and (made.kind, made.reason) == ("list", "dry_run")
    assert model.requests == [] and await rows(engine, schema.model_calls) == []
    [(stream, built)] = kept
    assert stream is None and built.request.effort == "medium"
    assert json.loads(built.request.data)["items"][0]["summary"] == (
        "The web server cannot reach its database."
    )
    # The notification is logged, not sent, as every notification is under a dry run.
    caplog.set_level(logging.INFO, logger="panoptes.notify.courier")
    assert await deliver_due(engine, box, NOW) == 1
    [delivery] = await rows(engine, schema.deliveries)
    assert delivery.status == "logged"
    assert "Digest for 15 January 2027" in caplog.text


async def test_strict_hides_and_maps_back_only_the_three_texts(
    engine: AsyncEngine, box: SecretBox, seed: Seed, model: FakeAnthropic
) -> None:
    await configure(engine, box, privacy="strict")
    await notifications(engine)
    await one_issue(seed, "Login from 192.0.2.10 refused")
    model.script(
        RawText(json.dumps(SUMMARY | {"broke": "Logins from ip-1 on host-1 were refused."}))
    )
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.kind == "summary"
    data = model.data_of(model.requests[0].json)
    assert "192.0.2.10" not in data and '"nas"' not in data
    assert "ip-1" in data and "host-1" in data
    [digest] = await rows(engine, schema.digests)
    assert digest.summary["broke"] == "Logins from 192.0.2.10 on nas were refused."
    # What is stored and listed is the issue as it is, never the hidden text.
    assert digest.items[0]["title"] == "Login from 192.0.2.10 refused"
    assert {r.kind for r in await rows(engine, schema.placeholders)} == {"host", "ip"}


async def test_all_clear_without_model(
    engine: AsyncEngine, box: SecretBox, model: FakeAnthropic
) -> None:
    await configure(engine, box)
    await notifications(engine)
    await channel(engine, box)
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.kind == "all_clear"
    assert model.requests == []
    [notification] = await rows(engine, schema.notifications)
    assert text_of(notification) == (
        "All clear for 15 January 2027",
        "Nothing to report for this period.",
    )


async def test_muted_and_ignored_alone_are_an_all_clear(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    await one_issue(seed, muted_until_ms=T + DAY)
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.kind == "all_clear"
    [notification] = await rows(engine, schema.notifications)
    assert text_of(notification) == ("All clear for 15 January 2027", "Not listed: 1 muted.")


async def test_all_clear_off_sends_nothing(engine: AsyncEngine, box: SecretBox) -> None:
    await notifications(engine, all_clear=False)
    await channel(engine, box)
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and (made.kind, made.notification_id) == ("all_clear", None)
    assert len(await rows(engine, schema.digests)) == 1
    assert await rows(engine, schema.notifications) == []


async def test_failure_raises_digest_failed(
    engine: AsyncEngine,
    box: SecretBox,
    seed: Seed,
    model: FakeAnthropic,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await notifications(engine, digest_timezone="Europe/London", digest_time="08:00")
    await configure(engine, box)
    await channel(engine, box)
    notices = await add_notice_channel(engine, box)
    await one_issue(seed)
    model.script(RawText(json.dumps(SUMMARY)))

    async def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("quoted log line with a secret")

    monkeypatch.setattr(make, "insert_digest", broken)
    state = DigestState()

    async def attempt(at_ms: int) -> Any:
        return await make_digest(engine, box, at_ms, redactor=REDACTOR, state=state)

    made = await attempt(NOW)
    assert made is not None and (made.kind, made.digest_id) == ("failed", None)
    assert await rows(engine, schema.digests) == []
    # Not told yet, and not tried again until the wait is over.
    assert await rows(engine, schema.notifications) == []
    assert await attempt(NOW + MIN) is None and await attempt(NOW + 5 * MIN - 1) is None
    assert (await attempt(NOW + 5 * MIN)) is not None
    assert await rows(engine, schema.notifications) == []
    assert await attempt(NOW + 20 * MIN - 1) is None
    # The third attempt tells the notice channels, once.
    assert (await attempt(NOW + 20 * MIN)) is not None
    [notice] = await rows(engine, schema.notifications)
    # 08:00 in London is 08:00 UTC in January.
    assert notice.dedupe_key == f"digest_failed:{T}"
    title, text = text_of(notice)
    assert title == "Digest not sent"
    assert text == (
        "The digest for 15 January 2027 could not be made. An unexpected error (RuntimeError) "
        "stopped it; it is tried again 5 minutes later, then 15 minutes after that, and then "
        "every hour, and the hub's log says where it happened."
    )
    assert [d.channel_id for d in await rows(engine, schema.deliveries)] == [notices]
    assert await attempt(NOW + 80 * MIN - 1) is None
    assert (await attempt(NOW + 80 * MIN)) is not None
    assert len(await rows(engine, schema.notifications)) == 1
    # The model was asked once for the period, however often storing it failed.
    assert len(model.requests) == 1 and len(await rows(engine, schema.model_calls)) == 1
    levels = [r.levelname for r in caplog.records if "RuntimeError" in r.getMessage()]
    assert levels == ["ERROR", "WARNING", "WARNING", "WARNING"]
    assert "secret" not in caplog.text


async def test_a_failure_that_passes_tells_nobody_and_asks_once(
    engine: AsyncEngine,
    box: SecretBox,
    seed: Seed,
    model: FakeAnthropic,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await notifications(engine)
    await configure(engine, box)
    await channel(engine, box)
    await add_notice_channel(engine, box)
    await one_issue(seed)
    model.script(RawText(json.dumps(SUMMARY)))
    real = digests_store.insert_digest
    calls = 0

    async def once_broken(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise sa.exc.OperationalError("INSERT", {}, Exception("database is locked"))
        return await real(*args, **kwargs)

    monkeypatch.setattr(make, "insert_digest", once_broken)
    state = DigestState()
    failed = await make_digest(engine, box, NOW, redactor=REDACTOR, state=state)
    assert failed is not None and failed.kind == "failed"
    made = await make_digest(engine, box, NOW + 5 * MIN, redactor=REDACTOR, state=state)
    assert made is not None and made.kind == "summary"
    assert len(model.requests) == 1
    [digest] = await rows(engine, schema.digests)
    assert digest.summary == SUMMARY
    [notification] = await rows(engine, schema.notifications)
    assert notification.kind == "digest"


async def test_a_failure_lasting_an_hour_is_told_before_three_attempts(
    engine: AsyncEngine, box: SecretBox, monkeypatch: pytest.MonkeyPatch
) -> None:
    await notifications(engine)
    await add_notice_channel(engine, box)

    async def broken(*_: Any) -> Any:
        raise RuntimeError("broken")

    monkeypatch.setattr(make, "digest_input", broken)
    state = DigestState()
    await make_digest(engine, box, NOW, redactor=REDACTOR, state=state)
    # The hub was busy elsewhere: the second attempt comes an hour after the first.
    await make_digest(engine, box, NOW + 60 * MIN, redactor=REDACTOR, state=state)
    [notice] = await rows(engine, schema.notifications)
    assert notice.dedupe_key == f"digest_failed:{T}"


async def test_failing_from_when_the_failure_is_told_until_the_digest_is_made(
    engine: AsyncEngine, box: SecretBox, monkeypatch: pytest.MonkeyPatch
) -> None:
    await notifications(engine)

    async def broken(*_: Any) -> Any:
        raise RuntimeError("broken")

    monkeypatch.setattr(make, "digest_input", broken)
    state = DigestState()
    assert not state.failing
    await make_digest(engine, box, NOW, redactor=REDACTOR, state=state)
    await make_digest(engine, box, NOW + 5 * MIN, redactor=REDACTOR, state=state)
    assert not state.failing
    # Told on the third attempt, whether or not a channel takes the notice.
    await make_digest(engine, box, NOW + 20 * MIN, redactor=REDACTOR, state=state)
    assert state.failing
    monkeypatch.setattr(make, "digest_input", digest_input)
    made = await make_digest(engine, box, NOW + 80 * MIN, redactor=REDACTOR, state=state)
    assert made is not None and made.kind != "failed"
    assert not state.failing


async def test_still_failing_when_the_next_digest_time_comes_before_one_is_made(
    engine: AsyncEngine, box: SecretBox, monkeypatch: pytest.MonkeyPatch
) -> None:
    await notifications(engine)
    await add_notice_channel(engine, box)

    async def broken(*_: Any) -> Any:
        raise RuntimeError("broken")

    monkeypatch.setattr(make, "digest_input", broken)
    state = DigestState()
    for at in (NOW, NOW + 5 * MIN, NOW + 20 * MIN):
        await make_digest(engine, box, at, redactor=REDACTOR, state=state)
    assert state.failing
    assert len(await rows(engine, schema.notifications)) == 1
    # The next day's digest time widens the period, which is a new one to the attempts.
    await make_digest(engine, box, NOW + DAY, redactor=REDACTOR, state=state)
    assert state.failing
    # The new period's own notice still waits for its third attempt.
    assert len(await rows(engine, schema.notifications)) == 1
    monkeypatch.setattr(make, "digest_input", digest_input)
    made = await make_digest(engine, box, NOW + DAY + 5 * MIN, redactor=REDACTOR, state=state)
    assert made is not None and made.kind != "failed"
    assert not state.failing


async def test_a_carried_failure_clears_once_no_digest_is_due(
    engine: AsyncEngine, box: SecretBox, monkeypatch: pytest.MonkeyPatch
) -> None:
    await notifications(engine)

    async def broken(*_: Any) -> Any:
        raise RuntimeError("broken")

    monkeypatch.setattr(make, "digest_input", broken)
    state = DigestState()
    for at in (NOW, NOW + 5 * MIN, NOW + 20 * MIN):
        await make_digest(engine, box, at, redactor=REDACTOR, state=state)
    # The next digest time makes a new period, which carries the failure told for the last one.
    await make_digest(engine, box, NOW + DAY, redactor=REDACTOR, state=state)
    assert state.failing
    # Another maker, such as `run-once`, stores the digest due, so this state has none to make.
    monkeypatch.setattr(make, "digest_input", digest_input)
    made = await make_digest(engine, box, NOW + DAY + MIN, redactor=REDACTOR)
    assert made is not None and made.kind != "failed"
    assert state.failing
    assert (
        await make_digest(engine, box, NOW + DAY + 2 * MIN, redactor=REDACTOR, state=state) is None
    )
    assert not state.failing


async def add_notice_channel(engine: AsyncEngine, box: SecretBox) -> int:
    async with engine.begin() as conn:
        added = await add_channel(
            conn,
            box,
            name="Phone",
            kind="apprise",
            assignment=Assignment(False, False, True),
            url="json://example.org/other",
            now_ms=0,
        )
    return added.id


async def test_effort_and_tokens_reach_anthropic(
    engine: AsyncEngine, box: SecretBox, seed: Seed, model: FakeAnthropic
) -> None:
    await configure(engine, box, digest_effort="high", digest_max_tokens=4_096)
    await notifications(engine)
    await one_issue(seed)
    model.script(RawText(json.dumps(SUMMARY)))
    await make_digest(engine, box, NOW, redactor=REDACTOR)
    [sent] = model.requests
    assert sent.json["output_config"]["effort"] == "high"
    assert sent.json["max_tokens"] == 4_096 + THINKING_TOKENS
    triage = build_request(
        StreamRef("nas", "web", None),
        [TriageGroup(1, "log", "x", "error", 1, 0, 0, None, "new", [], [])],
        about="",
        model="claude-haiku-5-5",
        timeout_s=60.0,
        redactor=REDACTOR,
    )
    assert triage.request.effort == "low"


async def test_needs_past_five_are_counted(engine: AsyncEngine, box: SecretBox, seed: Seed) -> None:
    await notifications(engine)
    await channel(engine, box)
    source = await seed.source("nas")
    for n in range(55):
        await seed.issue(source, None, f"problem {n}", episode_started_ms=T - H)
    await make_digest(engine, box, NOW, redactor=REDACTOR)
    message = await message_of(engine)
    assert message.title == "Digest for 15 January 2027: 55 need you"
    assert message.headline == "55 need you."
    assert len(message.needs) == 5
    texts = [section.text for section in message.sections]
    assert "And 50 more that need you." in texts
    # Every one needs the owner, so none can wait.
    assert message.subline is None and not any(text.startswith("Also") for text in texts)
    assert message.items == () and message.counts == ()


async def seed_every_kind_of_need(seed: Seed) -> tuple[int, int]:
    """What the dashboard's own test of `read_needs` seeds: a source out of reach, a stream that
    cannot be read, issues worse and new, and three devices offline that fold into one row."""
    house = await seed.source("house", kind="home_assistant")
    far = await seed.source("far", unreachable_since_ms=seed.now_ms - 3 * MIN, last_error="Gone.")
    near = await seed.source("near")
    app = await seed.stream(near, "app")
    await seed.stream(near, "broken", last_error="The log broke off.")
    await seed.issue(near, app, "ERROR first", status="worse", verdict={"summary": "It got worse."})
    await seed.issue(near, app, "ERROR second")
    for i in range(3):
        await seed.observation(house, None, f"device_offline:light_{i}", status="new")
    await seed.run(seed.now_ms - MIN)
    return house, far


async def test_the_digest_leads_with_the_dashboards_needs(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine, base_url=BASE)
    await channel(engine, box)
    house, far = await seed_every_kind_of_need(seed)
    await make_digest(engine, box, NOW, redactor=REDACTOR)
    message = await message_of(engine)
    async with engine.connect() as conn:
        needs, total = await read_needs(conn, now_ms=T, limit=20)
    assert total == 7 and len(needs) == 5
    assert message.title == "Digest for 15 January 2027: 7 need you"
    assert message.headline == "7 need you."
    assert [item.title for item in message.needs] == [
        "The host cannot be reached",
        "The stream could not be read",
        "It got worse.",
        "ERROR second",
        fold_label(f"{house}:device_offline:new", 3),
    ]
    assert [item.title for item in message.needs[:4]] == [n.summary or n.title for n in needs[:4]]
    assert [item.seen for item in message.needs] == [
        "Unreachable",
        "Not read",
        "Worse",
        "Not assessed yet",
        "New",
    ]
    assert [item.where for item in message.needs] == [
        "far",
        "broken on near",
        "app on near",
        "app on near",
        "house",
    ]
    # Where the dashboard links each: the issue's page, a fold's issues, else the source's page.
    assert message.needs[0].link == f"{BASE}/hosts/{far}"
    assert message.needs[1].link == f"{BASE}/hosts/{needs[1].source.id}"
    assert message.needs[2].link == f"{BASE}/issues/{needs[2].issue_id}"
    assert message.needs[4].link == f"{BASE}/issues?source={house}"
    # The fold's three are counted among the five shown, so nothing more is said.
    assert not any("more that need you" in section.text for section in message.sections)
    assert message.link_text == "Open the full digest"


async def test_the_also_line_takes_topics_once_in_rank_order(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    source = await seed.source("nas")
    # Open and of the digest's severity: they can wait.
    for n, topic in enumerate(
        ["Disk filling", "Backup fails", "disk filling", "Backup fails", "Disk Filling", None]
    ):
        await seed.issue(
            source,
            None,
            f"Cron ran late {n}",
            status="open",
            severity="digest",
            topic=topic,
            last_seen_ms=NOW - (n + 1) * MIN,
        )
    await make_digest(engine, box, NOW, redactor=REDACTOR)
    message = await message_of(engine)
    assert message.title == "Digest for 15 January 2027: nothing needs you"
    # Three problems, each a line however many issues it holds.
    assert message.needs == () and message.subline == "3 can wait"
    [also] = [section for section in message.sections if section.text.startswith("Also")]
    assert also == Section(None, "Also: Disk filling, Backup fails, Cron ran late 5.", True)
    [digest] = await rows(engine, schema.digests)
    assert [item["topic"] for item in digest.items] == ["Disk filling", "Backup fails", None]


async def test_fixed_items_are_only_counted(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    source = await seed.source("nas")
    for n in range(40):
        await seed.issue(
            source,
            None,
            f"fixed problem {n}",
            status="resolved",
            severity="digest",
            resolved_ms=T - 2 * H,
        )
    await make_digest(engine, box, NOW, redactor=REDACTOR)
    message = await message_of(engine)
    assert message.subline == "40 cleared"
    assert Section(None, "Cleared: 40.", False) in message.sections
    assert "fixed problem" not in json.dumps(message.to_json())


async def test_the_strips_are_the_dashboards_lanes_at_the_periods_end(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    alpha = await seed.source("alpha")
    await seed.source("off", enabled=False)
    gamma = await seed.source("gamma")
    for source, busy in ((alpha, (3, 9, 1)), (gamma, (5,))):
        stream = await seed.stream(source, "app")
        for hours_ago, events in enumerate(busy, 1):
            await seed.insert(
                schema.stream_hours,
                stream_id=stream,
                hour_ms=T - hours_ago * H,
                events=events,
                candidates=0,
            )
    await seed.issue(gamma, None, "Database connection refused", status="open", severity="alert")
    await make_digest(engine, box, NOW, redactor=REDACTOR)
    message = await message_of(engine)
    async with engine.connect() as conn:
        # What the dashboard reads, whatever the period: 72 hours, of which the email shows the
        # period's last.
        lanes = await read_lanes(conn, now_ms=T, hours=72)
    expected = [lane_cells(lane)[-24:] for lane in lanes.lanes if lane.source_id in (alpha, gamma)]
    assert [row.name for row in message.lanes] == ["alpha", "gamma"]
    assert [row.cells for row in message.lanes] == expected
    assert all(len(row.cells) == 24 for row in message.lanes)
    assert message.lanes_axis == ("24 h ago", "12 h ago", "now")
    assert message.kicker == "15 January 2027 · last 24 hours"


async def test_a_strip_is_shaded_over_the_dashboards_72_hours(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    source = await seed.source("nas")
    stream = await seed.stream(source, "app")
    # The busiest hour was two days before the period; the period's hours are a ninth of it.
    hours = [900] + [0] * 47 + [100] * 24
    for i, events in enumerate(hours):
        if events:
            await seed.insert(
                schema.stream_hours,
                stream_id=stream,
                hour_ms=T - (71 - i) * H,
                events=events,
                candidates=0,
            )
    await make_digest(engine, box, NOW, redactor=REDACTOR)
    [row] = (await message_of(engine)).lanes
    assert row.cells == ("1",) * 24


async def test_a_need_without_an_issue_makes_it_more_than_an_all_clear(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine, base_url=BASE)
    await channel(engine, box)
    far = await seed.source("far", unreachable_since_ms=T - 10 * MIN, last_error="Gone.")
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.kind == "all_clear"
    [digest] = await rows(engine, schema.digests)
    assert digest.kind == "all_clear"
    message = await message_of(engine)
    assert message.title == "Digest for 15 January 2027: 1 needs you"
    assert message.headline == "1 needs you."
    assert message.needs == (
        Item("The host cannot be reached", "far", "Unreachable", f"{BASE}/hosts/{far}"),
    )


async def test_an_unreachable_sources_own_issue_is_a_need_and_never_waits(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    far = await seed.source("far", unreachable_since_ms=T - 2 * H, last_error="Gone.")
    await seed.observation(
        far, None, "unreachable", title="The host cannot be reached", status="open"
    )
    await make_digest(engine, box, NOW, redactor=REDACTOR)
    [digest] = await rows(engine, schema.digests)
    assert [item["title"] for item in digest.items] == ["The host cannot be reached"]
    message = await message_of(engine)
    assert message.title == "Digest for 15 January 2027: 1 needs you"
    assert [item.title for item in message.needs] == ["The host cannot be reached"]
    assert message.subline is None
    assert not any(section.text.startswith("Also") for section in message.sections)


async def test_what_waits_is_what_the_dashboard_says_can_wait(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    on = await seed.source("on")
    off = await seed.source("off", enabled=False)
    await seed.issue(on, None, "Backup ran slowly", status="open", severity="digest")
    await seed.issue(off, None, "Old disk warning", status="open", severity="digest")
    await make_digest(engine, box, NOW, redactor=REDACTOR)
    [digest] = await rows(engine, schema.digests)
    # The stored digest still lists both; only the message follows the dashboard.
    assert len(digest.items) == 2
    message = await message_of(engine)
    assert message.subline == "1 can wait"
    [also] = [section for section in message.sections if section.text.startswith("Also")]
    assert also.text == "Also: Backup ran slowly."


async def test_needs_are_sent_even_with_the_all_clear_off(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine, all_clear=False)
    await channel(engine, box)
    await seed.source("far", unreachable_since_ms=T - 10 * MIN, last_error="Gone.")
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.kind == "all_clear" and made.notification_id is not None
    message = await message_of(engine)
    assert message.title == "Digest for 15 January 2027: 1 needs you"


async def test_a_quiet_digest_says_nothing_needs_you_with_its_strips(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    await seed.source("nas")
    await make_digest(engine, box, NOW, redactor=REDACTOR)
    message = await message_of(engine)
    assert message.title == "All clear for 15 January 2027"
    assert message.headline == "Nothing needs you."
    assert message.needs == () and message.subline is None
    [row] = message.lanes
    assert row.name == "nas" and len(row.cells) == 24
    assert set(row.cells) == {"0"}


async def test_a_three_day_period_names_itself_and_caps_the_strips(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    await seed.source("nas")
    async with engine.begin() as conn:
        await digests_store.insert_digest(
            conn,
            period=(T - 4 * DAY, T - 3 * DAY),
            created_ms=T - 3 * DAY,
            kind="all_clear",
            reason=None,
            summary=None,
            items=[],
            counts={},
            muted=0,
            ignored=0,
        )
    await make_digest(engine, box, NOW, redactor=REDACTOR)
    message = await message_of(engine)
    assert message.kicker == "15 January 2027 · last 3 days"
    [row] = message.lanes
    assert len(row.cells) == 72
    assert message.lanes_axis == ("72 h ago", "36 h ago", "now")


async def test_the_hub_makes_its_first_digest_at_the_first_digest_time_after_it_started(
    settings: Settings, engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    await notifications(engine)
    await channel(engine, box, fake_webhook.url())
    now = NOW
    app = create_app(settings, engine, box=box, clock=lambda: now)
    async with app.router.lifespan_context(app):
        await app.state.notifier.tick()
        # Started just after a digest time: the day before it was watched by nobody.
        assert await rows(engine, schema.digests) == []
        now = T + DAY + 10_000
        await app.state.notifier.tick()
        for _ in range(500):
            if fake_webhook.posts:
                break
            await asyncio.sleep(0.01)
    [posted] = fake_webhook.posts
    assert posted.body["title"] == "All clear for 16 January 2027"
    [digest] = await rows(engine, schema.digests)
    assert (digest.period_start_ms, digest.period_end_ms) == (T, T + DAY)


def digest_item(issue_id: int, category: Any, **values: Any) -> DigestItem:
    fields: dict[str, Any] = {
        "title": f"title {issue_id}",
        "source": "nas",
        "stream": "web",
        "severity": "digest",
        "count": 1,
        "summary": "",
        "flapping": False,
        "already_there": False,
    }
    return DigestItem(issue_id=issue_id, category=category, **(fields | values))


QUIET = DigestGlance((), 0, (), 0, 24)


def need(reason: str, title: str, issue_id: int | None, **values: Any) -> Need:
    fields: dict[str, Any] = {
        "source": Ref(7, "nas"),
        "stream": Ref(8, "web"),
        "since_ms": T - H,
        "count": 1,
        "level": None,
        "error": None,
        "muted": False,
        "alert_sent_ms": None,
    }
    return Need(reason=reason, title=title, issue_id=issue_id, **(fields | values))


def test_the_digest_message_has_the_layouts_fields() -> None:
    content = DigestInput(
        START,
        T,
        (
            digest_item(1, "new", summary="The web server lost its database."),
            digest_item(2, "worse", topic="Disk filling"),
            digest_item(3, "open", topic="disk filling"),
            digest_item(4, "open", topic="Backup fails"),
            digest_item(5, "new", title="Cron ran late"),
            digest_item(6, "open", topic="Certificate expiring"),
            digest_item(9, "open", topic="Memory high"),
            digest_item(10, "fixed", topic="Disk filling"),
            digest_item(11, "fixed"),
        ),
        {"nas": {"web": {"new": 2, "worse": 1, "open": 4, "fixed": 2}}},
        muted=1,
        ignored=2,
    )
    glance = DigestGlance(
        needs=(
            need("hard_rule", "ERROR one", 1, summary="The web server lost its database."),
            need("returned", "observation x", None, stream=None, fold="7:repair:new", folded=3),
            need("unreachable", "The host cannot be reached", None, stream=None),
            need("urgent", "ERROR four", 40),
            need("untriaged", "ERROR five", 50),
        ),
        total=12,
        lanes=(LaneRow("nas", ("0", "3", "now")),),
        more_lanes=2,
        hours=3,
        need_ids=frozenset({1, 40, 50}),
        can_wait_ids=frozenset({2, 3, 4, 5, 6, 9}),
    )
    m = digest_message("list", "15 January 2027", content, glance, "no_provider", None, BASE)
    assert m.title == "Digest for 15 January 2027: 12 need you"
    assert m.headline == "12 need you."
    assert m.kicker == "15 January 2027 · last 24 hours"
    assert m.subline == "6 can wait · 2 cleared"
    assert m.needs == (
        Item("The web server lost its database.", "web on nas", "Serious", f"{BASE}/issues/1"),
        Item(fold_label("7:repair:new", 3), "nas", "Returned", f"{BASE}/issues?source=7"),
        Item("The host cannot be reached", "nas", "Unreachable", f"{BASE}/hosts/7"),
        Item("ERROR four", "web on nas", "Urgent", f"{BASE}/issues/40"),
        Item("ERROR five", "web on nas", "Not assessed yet", f"{BASE}/issues/50"),
    )
    assert m.lanes == glance.lanes and m.lanes_axis == ("3 h ago", "1 h ago", "now")
    # The sources left out are the email layout's to count, beside those it cannot fit.
    assert m.more_lanes == 2 and m.lane_notes == ()
    assert m.sections == (
        # The fold stands for three of the twelve.
        Section(None, "And 5 more that need you.", False),
        Section(None, "Also: Disk filling, Backup fails, Cron ran late, and 2 more.", True),
        Section(None, "Cleared: 2.", False),
        Section(None, "Not listed: 1 muted and 2 ignored.", False),
        Section(
            None, "No model provider is set up for the digest, so it was made as a list.", False
        ),
    )
    assert m.items == () and m.counts == ()
    assert m.link_text == "Open the full digest" and m.footer == FOOTER
    assert "channel takes the digest" in FOOTER and "Settings, Notifications" in FOOTER
    # Without the hub's address, nothing links; a summary made by the model gives no reason.
    bare = digest_message("summary", "15 January 2027", content, glance, None, None, None)
    assert all(item.link is None for item in bare.needs)
    assert not any("made as a list" in section.text for section in bare.sections)


def test_one_need_is_singular_and_the_sources_left_out_are_counted_by_the_layout() -> None:
    content = DigestInput(START, T, (digest_item(1, "new"),), {}, 0, 0)
    lanes = (LaneRow("nas", ("0",) * 24),)
    glance = DigestGlance((need("new", "ERROR one", 1),), 1, lanes, 1, 24, frozenset({1}))
    m = digest_message("list", "15 January 2027", content, glance, None, None, None)
    assert (m.title, m.headline) == ("Digest for 15 January 2027: 1 needs you", "1 needs you.")
    assert m.more_lanes == 1 and m.lane_notes == () and m.subline is None
    assert "And 1 more source." in render(m, "html")[1]
    assert "more source" not in render(m, "text")[1]


@pytest.mark.parametrize(
    ("minutes", "words"),
    [
        (1, "last minute"),
        (30, "last 30 minutes"),
        (59, "last 59 minutes"),
        (60, "last hour"),
        (89, "last hour"),
        (120, "last 2 hours"),
        (23 * 60, "last 23 hours"),
        (25 * 60, "last 25 hours"),
        (47 * 60, "last 47 hours"),
        (60 * 60, "last 3 days"),
    ],
)
def test_the_period_is_named_in_minutes_hours_or_days(minutes: int, words: str) -> None:
    content = DigestInput(T - minutes * MIN, T, (), {}, 0, 0)
    m = digest_message("all_clear", "15 January 2027", content, QUIET, None, None, None)
    assert m.kicker == f"15 January 2027 · {words}"


@pytest.mark.parametrize(
    ("hours", "axis"),
    [
        (1, ("1 h ago", "", "now")),
        (2, ("2 h ago", "1 h ago", "now")),
        (24, ("24 h ago", "12 h ago", "now")),
    ],
)
def test_a_short_strip_leaves_out_the_middle_of_its_axis(
    hours: int, axis: tuple[str, str, str]
) -> None:
    content = DigestInput(T - hours * H, T, (), {}, 0, 0)
    glance = DigestGlance((), 0, (LaneRow("nas", ("0",) * hours),), 0, hours)
    m = digest_message("all_clear", "15 January 2027", content, glance, None, None, None)
    assert m.lanes_axis == axis


async def test_a_half_hour_period_has_a_strip_of_one_hour(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    await seed.source("nas")
    async with engine.begin() as conn:
        await digests_store.insert_digest(
            conn,
            period=(T - 2 * DAY, T - 30 * MIN),
            created_ms=T - 30 * MIN,
            kind="all_clear",
            reason=None,
            summary=None,
            items=[],
            counts={},
            muted=0,
            ignored=0,
        )
    await make_digest(engine, box, NOW, redactor=REDACTOR)
    message = await message_of(engine)
    assert message.kicker == "15 January 2027 · last 30 minutes"
    [row] = message.lanes
    assert len(row.cells) == 1 and message.lanes_axis == ("1 h ago", "", "now")


async def test_the_digest_by_email(
    engine: AsyncEngine, box: SecretBox, seed: Seed, fake_smtp: FakeSmtp
) -> None:
    await notifications(engine, base_url="https://panoptes.example.org")
    await channel(engine, box, fake_smtp.url())
    source = await seed.source("nas")
    issue = await seed.issue(
        source,
        await seed.stream(source, "web"),
        "Database connection refused",
        status="open",
        severity="alert",
        verdict={"summary": "<b>The web server</b> cannot reach its database @here."},
    )
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.digest_id is not None
    assert await deliver_due(engine, box, NOW) == 1
    [mail] = fake_smtp.messages
    assert mail.get_content_type() == "multipart/alternative"
    html_part, text_part = mail.get_body(("html",)), mail.get_body(("plain",))
    assert html_part is not None and text_part is not None
    page = html_part.get_content()
    assert "max-width:600px" in page and f"<style>{DARK}</style>" in page
    assert mail["Subject"] == "Digest for 15 January 2027: 1 needs you"
    assert f'href="https://panoptes.example.org/issues/{issue}"' in page
    assert f'href="https://panoptes.example.org/digests/{made.digest_id}"' in page
    assert "1 needs you." in page and FOOTER in page
    # The need's title, and the source's strip as cells of colour.
    assert "&lt;b&gt;The web server&lt;/b&gt; cannot reach its database" in page
    assert "bgcolor=" in page and ">nas<" in page
    assert "<b>The web server</b>" not in page and "@\u200bhere" in page
    # Apprise writes the plain-text part from the HTML: every line readable, no markup, the
    # links as their words and the digest's address in words.
    plain = text_part.get_content()
    for words in (
        "1 needs you.",
        "No model provider is set up for the digest, so it was made as a list.",
        "<b>The web server</b> cannot reach its database @\u200bhere.",
        "web on nas",
        "Open the full digest",
        f"https://panoptes.example.org/digests/{made.digest_id}",
        FOOTER,
    ):
        assert words in plain
    # The occurrence count is not news.
    assert "Seen" not in plain and "Seen" not in page
    assert "<" not in plain.replace("<b>The web server</b>", "") and "style=" not in plain


async def settled_window(
    seed: Seed, source: int, settled_ms: int | None, *, at: int = T - 3 * H
) -> int:
    window = await seed.insert(
        schema.maintenance_windows,
        start_ms=at,
        end_ms=at + 15 * MIN,
        limit_ms=at + 60 * MIN,
        settled_ms=settled_ms,
    )
    await seed.insert(
        schema.maintenance_events,
        window_id=window,
        source_id=source,
        kind="docker_upgraded",
        at_ms=at,
        detected_ms=at,
        detail={"from": "1.0.0", "to": "1.1.0"},
    )
    return window


async def followed(
    seed: Seed, source: int, window: int, title: str, *, by: str | None = None, **values: Any
) -> int:
    resolved = by is not None or values.get("status") == "resolved"
    issue = await seed.issue(
        source,
        None,
        title,
        maintenance_id=window,
        severity="digest",
        **({"status": "resolved", "resolved_ms": T - 2 * H} if resolved else {"status": "open"})
        | values,
    )
    if by is not None:
        await seed.insert(
            schema.issue_events,
            issue_id=issue,
            at_ms=T - 2 * H,
            type="resolved",
            detail={} if by == "owner" else {"by": by},
        )
    return issue


async def test_digest_input_lists_settled_windows(engine: AsyncEngine, seed: Seed) -> None:
    source = await seed.source("alpha")
    other = await seed.source("beta")
    inside = await settled_window(seed, source, T - 2 * H)
    await settled_window(seed, source, START - H, at=START - 3 * H)
    await settled_window(seed, source, None, at=T - H)
    await settled_window(seed, source, T + H, at=T - H)
    await followed(seed, source, inside, "one", by="maintenance")
    await followed(seed, other, inside, "two", status="resolved")
    await followed(seed, other, inside, "three")
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    [found] = content.maintenance
    assert isinstance(found, DigestWindow) and found.id == inside
    assert (found.began, found.stopped, found.still, found.hosts) == (3, 2, 1, 2)
    [event] = found.events
    assert isinstance(event, EventRef) and event.host == "alpha"
    assert event.kind == "docker_upgraded"
    assert set(content.source_names) == {"alpha", "beta"}


async def test_no_windows_leaves_maintenance_empty(engine: AsyncEngine, seed: Seed) -> None:
    await seed.source("alpha")
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    assert content.maintenance == () and content.source_names == ()


async def test_a_window_that_linked_nothing_is_not_listed(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    source = await seed.source("alpha")
    await settled_window(seed, source, T - 2 * H)
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    assert content.maintenance == () and content.empty
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.kind == "all_clear"


async def test_maintenance_resolved_not_listed_as_fixed(engine: AsyncEngine, seed: Seed) -> None:
    source = await seed.source("alpha")
    inside = await settled_window(seed, source, T - 2 * H)
    # Its window settles in a later period, so its own line has not been told yet.
    later = await settled_window(seed, source, T + H, at=T - H)
    early = await followed(seed, source, inside, "stopped by itself", by="maintenance")
    owner = await followed(seed, source, inside, "resolved by the owner", by="owner")
    pending = await followed(seed, source, later, "waiting for its window", by="maintenance")
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    listed = {item.issue_id: item for item in content.items}
    assert early not in listed
    assert listed[owner].category == "fixed" and pending in listed
    # The per-source counts follow the items, so that the two agree.
    assert content.counts == {"alpha": {"": {"fixed": 2}}}
    [found] = content.maintenance
    assert (found.began, found.stopped) == (2, 2)


async def test_a_digest_of_maintenance_alone_is_not_an_all_clear(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    source = await seed.source("alpha")
    window = await settled_window(seed, source, T - 2 * H)
    await followed(seed, source, window, "stopped by itself", by="maintenance")
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.kind == "list"
    [notification] = await rows(engine, schema.notifications)
    title, body = text_of(notification)
    assert title == "Digest for 15 January 2027: nothing needs you"
    assert body.startswith("◆ Docker upgraded 1.0.0 → 1.1.0 on alpha. 1 issue followed, 1 stopped.")


async def test_plain_list_puts_maintenance_after_the_needs(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    source = await seed.source("alpha")
    window = await settled_window(seed, source, T - 2 * H)
    for number in range(3):
        await followed(seed, source, window, f"fallout {number}", by="maintenance")
    await followed(seed, source, window, "still going")
    await one_issue(seed)
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.kind == "list"
    [notification] = await rows(engine, schema.notifications)
    _, body = text_of(notification)
    assert body.startswith("1 can wait\n\nNeeds you\n1. web on nas: ")
    line = "◆ Docker upgraded 1.0.0 → 1.1.0 on alpha. 4 issues followed, 3 stopped."
    places = [body.index(t) for t in ("cannot reach its database", line, "Also: still going.")]
    assert places == sorted(places)


async def test_the_request_names_the_window_and_the_digest_is_a_summary(
    engine: AsyncEngine, box: SecretBox, seed: Seed, model: FakeAnthropic
) -> None:
    await configure(engine, box, privacy="strict")
    await notifications(engine)
    source = await seed.source("alpha")
    window = await settled_window(seed, source, T - 2 * H)
    await followed(seed, source, window, "stopped by itself", by="maintenance")
    model.script(RawText(json.dumps(SUMMARY)))
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.kind == "summary"
    parsed = json.loads(model.data_of(model.requests[0].json))
    assert parsed["maintenance"][0]["events"] == ["Docker upgraded 1.0.0 → 1.1.0 on host-1"]
    assert "alpha" not in model.data_of(model.requests[0].json)


def test_the_list_bounds_windows_and_events_and_names_a_count_of_one() -> None:
    def found(number: int, events: int = 1, began: int = 1) -> DigestWindow:
        refs = tuple(EventRef("docker_restarted", T, 1, f"h{number}", {}) for _ in range(events))
        return DigestWindow(number, refs, began, 0, began, 1)

    content = DigestInput(
        START, T, (), {}, 0, 0, tuple([found(1, events=7)] + [found(n) for n in range(2, 13)])
    )
    m = digest_message("list", "15 January 2027", content, QUIET, "no_provider", None, None)
    assert m.headline == "Nothing needs you."
    lines = list(m.lane_notes)
    assert lines[0].startswith("◆ ") and lines[0].endswith(
        "2 more changes. 1 issue followed, 0 stopped."
    )
    assert lines[0].count("Docker restarted") == 5
    assert len([line for line in lines if "followed" in line]) == 10
    assert "And 2 more maintenance windows." in lines


def test_one_more_window_and_one_more_change_are_singular() -> None:
    def found(number: int, events: int = 1) -> DigestWindow:
        refs = tuple(EventRef("docker_restarted", T, 1, f"h{number}", {}) for _ in range(events))
        return DigestWindow(number, refs, 1, 0, 1, 1)

    content = DigestInput(
        START, T, (), {}, 0, 0, tuple([found(1, events=6)] + [found(n) for n in range(2, 12)])
    )
    m = digest_message("list", "15 January 2027", content, QUIET, "no_provider", None, None)
    lines = list(m.lane_notes)
    assert lines[0].endswith("; 1 more change. 1 issue followed, 0 stopped.")
    assert "And 1 more maintenance window." in lines


def one_window(*events: EventRef) -> tuple[DigestWindow, ...]:
    return (DigestWindow(1, events, 4, 3, 1, 1),)


def test_the_windows_are_noted_under_the_strips() -> None:
    content = DigestInput(
        START,
        T,
        (digest_item(1, "new"),),
        {"nas": {"web": {"new": 1}}},
        0,
        0,
        one_window(EventRef("docker_restarted", T, 1, "alpha", {})),
    )
    glance = DigestGlance((), 0, (), 3, 24)
    m = digest_message("summary", "15 January 2027", content, glance, None, None, None)
    assert m.lane_notes == ("◆ Docker restarted, or alpha rebooted. 4 issues followed, 3 stopped.",)


def test_a_digest_of_maintenance_alone_has_no_table_of_counts() -> None:
    content = DigestInput(
        START,
        T,
        (),
        {},
        0,
        2,
        one_window(EventRef("docker_restarted", T, 1, "alpha", {})),
    )
    m = digest_message("list", "15 January 2027", content, QUIET, "no_provider", None, None)
    assert m.counts == ()
    # What was left out still says so, as a line of its own.
    assert Section(None, "Not listed: 2 ignored.", False) in m.sections
    html = render(m, "html")[1]
    assert "<th" not in html and "Source" not in html
    quiet = DigestInput(START, T, (), {}, 0, 0, content.maintenance)
    bare = digest_message("list", "15 January 2027", quiet, QUIET, "no_provider", None, None)
    assert bare.counts == () and "Not listed" not in render(bare, "text")[1]


@pytest.mark.parametrize("fmt", ["text", "markdown", "html"])
def test_a_hostile_host_in_a_window_is_escaped(fmt: Any) -> None:
    hostile = "<b>x</b> [a](http://evil.example)"
    content = DigestInput(
        START,
        T,
        (),
        {},
        0,
        0,
        one_window(EventRef("docker_restarted", T, 1, hostile, {})),
    )
    m = digest_message("list", "15 January 2027", content, QUIET, "no_provider", None, None)
    body = render(m, fmt)[1]
    # Whatever the format reads as a link, the host's text is never one.
    assert "<a " not in body
    if fmt != "html":
        assert "](" not in body
    if fmt == "html":
        assert "<b>" not in body and "&lt;b&gt;" in body
    if fmt == "markdown":
        assert "<b>" not in body and "\\<b\\>" in body
    assert "evil" in body


def test_the_request_stays_within_the_data_bound_with_many_hostile_windows() -> None:
    from panoptes.digest.request import DATA_BYTES, build_digest_request

    padded = "x" * 3_000
    events = tuple(
        EventRef("container_restarted", T, 1, padded, {"name": padded}) for _ in range(8)
    )
    content = DigestInput(
        START,
        T,
        (digest_item(1, "new"),),
        {"nas": {"web": {"new": 1}}},
        0,
        0,
        tuple(DigestWindow(n, events, 4, 3, 1, 1) for n in range(14)),
    )
    built = build_digest_request(
        content,
        model="m",
        max_tokens=1_000,
        effort="medium",
        timeout_s=60.0,
        redactor=REDACTOR,
    )
    assert len(built.request.data.encode()) <= DATA_BYTES
    parsed = json.loads(built.request.data)
    assert len(parsed["maintenance"]) == 10 and "items" in parsed


async def test_digest_input_counts_new_open_suggestions(engine: AsyncEngine, seed: Seed) -> None:
    await seed.suggestion(key="inside", created_ms=START)
    await seed.suggestion(key="late", created_ms=T - 1)
    await seed.suggestion(key="before", created_ms=START - 1)
    await seed.suggestion(key="at the end", created_ms=T)
    await seed.suggestion(key="dismissed", created_ms=T - H, status="dismissed")
    await seed.suggestion(key="accepted", created_ms=T - H, status="accepted")
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    assert content.suggestions == 2


async def test_digest_input_counts_the_weekly_reflections_cards(
    engine: AsyncEngine, seed: Seed
) -> None:
    await seed.suggestion(kind="reflection", key="pin:1", created_ms=T - H)
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    assert content.suggestions == 1


async def test_suggestions_alone_are_not_news(engine: AsyncEngine, seed: Seed) -> None:
    await seed.suggestion(created_ms=T - H)
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    assert content.suggestions == 1 and content.empty


async def seed_upgrade(
    seed: Seed,
    source_id: int,
    stream_id: int,
    key: str,
    new: object,
    gone: object,
    **values: Any,
) -> int:
    return await seed.suggestion(
        kind="upgrade",
        key=key,
        source_id=source_id,
        stream_id=stream_id,
        evidence={"new": new, "gone": gone},
        **values,
    )


async def test_digest_input_tells_an_upgrade_once_for_a_stream(
    engine: AsyncEngine, seed: Seed
) -> None:
    nas = await seed.source("nas")
    web = await seed.stream(nas, "web")
    await seed_upgrade(seed, nas, web, "older", 5, 5, created_ms=START + H)
    await seed_upgrade(seed, nas, web, "newest", 2, 0, created_ms=T - H)
    await seed.suggestion(key="other", created_ms=T - H)
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    assert content.upgrades == (DigestUpgrade("web", "nas", 2, 0),)
    assert content.suggestions == 1


async def test_digest_input_breaks_a_tie_in_time_by_the_higher_id(
    engine: AsyncEngine, seed: Seed
) -> None:
    nas = await seed.source("nas")
    web = await seed.stream(nas, "web")
    await seed_upgrade(seed, nas, web, "first", 1, 0, created_ms=T - H)
    await seed_upgrade(seed, nas, web, "second", 0, 4, created_ms=T - H)
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    assert content.upgrades == (DigestUpgrade("web", "nas", 0, 4),)


async def test_digest_input_leaves_out_upgrades_not_open_or_not_of_the_period(
    engine: AsyncEngine, seed: Seed
) -> None:
    nas = await seed.source("nas")
    web = await seed.stream(nas, "web")
    db = await seed.stream(nas, "db")
    await seed_upgrade(seed, nas, web, "dismissed", 1, 1, created_ms=T - H, status="dismissed")
    await seed_upgrade(seed, nas, db, "before", 1, 1, created_ms=START - 1)
    await seed_upgrade(seed, nas, db, "at the end", 1, 1, created_ms=T)
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    assert content.upgrades == () and content.suggestions == 0


async def test_digest_input_reads_upgrade_evidence_defensively(
    engine: AsyncEngine, seed: Seed
) -> None:
    nas = await seed.source("nas")
    web = await seed.stream(nas, "web")
    db = await seed.stream(nas, "db")
    await seed_upgrade(seed, nas, web, "odd", "3", True, created_ms=T - H)
    await seed.suggestion(
        kind="upgrade", key="bare", source_id=nas, stream_id=db, evidence=[], created_ms=T - H
    )
    await seed.suggestion(kind="upgrade", key="loose", created_ms=T - H)
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    assert content.upgrades == (
        DigestUpgrade("web", "nas", 0, 0),
        DigestUpgrade("db", "nas", 0, 0),
    )


def upgrade_content(*upgrades: DigestUpgrade, suggestions: int = 0) -> DigestInput:
    return DigestInput(START, T, (), {}, 0, 0, suggestions=suggestions, upgrades=upgrades)


def test_digest_message_says_what_one_upgrade_changed() -> None:
    content = upgrade_content(DigestUpgrade("web", "nas", 2, 0))
    m = digest_message("all_clear", "15 January 2027", content, QUIET, None, None, None)
    assert m.sections[-1] == Section(
        None, "After the upgrade of web on nas, 2 new log patterns; see the Tuning page.", True
    )


def test_digest_message_sums_several_upgrades_and_counts_the_others() -> None:
    content = upgrade_content(
        DigestUpgrade("web", "nas", 2, 1), DigestUpgrade("db", "nas", 1, 0), suggestions=3
    )
    m = digest_message("all_clear", "15 January 2027", content, QUIET, None, None, None)
    assert m.sections[-1].text == (
        "After the upgrades of 2 streams, 3 new log patterns and 1 gone; see the Tuning page."
        " It has 3 other new suggestions too."
    )
    one = upgrade_content(DigestUpgrade("web", "nas", 0, 1), suggestions=1)
    m = digest_message("all_clear", "15 January 2027", one, QUIET, None, None, None)
    assert m.sections[-1].text == (
        "After the upgrade of web on nas, 1 log pattern gone; see the Tuning page."
        " It has 1 other new suggestion too."
    )
    many = upgrade_content(DigestUpgrade("web", "nas", 1, 0), suggestions=1_200)
    m = digest_message("all_clear", "15 January 2027", many, QUIET, None, None, None)
    assert m.sections[-1].text.endswith(" It has 1,200 other new suggestions too.")


def test_digest_message_without_upgrades_keeps_its_line() -> None:
    m = digest_message("all_clear", "15 January 2027", quiet_content(2), QUIET, None, None, None)
    assert m.sections[-1] == Section(None, "2 new suggestions on the Tuning page.", False)


def test_an_upgrade_line_names_are_escaped_in_every_format() -> None:
    hostile = DigestUpgrade("<script>x</script>", "<b>nas</b>", 1, 0)
    m = digest_message(
        "all_clear", "15 January 2027", upgrade_content(hostile), QUIET, None, None, None
    )
    for fmt in ("html", "markdown"):
        body = render(m, fmt)[1]
        assert "<script>" not in body and "<b>nas" not in body
        assert "script" in body
    assert "&lt;script&gt;" in render(m, "html")[1]


def test_an_upgrade_line_cuts_long_names() -> None:
    m = digest_message(
        "all_clear",
        "15 January 2027",
        upgrade_content(DigestUpgrade("s" * 500, "h" * 500, 1, 0)),
        QUIET,
        None,
        None,
        None,
    )
    assert len(m.sections[-1].text) < 400


def quiet_content(suggestions: int) -> DigestInput:
    return DigestInput(START, T, (), {}, 0, 0, suggestions=suggestions)


@pytest.mark.parametrize(
    ("count", "line"),
    [
        (1, "1 new suggestion on the Tuning page."),
        (3, "3 new suggestions on the Tuning page."),
        (1_200, "1,200 new suggestions on the Tuning page."),
    ],
)
def test_digest_message_points_at_new_suggestions(count: int, line: str) -> None:
    content = DigestInput(
        START,
        T,
        (digest_item(1, "new"),),
        {"nas": {"web": {"new": 1}}},
        0,
        0,
        suggestions=count,
    )
    m = digest_message("summary", "15 January 2027", content, QUIET, None, None, None)
    assert m.sections[-1] == Section(None, line, False)
    assert m.footer == FOOTER


def test_all_clear_points_at_new_suggestions() -> None:
    content = DigestInput(START, T, (), {}, 2, 0, suggestions=3)
    m = digest_message("all_clear", "15 January 2027", content, QUIET, None, None, None)
    assert [section.text for section in m.sections] == [
        "Not listed: 2 muted.",
        "3 new suggestions on the Tuning page.",
    ]
    assert m.footer == FOOTER
    assert not m.sections[-1].untrusted


def test_no_line_without_new_suggestions() -> None:
    m = digest_message("all_clear", "15 January 2027", quiet_content(0), QUIET, None, None, None)
    assert [section.text for section in m.sections] == ["Nothing to report for this period."]
    content = DigestInput(START, T, (digest_item(1, "new"),), {"nas": {"web": {"new": 1}}}, 0, 0)
    m = digest_message("list", "15 January 2027", content, QUIET, "no_provider", None, None)
    assert "Tuning page" not in render(m, "text")[1]


def test_the_line_comes_after_the_note_of_what_was_left_out() -> None:
    content = DigestInput(
        START,
        T,
        (),
        {},
        0,
        2,
        one_window(EventRef("docker_restarted", T, 1, "alpha", {})),
        suggestions=1,
    )
    m = digest_message("list", "15 January 2027", content, QUIET, "no_provider", None, None)
    texts = [section.text for section in m.sections]
    assert texts[-1] == "1 new suggestion on the Tuning page."
    assert texts.index("Not listed: 2 ignored.") < len(texts) - 1


async def test_the_digest_says_so_when_there_are_new_suggestions(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    await seed.suggestion(created_ms=T - H)
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.kind == "all_clear"
    [notification] = await rows(engine, schema.notifications)
    # The title says it is all clear; the body carries only what there is to say.
    title, body = text_of(notification)
    assert title.startswith("All clear for ")
    assert body == "1 new suggestion on the Tuning page."


ALONE_BEGINS = (
    "From tonight Panoptes makes the changes that are safe to make by itself and lists each on"
    " the Tuning page, where you can undo any of them or turn this off."
)


@pytest.mark.parametrize(
    ("since", "begins"),
    [(START, True), (T - 1, True), (START - 1, False), (T, False), (None, False)],
)
async def test_digest_input_says_when_panoptes_began_to_act_alone_in_its_period(
    engine: AsyncEngine, since: int | None, begins: bool
) -> None:
    if since is not None:
        async with engine.begin() as conn:
            await set_setting(conn, "learning.alone_since_ms", since)
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    assert content.alone_begins is begins
    # Not news about the watched systems, so it makes no digest by itself.
    assert content.empty


def test_the_digest_says_once_that_panoptes_now_acts_alone_and_how_to_stop_it() -> None:
    content = DigestInput(START, T, (), {}, 0, 0, suggestions=2, alone_begins=True)
    m = digest_message("all_clear", "15 January 2027", content, QUIET, None, None, None)
    assert [section.text for section in m.sections[-2:]] == [
        "2 new suggestions on the Tuning page.",
        ALONE_BEGINS,
    ]
    assert m.sections[-1] == Section(None, ALONE_BEGINS, False)
    plain = DigestInput(START, T, (), {}, 0, 0, suggestions=2)
    m = digest_message("all_clear", "15 January 2027", plain, QUIET, None, None, None)
    assert ALONE_BEGINS not in [section.text for section in m.sections]


def test_a_digest_that_only_says_panoptes_now_acts_alone_is_not_an_all_clear_text() -> None:
    content = DigestInput(START, T, (), {}, 0, 0, alone_begins=True)
    m = digest_message("all_clear", "15 January 2027", content, QUIET, None, None, None)
    assert [section.text for section in m.sections] == [ALONE_BEGINS]


async def made_alone(seed: Seed, key: str, at_ms: int, **values: Any) -> int:
    row = {"status": "accepted", "decided_ms": at_ms, "decided_by": "panoptes"} | values
    return await seed.suggestion("calibration", key, **row)


async def test_digest_input_counts_what_panoptes_did_alone_in_the_period(
    engine: AsyncEngine, seed: Seed
) -> None:
    trial = 14 * DAY
    await made_alone(seed, "applied", T - H)
    await made_alone(seed, "applied at the start", START)
    await made_alone(seed, "began", T - H, trial_until_ms=T - H + trial)
    # Begun in the period and already taken back by the owner: it still began.
    await made_alone(
        seed,
        "began, undone",
        T - 1,
        status="dismissed",
        trial_until_ms=START + H + trial,
        trial_ended_ms=T - 1,
        trial_end="undone",
    )
    await made_alone(
        seed,
        "kept by the owner",
        START - 5 * DAY,
        trial_until_ms=START + 9 * DAY,
        trial_ended_ms=T - H,
        trial_end="kept",
    )
    await made_alone(
        seed,
        "kept at its term",
        START - 14 * DAY,
        trial_until_ms=START + H,
        trial_ended_ms=START + H,
        trial_end="clean",
    )
    await made_alone(
        seed,
        "worse",
        T - H,
        status="dismissed",
        trial_until_ms=START + 9 * DAY,
        trial_ended_ms=T - H,
        trial_end="worse",
    )
    # Outside the period, the owner's own, or ended by the owner's hand: none counts.
    await made_alone(seed, "before", START - 1)
    await made_alone(seed, "at the end", T)
    await seed.suggestion(key="owners", status="accepted", decided_ms=T - H, decided_by="owner")
    await seed.suggestion(key="from before", status="accepted", decided_ms=T - H)
    await made_alone(
        seed,
        "changed",
        START - 5 * DAY,
        trial_until_ms=START + 9 * DAY,
        trial_ended_ms=T - H,
        trial_end="changed",
    )
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    assert content.alone == DigestAlone(applied=2, trials=2, kept=2, taken_back=1)
    # Not news about the watched systems, so it makes no digest by itself.
    assert content.empty


async def test_digest_input_of_a_hub_that_did_nothing_alone(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        content = await digest_input(conn, START, T)
    assert content.alone == DigestAlone()


@pytest.mark.parametrize(
    ("alone", "sentence"),
    [
        (DigestAlone(applied=1), "Without you, Panoptes made 1 change."),
        (DigestAlone(applied=3), "Without you, Panoptes made 3 changes."),
        (DigestAlone(trials=1), "Without you, Panoptes began 1 trial."),
        (
            DigestAlone(applied=2, trials=1),
            "Without you, Panoptes made 2 changes and began 1 trial.",
        ),
        (DigestAlone(kept=2), "Without you, Panoptes kept 2 trials."),
        (
            DigestAlone(taken_back=1),
            "Without you, Panoptes took 1 trial back because the service got worse.",
        ),
        (
            DigestAlone(applied=1, trials=2, kept=1, taken_back=1),
            "Without you, Panoptes made 1 change, began 2 trials, kept 1 trial and took 1 trial"
            " back because the service got worse.",
        ),
    ],
)
def test_the_digest_says_what_was_done_without_the_owner(alone: DigestAlone, sentence: str) -> None:
    content = DigestInput(START, T, (), {}, 0, 0, suggestions=1, alone=alone)
    m = digest_message("all_clear", "15 January 2027", content, QUIET, None, None, None)
    assert [section.text for section in m.sections[-2:]] == [
        "1 new suggestion on the Tuning page.",
        f"{sentence} Each is on the Tuning page, where you can undo it.",
    ]
    # Panoptes's own words and counts, with no name from a host in them.
    assert m.sections[-1].untrusted is False


def test_a_digest_of_a_period_in_which_nothing_was_done_alone_says_nothing_of_it() -> None:
    content = DigestInput(START, T, (), {}, 0, 0, suggestions=1)
    m = digest_message("all_clear", "15 January 2027", content, QUIET, None, None, None)
    assert not any("Without you" in section.text for section in m.sections)


def spot(check_id: int, title: str, stream: str | None = "app") -> SpotCheck:
    return SpotCheck(check_id, "2027-01-11", check_id, title, "nas", stream, T, None, None, None)


def test_the_digest_carries_the_weeks_spot_check_as_its_last_section() -> None:
    content = DigestInput(START, T, (), {}, 0, 0, suggestions=1)
    spots = [spot(1, "cache volume nearly full"), spot(2, "host said hello", None)]
    m = digest_message(
        "all_clear", "15 January 2027", content, QUIET, None, None, None, spots=spots
    )
    assert m.sections[-1] == Section(
        "To check",
        "Kept from you as noise this week: cache volume nearly full (app on nas); host said hello"
        " (nas). Say whether each was right on the Tuning page, under Learning.",
        True,
    )
    assert m.sections[-2].text == "1 new suggestion on the Tuning page."


def test_a_spot_check_does_not_stand_in_for_the_all_clear() -> None:
    content = DigestInput(START, T, (), {}, 0, 0)
    m = digest_message(
        "all_clear", "15 January 2027", content, QUIET, None, None, None, spots=[spot(1, "x")]
    )
    assert [section.label for section in m.sections] == [None, "To check"]
    assert m.sections[0].text == ALL_CLEAR_TEXT


def test_a_spot_checks_title_is_cut_and_escaped_in_every_format() -> None:
    content = DigestInput(START, T, (), {}, 0, 0)
    hostile = [spot(1, "<script>x</script>" + "y" * 500, "<b>app</b>")]
    m = digest_message(
        "all_clear", "15 January 2027", content, QUIET, None, None, None, spots=hostile
    )
    assert len(m.sections[-1].text) < 400
    for fmt in ("html", "markdown"):
        body = render(m, fmt)[1]
        assert "<script>" not in body and "<b>app" not in body
    assert "&lt;script&gt;" in render(m, "html")[1]


async def noise_checked(engine: AsyncEngine, seed: Seed) -> list[SpotCheck]:
    """Three things a model judged noise this week, drawn as the night draws them."""
    source = await seed.source("nas")
    stream = await seed.stream(source, "app")
    for n in range(3):
        await seed.issue(
            source,
            stream,
            f"chatter {n}",
            severity="ignore",
            verdict={"by": "model", "base": "ignore"},
            triaged_ms=T - H,
        )
    async with engine.begin() as conn:
        return await spot_checks.draw(conn, spot_checks.week_of(NOW, UTC), NOW - H)


async def test_the_first_digest_of_the_week_that_is_sent_tells_the_spot_check_once(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    drawn = await noise_checked(engine, seed)
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.kind == "all_clear"
    message = await message_of(engine)
    last = message.sections[-1]
    assert (last.label, last.untrusted) == ("To check", True)
    for check in drawn:
        assert f"{check.title} (app on nas)" in last.text
    week = spot_checks.week_of(NOW, UTC)
    async with engine.connect() as conn:
        assert await spot_checks.untold(conn, week) == []
        assert {c.told_ms for c in await spot_checks.this_week(conn, week)} == {NOW}
    # The next day's digest has nothing left of it to tell.
    later = await make_digest(engine, box, NOW + DAY, redactor=REDACTOR)
    assert later is not None
    [_, second] = await rows(engine, schema.notifications)
    assert "To check" not in [s.label for s in Message.from_json(second.message).sections]


async def test_a_digest_that_is_not_sent_leaves_the_spot_check_for_one_that_is(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine, all_clear=False)
    await channel(engine, box)
    await noise_checked(engine, seed)
    made = await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert made is not None and made.notification_id is None
    async with engine.connect() as conn:
        assert len(await spot_checks.untold(conn, spot_checks.week_of(NOW, UTC))) == 3


async def test_an_answered_check_is_not_told(
    engine: AsyncEngine, box: SecretBox, seed: Seed
) -> None:
    await notifications(engine)
    await channel(engine, box)
    drawn = await noise_checked(engine, seed)
    async with engine.begin() as conn:
        for check in drawn:
            await spot_checks.answer(conn, check.id, "right", NOW - 1)
    await make_digest(engine, box, NOW, redactor=REDACTOR)
    assert "To check" not in [s.label for s in (await message_of(engine)).sections]


def spiked(stream: str, source: str, lines: int, usual: int) -> NamedSpike:
    found = Spike(1, 1, T - H, T, None, lines, usual, lines // max(1, usual), [])
    return NamedSpike(found, stream, source)


def test_the_digest_says_which_streams_were_busier_than_usual() -> None:
    content = DigestInput(START, T, (), {}, 0, 0)
    m = digest_message(
        "all_clear",
        "15 January 2027",
        content,
        QUIET,
        None,
        None,
        None,
        spikes=[spiked("app", "nas", 6_000, 100), spiked("db", "nas", 900, 0)],
    )
    assert (
        Section(
            "Busier than usual",
            "app on nas logged 60 times its usual hour (6,000 lines against about 100); db on nas "
            "logged 900 lines in an hour, where it usually logs next to none.",
            True,
        )
        in m.sections
    )
    # A spike is news of the watched systems, so it is no all-clear.
    assert ALL_CLEAR_TEXT not in [section.text for section in m.sections]


def test_a_long_list_of_spikes_is_cut_and_counted() -> None:
    content = DigestInput(START, T, (), {}, 0, 0)
    many = [spiked(f"s{n}", "nas", 900, 10) for n in range(8)]
    m = digest_message(
        "all_clear", "15 January 2027", content, QUIET, None, None, None, spikes=many
    )
    [section] = [s for s in m.sections if s.label == "Busier than usual"]
    assert section.text.endswith("and 3 more.")
