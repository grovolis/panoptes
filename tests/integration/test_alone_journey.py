"""The journey of a change Panoptes makes alone, through the HTTP app on the test's clock: three
alerts the owner quietens, a first night that only says what begins, a second that sends the
stream to the digest on trial, a problem held there, the same problem getting worse and alerting
in the pass that sees it, the night that ends the trial and takes the pin back, and the nights
after, on which it is not tried again."""

from typing import Any

import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from panoptes.db import schema
from panoptes.digest.content import digest_input
from panoptes.learning import alone, registry
from panoptes.learning.calibration import KIND
from panoptes.store.triage import Verdict, Written, write_verdict
from panoptes.triage.severity import Severity
from seed import DAY, H, Seed


async def judged(engine: AsyncEngine, issue_id: int, status: str, now_ms: int) -> Written:
    """The model calls it an alert, written as the pass that read `status` writes it."""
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
            conn, issue_id, status, given, reason=status, baseline=False, now_ms=now_ms
        )
    assert written is not None
    return written


async def test_a_stream_goes_to_the_digest_on_trial_and_comes_back_when_it_gets_worse(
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

    async def severity(issue_id: int) -> str:
        return str((await read(f"/api/issues/{issue_id}"))["severity"])

    async def stream_pin() -> tuple[str | None, str | None]:
        s = schema.streams.c
        async with engine.connect() as conn:
            row = (await conn.execute(sa.select(s.pin, s.pin_origin).where(s.id == stream))).one()
        return row.pin, row.pin_origin

    async def night() -> None:
        clock.advance(DAY)
        await alone.run_night(engine, clock.now_ms, registry.producers(BOX))

    # 1. Three alerts over a week, which the owner answers by muting two and ignoring one.
    alerted = []
    for n, title in enumerate(("ERROR queue a", "ERROR queue b", "ERROR queue c")):
        issue = await seed.issue(source, stream, title, status="open")
        await seed.insert(
            schema.issue_events,
            issue_id=issue,
            at_ms=clock.now_ms - (7 - 2 * n) * DAY,
            type="alert_sent",
            detail={},
        )
        alerted.append(issue)
    assert (await sign_in(client, account)).status_code == 200
    await send(f"/api/issues/{alerted[0]}/mute", {"for_minutes": None})
    await send(f"/api/issues/{alerted[1]}/mute", {"for_minutes": 60})
    await send(f"/api/issues/{alerted[2]}/ignore")

    # 2. The first night changes nothing. It offers the digest as before and marks that acting
    # alone has begun, which that morning's digest says once.
    await night()
    began = clock.now_ms
    listed = await read("/api/suggestions")
    [offered] = listed["open"]
    assert (offered["kind"], offered["proposal"]) == (KIND, {"pin": "digest"})
    assert listed["alone"] == []
    assert listed["acting"] == {"on": True, "since_ms": began, "noticed": False}
    assert await stream_pin() == (None, None)
    async with engine.connect() as conn:
        assert (await digest_input(conn, began - H, began + H)).alone_begins

    # 3. The second night makes the change itself, on trial for two weeks: nothing is left to
    # ask, and what it did is listed with its reason and an Undo.
    await night()
    started = clock.now_ms
    assert (await sign_in(client, account)).status_code == 200
    listed = await read("/api/suggestions")
    assert listed["open"] == [] and listed["open_total"] == 0
    assert (await read("/api/tuning"))["counts"]["suggestions"] == 0
    [trial] = listed["alone"]
    assert (trial["id"], trial["status"], trial["decided_by"]) == (
        offered["id"],
        "accepted",
        "panoptes",
    )
    assert (trial["trial_until_ms"], trial["trial_end"], trial["undoable"]) == (
        started + 14 * DAY,
        None,
        True,
    )
    assert trial["why"] == "3 alerts in 30 days; after 3 of them you muted or ignored the issue."
    assert await stream_pin() == ("digest", "trial")
    async with engine.connect() as conn:
        assert not (await digest_input(conn, started - H, started + H)).alone_begins

    # 4. A new problem in the stream's logs that the model calls an alert is held in the digest.
    clock.advance(H)
    held = await seed.issue(
        source, stream, "ERROR queue d", status="new", last_seen_ms=clock.now_ms
    )
    calm = await seed.issue(
        source, stream, "ERROR queue e", status="new", last_seen_ms=clock.now_ms
    )
    for issue in (held, calm):
        assert await judged(engine, issue, "new", clock.now_ms) == Written(Severity.DIGEST, False)
        assert await severity(issue) == "digest"
    assert (await read(f"/api/issues/{held}"))["stream_pin_origin"] == "trial"

    # 5. It gets worse. The trial lets go of it, so the pass that sees it alerts, at once.
    clock.advance(H)
    await seed.update(schema.issues, held, status="worse", escalated_ms=clock.now_ms)
    await seed.insert(
        schema.issue_events, issue_id=held, at_ms=clock.now_ms, type="escalated", detail={}
    )
    assert await judged(engine, held, "worse", clock.now_ms) == Written(Severity.ALERT, True)
    assert await severity(held) == "alert"
    # What did not get worse is still held, until the night.
    assert await severity(calm) == "digest"

    # 6. That night the trial ends as worse: the pin is taken back and everything it held
    # alerts again. It is told for a week as taken back, with nothing left to undo.
    await night()
    assert (await sign_in(client, account)).status_code == 200
    assert await stream_pin() == (None, None)
    assert await severity(calm) == "alert"
    listed = await read("/api/suggestions")
    [ended] = listed["alone"]
    assert (ended["id"], ended["status"], ended["trial_end"], ended["undoable"]) == (
        offered["id"],
        "dismissed",
        "worse",
        False,
    )
    assert ended["trial_ended_ms"] == clock.now_ms
    assert listed["open"] == []

    # 7. The owner's three quietened alerts still stand, but the change is not tried again:
    # ending as worse is remembered as a no.
    await night()
    listed = await read("/api/suggestions")
    assert listed["open"] == []
    assert [s["status"] for s in listed["alone"]] == ["dismissed"]
    assert await stream_pin() == (None, None)
