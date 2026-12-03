"""The journey of a stream whose alerts the owner keeps quieting, through the HTTP app on the
test's clock: three alerts over a week, two muted and one ignored through the issue routes, the
nightly producers offering the digest, accepting it pinning the stream as a suggestion does, which
leaves a hard rule alerting, undoing it, and a pin by hand, which is the owner's and outranks
hard rules."""

from typing import Any

import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from panoptes.db import schema
from panoptes.learning import registry
from panoptes.learning.calibration import KIND
from panoptes.learning.producers import run_producers
from panoptes.store.triage import Verdict, write_verdict
from panoptes.triage.severity import Severity
from seed import DAY, Seed

STILL_ALERT = (
    "Crashes, running out of memory, failing health checks and losing contact will still alert."
)


async def verdict_for(engine: AsyncEngine, issue_id: int, now_ms: int) -> None:
    given = Verdict(
        severity=Severity.ALERT,
        model_severity=Severity.ALERT,
        summary="The job runner cannot reach its queue.",
        cause="The queue host refused the connection.",
        next_step="Check that the queue container is running.",
        by="model",
        note=None,
        model="example-model",
        base=Severity.ALERT,
    )
    async with engine.begin() as conn:
        written = await write_verdict(
            conn, issue_id, "new", given, reason="new", baseline=False, now_ms=now_ms
        )
    assert written is not None


async def test_a_stream_from_alerts_the_owner_quiets_to_a_pin_and_back(
    account: Owner, client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    # A hub that has kept 30 days of history since an earlier night.
    await seed.put(
        schema.settings, key="learning.calibration_since_ms", value=clock.now_ms - 30 * DAY
    )
    source = await seed.source()
    stream = await seed.stream(source, "worker")

    async def read(path: str) -> Any:
        r = await client.get(path)
        assert r.status_code == 200, r.text
        return r.json()

    async def send(path: str, body: dict[str, Any] | None = None) -> Any:
        r = await client.post(path, json=body, headers=await csrf_headers(client))
        assert r.status_code == 200, r.text
        return r.json()

    async def decide(shown: dict[str, Any], verb: str) -> dict[str, Any]:
        done: dict[str, Any] = await send(
            f"/api/suggestions/{shown['id']}/{verb}", {"revision": shown["revision"]}
        )
        return done

    async def severity(issue_id: int) -> str:
        return str((await read(f"/api/issues/{issue_id}"))["severity"])

    async def stream_pin() -> tuple[str | None, str | None]:
        s = schema.streams.c
        async with engine.connect() as conn:
            row = (await conn.execute(sa.select(s.pin, s.pin_origin).where(s.id == stream))).one()
        return row.pin, row.pin_origin

    # 1. Three alerts over a week, which the owner answers by muting two and ignoring one.
    alerted = []
    for n, title in enumerate(("ERROR queue a", "ERROR queue b", "ERROR queue c")):
        issue = await seed.issue(source, stream, title, status="open")
        sent_ms = clock.now_ms - (7 - 2 * n) * DAY
        notification = await seed.notification("alert", sent_ms)
        await seed.put(
            schema.notification_issues,
            notification_id=notification,
            issue_id=issue,
            role="sent",
        )
        # Delivered, as the courier records an alert's first delivery.
        await seed.delivery(notification, "sent", sent_ms=sent_ms)
        await seed.insert(
            schema.issue_events,
            issue_id=issue,
            at_ms=sent_ms,
            type="alert_sent",
            detail={"notification_id": notification},
        )
        alerted.append(issue)
    assert (await sign_in(client, account)).status_code == 200
    await send(f"/api/issues/{alerted[0]}/mute", {"for_minutes": None})
    await send(f"/api/issues/{alerted[1]}/mute", {"for_minutes": 60})
    await send(f"/api/issues/{alerted[2]}/ignore")

    # 2. The night's producers offer the digest, with what the owner did as the why.
    clock.advance(DAY)
    await run_producers(engine, clock.now_ms, registry.producers(BOX))
    [offered] = (await read("/api/suggestions"))["open"]
    assert offered["kind"] == KIND
    assert offered["proposal"] == {"pin": "digest"}
    assert offered["why"] == (
        f"3 alerts in 30 days; after 3 of them you muted or ignored the issue. {STILL_ALERT}"
    )

    # 3. A hard rule and a log issue that alert, before the stream is pinned.
    hard = await seed.observation(
        source, stream, "oom_killed", status="new", hard_rule=True, last_seen_ms=clock.now_ms
    )
    plain = await seed.issue(
        source, stream, "ERROR queue d", status="new", last_seen_ms=clock.now_ms
    )
    for issue in (hard, plain):
        await verdict_for(engine, issue, clock.now_ms)
        assert await severity(issue) == "alert"

    # 4. Accepting pins the stream as a suggestion, so only the log issue goes to the digest.
    assert (await sign_in(client, account)).status_code == 200
    accepted = await decide(offered, "accept")
    assert accepted["status"] == "accepted"
    assert await stream_pin() == ("digest", "suggestion")
    assert await severity(plain) == "digest"
    assert await severity(hard) == "alert"
    assert (await read(f"/api/issues/{plain}"))["stream_pin_origin"] == "suggestion"

    # 5. Undoing clears the pin and both alert again.
    reopened = await decide(accepted, "undo")
    assert reopened["status"] == "open"
    assert await stream_pin() == (None, None)
    assert await severity(plain) == "alert"
    assert await severity(hard) == "alert"

    # 6. Accepting again and then pinning by hand makes the pin the owner's, which outranks the
    # hard rule as it always has.
    again = await decide(reopened, "accept")
    assert await stream_pin() == ("digest", "suggestion")
    assert await severity(hard) == "alert"
    assert again["status"] == "accepted"
    pinned = await send(f"/api/streams/{stream}/pin", {"pin": "digest"})
    assert pinned == {"id": stream, "pin": "digest"}
    assert await stream_pin() == ("digest", "owner")
    assert await severity(plain) == "digest"
    assert await severity(hard) == "digest"
