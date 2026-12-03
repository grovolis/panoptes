"""The journey of a stream whose problems keep to the small hours, through the HTTP app and passes
of the pipeline against the fake Docker and the fake Anthropic API: four weeks of a nightly burst,
the nightly producers offering quiet hours, accepting them, a pass inside them that holds a log
issue's alert and lets a crash loop through, a pass after them that resolves what stopped without
an alert, and Undo, which is refused once the hours have been removed by hand."""

from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

import fakes.server
from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker, client_for
from panoptes.db import schema
from panoptes.learning import registry
from panoptes.learning.producers import run_producers
from panoptes.learning.rhythms import KIND
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.pipeline.runner import run_once
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.sources.local import close_sources
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.notify import set_notification_settings
from panoptes.store.secrets import put_secret
from panoptes.triage import phase
from seed import DAY, MIN, H, Seed

# Midnight UTC on a Wednesday long before the tests run, since the Docker source holds back lines
# stamped ahead of the wall clock. The nightly step runs at 03:00 of it.
TODAY = 1_767_571_200_000 + 30 * DAY
KEY = "synthetic-provider-key-0123456789abcdef"
ERROR = "ERROR the queue refused the connection"
UNDO_REMOVED = "These quiet hours have already been removed."
STILL_ALERT = (
    "Crashes, running out of memory, failing health checks and losing contact would still alert "
    "at once."
)


def tomorrow(hour: int, minute: int = 0) -> int:
    return TODAY + DAY + hour * H + minute * MIN


@pytest.fixture
def clock() -> Clock:
    return Clock(TODAY + 3 * H)


