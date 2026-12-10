"""What the Tuning page reads of its own: how much each of its tabs holds, the pins, and every
host's routines in one answer."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from panoptes.pipeline.routines import Schedule
from panoptes.store import routines as routine_store
from panoptes.store.settings import set_pipeline_settings
from seed import DAY, MIN, H, Seed

EVERY_EVENING = Schedule(1440, 127, 19 * 60 + 10, 20)


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def read(client: AsyncClient, path: str, **params: int) -> dict[str, Any]:
    r = await client.get(path, params=params)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def routine(seed: Seed, source: int, stream: int, name: str, **values: Any) -> int:
    async with seed.engine.begin() as conn:
        return await routine_store.create(
            conn,
            source_id=source,
            stream_id=stream,
            name=name,
            schedule=EVERY_EVENING,
            usual_minutes=4,
            long_minutes=12,
            origin="suggestion",
            now_ms=seed.now_ms - 3 * DAY,
            **values,
        )


async def offer(seed: Seed, source: int, stream: int, name: str) -> int:
    return await seed.suggestion(
        "routine",
        f"stream:{stream}",
        source_id=source,
        stream_id=stream,
        proposal=EVERY_EVENING.as_dict(),
        evidence={"stream_id": stream, "name": name},
    )


async def test_an_empty_hub_counts_nothing(signed_in: AsyncClient) -> None:
    assert await read(signed_in, "/api/tuning") == {
        "counts": {
            "suggestions": 0,
            "facts": 0,
            "rules": 0,
            "severity": 0,
            "quiet_hours": 0,
            "routines": 0,
        },
        "today": {"candidates": 0, "ignored": 0},
    }


async def test_counts_what_each_tab_holds(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    nas = await seed.source("nas")
    new = await seed.source("edge-1", first_read_ms=None)
    app = await seed.stream(nas, "app", pin="digest")
    db = await seed.stream(nas, "db")
    await seed.stream(nas, "old", pin="ignore", gone=True)
    await seed.stream(new, "mqtt", pin="alert", pin_origin="suggestion")
    await seed.issue(nas, db, "ERROR slow query", pin="digest")
    await seed.issue(nas, db, "ERROR deadlock", pin="alert", status="resolved")
    await seed.issue(nas, app, "ERROR no pin")
    await seed.suggestion(key="a")
    await seed.suggestion(key="b")
    await seed.suggestion(key="c", status="dismissed", decided_ms=now)
    for text in ("The NAS sleeps at night.", "Backups run at 02:00.", "db restarts weekly."):
        await seed.insert(
            schema.facts, text=text, created_ms=now, origin="owner", counted_from_ms=now
        )
    await seed.insert(schema.ignore_rules, kind="regex", value="health", created_ms=now)
    await seed.insert(
        schema.quiet_hours,
        stream_id=app,
        weekdays=127,
        start_minute=60,
        minutes=20,
        created_ms=now,
        origin="suggestion",
    )
    await routine(seed, nas, app, "Backup")
    await routine(seed, nas, db, "Vacuum")
    await offer(seed, nas, db, "Dump")

    assert (await read(signed_in, "/api/tuning"))["counts"] == {
        # The offered routine is a suggestion until it is decided.
        "suggestions": 3,
        "facts": 3,
        "rules": 1,
        # Two streams that are still listed and two issues with a pin of their own.
        "severity": 4,
        "quiet_hours": 1,
        "routines": 2,
    }


async def test_today_sums_the_candidate_lines_and_those_the_rules_took(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    start = now - 6 * H
    await seed.run(now - 7 * H, candidates=500, ignored_events=400)
    await seed.run(now - 5 * H, candidates=100, ignored_events=60)
    await seed.run(now - H, candidates=40, ignored_events=4)
    # A pass still running has counted nothing yet.
    await seed.run(now - MIN, candidates=9, ignored_events=9, finished_ms=None)

    body = await read(signed_in, "/api/tuning", day_start_ms=start)
    assert body["today"] == {"candidates": 140, "ignored": 64}
    # Without the page's midnight, the last 24 hours stand in for today.
    assert (await read(signed_in, "/api/tuning"))["today"] == {"candidates": 640, "ignored": 464}

    for bad in (now + 1, now - 3 * DAY):
        r = await signed_in.get("/api/tuning", params={"day_start_ms": bad})
        assert r.status_code == 422, r.text


async def test_severity_lists_the_pinned_streams_and_the_issues_with_a_pin_of_their_own(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    nas = await seed.source("nas")
    edge = await seed.source("edge-1")
    web = await seed.stream(nas, "web", pin="digest")
    db = await seed.stream(nas, "db")
    await seed.stream(nas, "old", pin="ignore", gone=True)
    mqtt = await seed.stream(edge, "mqtt", pin="alert", pin_origin="suggestion")
    slow = await seed.issue(
        nas, db, "ERROR slow query", pin="digest", status="open", last_seen_ms=now - H
    )
    dead = await seed.issue(
        nas, db, "ERROR deadlock", pin="alert", status="resolved", last_seen_ms=now - 2 * DAY
    )
    host = await seed.observation(edge, None, "unreachable", pin="ignore", last_seen_ms=now - MIN)
    await seed.issue(nas, web, "ERROR follows its stream")

    assert await read(signed_in, "/api/tuning/severity") == {
        # By host and then by name, as the Hosts page lists them.
        "streams": [
            {
                "id": mqtt,
                "name": "mqtt",
                "pin": "alert",
                "origin": "suggestion",
                "source": {"id": edge, "name": "edge-1"},
            },
            {
                "id": web,
                "name": "web",
                "pin": "digest",
                "origin": "owner",
                "source": {"id": nas, "name": "nas"},
            },
        ],
        # Last seen first.
        "issues": [
            {
                "id": host,
                "title": "observation unreachable",
                "pin": "ignore",
                "status": "untriaged",
                "last_seen_ms": now - MIN,
                "source": {"id": edge, "name": "edge-1"},
                "stream": None,
            },
            {
                "id": slow,
                "title": "ERROR slow query",
                "pin": "digest",
                "status": "open",
                "last_seen_ms": now - H,
                "source": {"id": nas, "name": "nas"},
                "stream": {"id": db, "name": "db"},
            },
            {
                "id": dead,
                "title": "ERROR deadlock",
                "pin": "alert",
                "status": "resolved",
                "last_seen_ms": now - 2 * DAY,
                "source": {"id": nas, "name": "nas"},
                "stream": {"id": db, "name": "db"},
            },
        ],
        "issues_total": 3,
    }


async def test_severity_lists_at_most_200_issues_and_says_how_many_there_are(
    signed_in: AsyncClient, seed: Seed
) -> None:
    nas = await seed.source("nas")
    db = await seed.stream(nas, "db")
    for n in range(203):
        await seed.issue(
            nas, db, f"ERROR pattern {n}", pin="digest", last_seen_ms=seed.now_ms - n * MIN
        )
    body = await read(signed_in, "/api/tuning/severity")
    assert (len(body["issues"]), body["issues_total"]) == (200, 203)
    assert body["issues"][0]["title"] == "ERROR pattern 0"


async def test_routines_answers_every_hosts_routines_and_those_offered(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    nas = await seed.source("nas")
    edge = await seed.source("edge-1")
    await seed.source("idle")
    backup = await seed.stream(nas, "backup")
    sync = await seed.stream(edge, "sync")
    dump = await seed.stream(edge, "dump")
    kept = await routine(seed, nas, backup, "Backup", on_miss="alert")
    slot = now - now % DAY - DAY + (19 * 60 + 10) * MIN
    await seed.put(
        schema.routine_runs,
        routine_id=kept,
        slot_ms=slot,
        start_ms=slot + MIN,
        end_ms=slot + 5 * MIN,
        state="ok",
    )
    offered = await offer(seed, edge, dump, "Dump")
    other = await routine(seed, edge, sync, "Sync")
    from_ms = now - 7 * DAY

    body = await read(signed_in, "/api/tuning/routines", from_ms=from_ms)
    assert (body["from_ms"], body["now_ms"]) == (from_ms, now)
    # Only the hosts that have one, by name.
    assert [(h["id"], h["name"]) for h in body["hosts"]] == [(edge, "edge-1"), (nas, "nas")]
    first, second = body["hosts"]
    assert [r["id"] for r in first["routines"]] == [other]
    assert first["offered"] == [
        {
            "suggestion_id": offered,
            "name": "Dump",
            "stream": {"id": dump, "name": "dump"},
            "schedule": EVERY_EVENING.as_dict(),
        }
    ]
    run = {"slot_ms": slot, "start_ms": slot + MIN, "end_ms": slot + 5 * MIN, "state": "ok"}
    assert second == {
        "id": nas,
        "name": "nas",
        "routines": [
            {
                "id": kept,
                "name": "Backup",
                "stream": {"id": backup, "name": "backup"},
                "schedule": EVERY_EVENING.as_dict(),
                "usual_minutes": 4,
                "long_minutes": 12,
                "on_miss": "alert",
                "runs": [run],
                "last_run": run,
                "issue": None,
            }
        ],
        "offered": [],
    }
    # A host's own read answers the same rows.
    own = await read(signed_in, f"/api/sources/{nas}/routines", from_ms=from_ms)
    assert (own["routines"], own["offered"]) == (second["routines"], second["offered"])

    r = await signed_in.get("/api/tuning/routines", params={"from_ms": now - 9 * DAY})
    assert r.status_code == 422, r.text


async def test_the_tuning_reads_need_a_session(client: AsyncClient) -> None:
    for path in ("/api/tuning", "/api/tuning/severity", "/api/tuning/routines"):
        assert (await client.get(path)).status_code == 401


async def alerted(seed: Seed, source: int, stream: int, title: str, did: str | None) -> int:
    """An issue that alerted five days ago, and what the owner did the day after."""
    issue = await seed.issue(source, stream, title)
    at = seed.now_ms - 5 * DAY
    await seed.insert(schema.issue_events, issue_id=issue, at_ms=at, type="alert_sent", detail={})
    if did is not None:
        await seed.insert(
            schema.issue_events, issue_id=issue, at_ms=at + DAY, type=did, detail={"by": "owner"}
        )
    return issue


async def test_the_scorecard_of_a_hub_that_sent_nothing(signed_in: AsyncClient, seed: Seed) -> None:
    body = await read(signed_in, "/api/tuning/scorecard")
    weeks = body.pop("weeks")
    assert body == {
        "days": 30,
        "kept_days": 90,
        "alerts": 0,
        "needed": 0,
        "quietened": 0,
        "cleared": 0,
        "raised": 0,
        "services": [],
    }
    assert [(w["alerts"], w["quietened"]) for w in weeks] == [(0, 0)] * 8
    assert weeks[-1]["from_ms"] == seed.now_ms - 7 * DAY


async def test_the_scorecard_says_what_became_of_each_alert(
    signed_in: AsyncClient, seed: Seed
) -> None:
    nas = await seed.source("nas")
    app = await seed.stream(nas, "app")
    for n in range(3):
        await alerted(seed, nas, app, f"cache pruned {n}", "muted")
    await alerted(seed, nas, app, "disk full", None)
    await seed.suggestion("calibration", f"stream:{app}", stream_id=app, proposal={"pin": "digest"})
    body = await read(signed_in, "/api/tuning/scorecard", days=7)
    assert (body["days"], body["alerts"], body["needed"], body["quietened"], body["cleared"]) == (
        7,
        4,
        1,
        3,
        0,
    )
    assert body["raised"] == 4
    assert body["weeks"][-1] == {"from_ms": seed.now_ms - 7 * DAY, "alerts": 4, "quietened": 3}
    assert body["services"] == [
        {
            "source": {"id": nas, "name": "nas"},
            "stream": {"id": app, "name": "app"},
            "alerts": 4,
            "needed": 1,
            "quietened": 3,
            "cleared": 0,
            "fixed": 0,
            "reading": "suggested_digest",
            "pin": None,
            "origin": None,
        }
    ]


async def test_the_scorecard_reads_no_further_back_than_history_is_kept(
    signed_in: AsyncClient, engine: AsyncEngine
) -> None:
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_resolved_days": 14})
    body = await read(signed_in, "/api/tuning/scorecard", days=90)
    assert (body["days"], body["kept_days"], len(body["weeks"])) == (90, 14, 2)


@pytest.mark.parametrize("days", ["0", "14", "thirty", ""])
async def test_the_scorecard_takes_only_its_three_periods(
    signed_in: AsyncClient, days: str
) -> None:
    r = await signed_in.get("/api/tuning/scorecard", params={"days": days})
    assert r.status_code == 422
    assert r.json()["detail"] == "days must be 7, 30 or 90."


async def test_the_scorecard_needs_a_session(client: AsyncClient) -> None:
    assert (await client.get("/api/tuning/scorecard")).status_code == 401


async def test_the_ledger_of_a_hub_nothing_was_changed_on(signed_in: AsyncClient) -> None:
    assert await read(signed_in, "/api/tuning/ledger") == {"entries": [], "total": 0}


async def test_the_ledger_lists_each_change_with_who_made_it_and_what_it_did(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    nas = await seed.source("nas")
    app = await seed.stream(nas, "app")
    await seed.insert(
        schema.ignore_rules,
        kind="regex",
        stream_id=app,
        value="cache (hit|miss)",
        created_ms=now - 2 * DAY,
        matches=40,
        last_matched_ms=now - H,
    )
    await seed.insert(
        schema.facts,
        text="Backups run nightly.",
        created_ms=now - DAY,
        origin="suggestion",
        counted_from_ms=now,
        uses=3,
    )
    body = await read(signed_in, "/api/tuning/ledger")
    assert body == {
        "entries": [
            {
                "kind": "fact",
                "at_ms": now - DAY,
                "by": "accepted",
                "source": None,
                "stream": None,
                "what": {"text": "Backups run nightly."},
                "since": {"uses": 3, "last_used_ms": None},
            },
            {
                "kind": "rule",
                "at_ms": now - 2 * DAY,
                "by": "owner",
                "source": {"id": nas, "name": "nas"},
                "stream": {"id": app, "name": "app"},
                "what": {"rule": "regex", "value": "cache (hit|miss)", "note": None},
                "since": {"matches": 40, "last_matched_ms": now - H},
            },
        ],
        "total": 2,
    }
    page = await read(signed_in, "/api/tuning/ledger", offset=1, limit=1)
    assert ([e["kind"] for e in page["entries"]], page["total"]) == (["rule"], 2)


@pytest.mark.parametrize(
    "params", [{"offset": "-1"}, {"offset": "x"}, {"limit": "0"}, {"limit": "51"}, {"limit": ""}]
)
async def test_the_ledger_takes_only_a_page_it_can_give(
    signed_in: AsyncClient, params: dict[str, str]
) -> None:
    r = await signed_in.get("/api/tuning/ledger", params=params)
    assert r.status_code == 422


async def test_the_ledger_needs_a_session(client: AsyncClient) -> None:
    assert (await client.get("/api/tuning/ledger")).status_code == 401