async def test_a_nightly_burst_from_history_to_quiet_hours_and_back(
    account: Owner,
    client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    fake_anthropic: FakeAnthropic,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeDocker()
    app = fake.add(FakeContainer(id="a1" * 32, name="app"))
    source = DockerSource(client_for(fake))
    async with engine.begin() as conn:
        source_id = int(
            (
                await conn.execute(
                    sa.insert(schema.sources)
                    .values(
                        kind="docker_local",
                        name="local",
                        config={},
                        created_ms=TODAY - 40 * DAY,
                        learning_until_ms=TODAY - 30 * DAY,
                    )
                    .returning(schema.sources.c.id)
                )
            ).scalar_one()
        )
        await set_model_settings(conn, {"triage": {"preset": "anthropic"}}, box=BOX)
        await put_secret(conn, BOX, key_name("anthropic"), KEY, 0)
        await set_notification_settings(conn, {"digest_timezone": "UTC"})

    def provider(preset: Any, job: Any, key: str | None) -> Provider:
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    default = fakes.server.default_verdicts

    def alerting(data: str) -> str:
        return default(data).replace('"severity": "digest"', '"severity": "alert"')

    monkeypatch.setattr(phase, "build_provider", provider)
    monkeypatch.setattr(fakes.server, "default_verdicts", alerting)
    sources: dict[int, Source] = {source_id: source}

    async def run(now_ms: int) -> None:
        summary = await run_once(engine, sources, now_ms=now_ms, box=BOX)
        assert summary.errors == ()

    async def rows(table: sa.Table, *where: Any) -> list[Any]:
        async with engine.connect() as conn:
            result = await conn.execute(sa.select(table).where(*where).order_by(*table.primary_key))
            return list(result)

    async def read(path: str) -> Any:
        r = await client.get(path)
        assert r.status_code == 200, r.text
        return r.json()

    async def post(path: str, body: dict[str, Any], status: int = 200) -> Any:
        r = await client.post(path, json=body, headers=await csrf_headers(client))
        assert r.status_code == status, r.text
        return r.json()

    async def decide(shown: dict[str, Any], verb: str) -> dict[str, Any]:
        done: dict[str, Any] = await post(
            f"/api/suggestions/{shown['id']}/{verb}", {"revision": shown["revision"]}
        )
        return done

    async def alerts() -> list[Any]:
        return await rows(schema.notifications, schema.notifications.c.kind == "alert")

    async def covered(notification_id: int) -> set[int]:
        found = await rows(
            schema.notification_issues,
            schema.notification_issues.c.notification_id == notification_id,
        )
        return {row.issue_id for row in found}

    async def queued() -> set[int]:
        async with engine.connect() as conn:
            found = await conn.execute(sa.select(schema.alert_queue.c.issue_id))
            return {row.issue_id for row in found}

    # 1. Four weeks of a burst at 02:00 UTC every night, the stream read whole throughout, and an
    # issue it raised each time. The marker is 29 days old, so the window is all kept history.
    await run(TODAY + H)
    [stream_row] = await rows(schema.streams)
    stream = int(stream_row.id)
    seed = Seed(engine, TODAY)
    history = await seed.issue(source_id, stream, "ERROR nightly sync", status="resolved")
    first = TODAY - 28 * DAY
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.stream_read_hours).prefix_with("OR IGNORE"),
            [{"stream_id": stream, "hour_ms": h} for h in range(first, TODAY, H)],
        )
        nightly = [first + n * DAY + 2 * H for n in range(28)]
        await conn.execute(
            sa.insert(schema.stream_hours),
            [{"stream_id": stream, "hour_ms": h, "events": 3, "candidates": 3} for h in nightly],
        )
        await conn.execute(
            sa.insert(schema.issue_hours),
            [{"issue_id": history, "hour_ms": h, "count": 3} for h in nightly],
        )
    await seed.put(schema.settings, key="learning.rhythms_since_ms", value=clock.now_ms - 29 * DAY)

    # 2. The night's producers offer quiet hours, with the rhythm as the why.
    await run_producers(engine, clock.now_ms, registry.producers(BOX))
    assert (await sign_in(client, account)).status_code == 200
    [offered] = [s for s in (await read("/api/suggestions"))["open"] if s["kind"] == KIND]
    assert offered["title"] == "Quiet hours for app, every day 01:30–03:30"
    assert offered["proposal"] == {"weekdays": 127, "start_minute": 90, "minutes": 120}
    assert offered["why"] == (
        "Problems in bursts between 02:00 and 03:00 on 7 of the last 7 days, and little at other "
        "times. Its alerts in those hours would wait until they end, and a problem not seen in "
        "their last quarter of an hour would be resolved without one if its logs can be read "
        f"then. {STILL_ALERT}"
    )

    # 3. Accepting sets them, and the Learning page's list shows them.
    accepted = await decide(offered, "accept")
    assert accepted["status"] == "accepted"
    listed = await read("/api/quiet-hours")
    assert listed["zone"] == "UTC"
    [hours] = listed["quiet_hours"]
    assert hours == {
        "id": hours["id"],
        "scope": "stream",
        "source_id": source_id,
        "stream_id": stream,
        "name": "app",
        "host": "local",
        "weekdays": 127,
        "start_minute": 90,
        "minutes": 120,
        "origin": "suggestion",
    }

    # 4. At 02:10 a new log issue is held, and a crash loop on the same stream alerts at once.
    await run(tomorrow(2, 5))
    app.lines.append((tomorrow(2, 9) * 1_000_000, False, ERROR.encode()))
    await run(tomorrow(2, 10))
    [held] = await rows(schema.issues, schema.issues.c.kind == "log", schema.issues.c.id != history)
    assert (held.severity, held.quiet_hours_id, held.quiet_until_ms) == (
        "alert",
        hours["id"],
        tomorrow(3, 30),
    )
    assert await queued() == {held.id}
    assert await alerts() == []

    app.restart_count = 3
    await run(tomorrow(2, 15))
    [loop] = await rows(schema.issues, schema.issues.c.key == "obs:restart_loop")
    assert (loop.hard_rule, loop.quiet_hours_id) == (True, None)
    [alert] = await alerts()
    assert await covered(alert.id) == {loop.id}
    assert await queued() == {held.id}

    # 5. At 03:31 what stopped well before 03:30 resolves without an alert.
    await run(tomorrow(3, 31))
    [resolved] = await rows(schema.issues, schema.issues.c.id == held.id)
    assert resolved.status == "resolved"
    assert (resolved.quiet_hours_id, resolved.quiet_until_ms) == (None, None)
    [event] = await rows(
        schema.issue_events,
        schema.issue_events.c.issue_id == held.id,
        schema.issue_events.c.type == "resolved",
    )
    assert event.detail == {"by": "quiet_hours"}
    assert [a.id for a in await alerts()] == [alert.id]
    assert await queued() == set()

    # 6. Undo removes the hours and reopens the suggestion.
    reopened = await decide(accepted, "undo")
    assert reopened["status"] == "open"
    assert (await read("/api/quiet-hours"))["quiet_hours"] == []

    # 7. Accepting again and removing the hours by hand leaves Undo nothing to undo.
    again = await decide(reopened, "accept")
    [remade] = (await read("/api/quiet-hours"))["quiet_hours"]
    r = await client.delete(f"/api/quiet-hours/{remade['id']}", headers=await csrf_headers(client))
    assert r.status_code == 204
    assert (await read("/api/quiet-hours"))["quiet_hours"] == []
    refused = await post(
        f"/api/suggestions/{again['id']}/undo", {"revision": again["revision"]}, status=409
    )
    assert refused == {"detail": UNDO_REMOVED}
    await close_sources(sources)
