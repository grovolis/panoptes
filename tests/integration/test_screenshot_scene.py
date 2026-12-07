"""The made-up hub the documentation's screenshots are taken from tells the story of the
reference pages of the redesign of 4 December 2026, since removed, and shows what the pictures
need."""

from collections.abc import AsyncIterator

import pyotp
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, csrf_headers
from panoptes.api.app import create_app
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from scene import PASSWORD, TOTP_SECRET, USERNAME, Scene, build_scene
from scene_logs import scene_sources
from seed import DAY, MIN, H

NOW = 1_796_338_020_000  # Thursday 3 December 2026 at 22:47, in London and in UTC
MIDNIGHT = NOW - 22 * H - 47 * MIN


@pytest.fixture
async def scene_client(
    settings: Settings, engine: AsyncEngine, box: SecretBox
) -> AsyncIterator[tuple[AsyncClient, Scene]]:
    scene = await build_scene(engine, box, NOW)
    clock = Clock(NOW)
    app = create_app(settings, engine, box=box, clock=clock, sources=scene_sources(scene, NOW))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        body = {
            "username": USERNAME,
            "password": PASSWORD,
            "code": pyotp.TOTP(TOTP_SECRET).at(NOW // 1000),
        }
        signed = await client.post(
            "/api/auth/sign-in", json=body, headers=await csrf_headers(client)
        )
        assert signed.status_code == 200, signed.text
        yield client, scene


async def test_the_overview_has_five_hosts_on_two_networks_and_one_need(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, _ = scene_client
    dashboard = (await client.get("/api/dashboard")).json()
    assert [(s["name"], s["network"]) for s in dashboard["sources"]] == [
        ("db-1", "Office"),
        ("web-1", "Office"),
        ("Home Assistant", "Office"),
        ("build-1", "Warehouse"),
        ("files-1", "Warehouse"),
    ]
    assert dashboard["verdict"]["needs"] == 1
    # Postgres's warning, which the model named "Disk nearly full".
    assert [(n["title"], n["topic"], n["source"]["name"]) for n in dashboard["needs"]] == [
        ("WARNING: disk usage on /var/lib/postgresql at <n>", "Disk nearly full", "db-1")
    ]
    assert dashboard["model"]["state"] == "on"


async def test_no_host_is_out_of_reach_now(scene_client: tuple[AsyncClient, Scene]) -> None:
    client, scene = scene_client
    dashboard = (await client.get("/api/dashboard")).json()
    assert {s["name"]: s["state"] for s in dashboard["sources"]} == {
        "db-1": "attention",
        "web-1": "healthy",
        "Home Assistant": "healthy",
        "build-1": "healthy",
        "files-1": "healthy",
    }
    # Monday's forty minutes on build-1 are over, and were alerted.
    outage = (await client.get(f"/api/issues/{scene.issues['outage']}")).json()
    assert outage["status"] == "resolved"
    assert outage["alert_sent_ms"] is not None


async def test_the_hosts_week_of_reach_holds_build_1s_monday_outage_and_the_maintenance(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    week = MIDNIGHT - 6 * 24 * H
    body = (await client.get("/api/sources/reach", params={"from_ms": week})).json()
    hosts = {h["source_id"]: h for h in body["hosts"]}
    monday = MIDNIGHT - 3 * 24 * H
    assert hosts[scene.sources["build-1"]]["outages"] == [
        {"start_ms": monday + 9 * H + 20 * MIN, "end_ms": monday + 10 * H}
    ]
    assert all(
        hosts[scene.sources[name]]["outages"] == []
        for name in ("db-1", "web-1", "Home Assistant", "files-1")
    )
    sunday = MIDNIGHT - 4 * 24 * H
    assert hosts[scene.sources["db-1"]]["maintenance"] == [
        {"start_ms": sunday + 3 * H, "end_ms": sunday + 4 * H}
    ]
    assert hosts[scene.sources["Home Assistant"]]["maintenance"] == [
        {"start_ms": MIDNIGHT + 12 * H + 8 * MIN, "end_ms": MIDNIGHT + 12 * H + 26 * MIN}
    ]


async def test_handled_today_holds_the_certificate_alert_and_two_windows(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    body = (await client.get("/api/handled")).json()
    alerted = [
        ([i["id"] for i in a["issues"]], [i["status"] for i in a["issues"]]) for a in body["alerts"]
    ]
    assert alerted == [([scene.issues["disk"]], ["open"]), ([scene.issues["cert"]], ["resolved"])]
    assert [w["id"] for w in body["windows"]] == [
        scene.windows["ha-update"],
        scene.windows["runner"],
    ]


async def test_the_hosts_show_what_is_silent_gone_and_updated(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, _ = scene_client
    dashboard = (await client.get("/api/dashboard")).json()
    streams = {
        f"{source['name']}/{stream['name']}": stream
        for source in dashboard["sources"]
        for stream in source["streams"]
    }
    assert len(streams) == 27
    assert streams["db-1/wal-archiver"]["state"] == "silent"
    assert streams["db-1/pgadmin"]["state"] == "gone"
    assert streams["db-1/postgres"]["state"] == "attention"
    # The lines an hour of the reference's hosts page, as the hub works them out.
    assert streams["db-1/postgres"]["events_per_hour"] == 1480
    assert streams["Home Assistant/core"]["events_per_hour"] == 150
    assert "core updated from 2026.11.0 to 2026.12.0" in [a["text"] for a in dashboard["activity"]]


async def test_the_disk_issue_needs_the_owner_and_was_alerted(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    needs = (await client.get("/api/issues", params={"bucket": "needs"})).json()["issues"]
    assert [issue["id"] for issue in needs] == [scene.issues["disk"]]
    detail = (await client.get(f"/api/issues/{scene.issues['disk']}")).json()
    assert detail["kind"] == "log" and detail["topic"] == "Disk nearly full"
    assert detail["stream"]["name"] == "postgres"
    assert detail["first_seen_ms"] == NOW - 3 * H - 37 * MIN
    assert detail["alert_sent_ms"] == NOW - 7 * MIN
    assert detail["assessment"]["action"] == "fix"
    assert detail["agent_details"]
    assert detail["samples"]


async def test_every_group_of_the_issues_page_has_the_issues_of_the_story(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    told = {
        "needs": ["disk"],
        "live": ["backup", "billing", "bt"],
        "wait": ["lag", "slow", "export"],
        "stopped": ["renew", "refused", "paused", "missed", "cache", "logins"],
        "aside": ["gc", "job", "silent"],
    }
    for bucket, names in told.items():
        body = (await client.get("/api/issues", params={"bucket": bucket, "limit": 200})).json()
        assert body["issues"], bucket
        for name in names:
            issue = (await client.get(f"/api/issues/{scene.issues[name]}")).json()
            assert issue["bucket"] == bucket, name
    totals = body["totals"]
    assert totals["buckets"] == {"needs": 1, "live": 3, "wait": 45, "stopped": 6, "aside": 228}
    assert totals["suggestions"] >= 3
    # Each is one row: nothing in the story shares a topic or a pattern across hosts.
    assert body["folds"] == []


async def test_the_issues_page_has_one_problem_of_two_patterns(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, _ = scene_client
    body = (
        await client.get("/api/issues/problems", params={"tab": "ongoing", "limit": 200})
    ).json()
    # The 48 issues that go on are 47 problems: two on web-1's app share a topic.
    assert body["tabs"] == {"needs": 1, "ongoing": 47, "quiet": 6, "aside": 228, "resolved": 172}
    [shared] = [problem for problem in body["problems"] if problem["members"] > 1]
    assert shared["lead"]["topic"] == "Requests retried after timeouts"
    assert (shared["lead"]["source"]["name"], shared["lead"]["stream"]["name"]) == ("web-1", "app")
    # The most seen first.
    assert [pattern["title"] for pattern in shared["patterns"]] == [
        "job queue: timed out after <n> s, will try again",
        "request router: retry <n> of <n> after <n> s",
    ]
    assert len(shared["ids"]) == 2


async def test_the_rule_alone_tells_the_two_stories_of_the_reference(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    names = {issue_id: name for name, issue_id in scene.issues.items()}
    stories = (await client.get("/api/stories")).json()["stories"]
    told = [
        (s["group"], [(names.get(m["issue_id"]), m["joined_by"]) for m in s["members"]])
        for s in stories
    ]
    # The backup, the disk and the late replication lag on db-1 tonight, and the three on web-1
    # on Tuesday that name db-1; no other issues, of the 42 that can wait or any other, began
    # together.
    assert told == [
        ("needs", [("disk", "together"), ("backup", "together"), ("lag", "late")]),
        ("stopped", [("refused", "together"), ("paused", "together"), ("missed", "together")]),
    ]
    tonight, tuesday = stories
    assert tonight["title"] == "Tonight's backup is filling the disk on db-1"
    assert tonight["hub_title"] == "3 issues began together on db-1"
    assert tonight["cause"].startswith("The backup is writing a second full copy")
    assert tonight["rule"] == {
        "together": 2,
        "together_ids": [scene.issues["disk"], scene.issues["backup"]],
        "within_ms": 0,
        "began_ms": MIDNIGHT + 19 * H + 10 * MIN,
        "hosts": ["db-1"],
        "named": None,
        "late": [
            {
                "issue_id": scene.issues["lag"],
                "title": "Replication lag over 30 seconds",
                "after_ms": 55 * MIN,
            }
        ],
    }
    assert tuesday["title"] == "Three services lost the database for two minutes"
    assert tuesday["hub_title"] == "3 issues began together on web-1"
    assert (tuesday["rule"]["together"], tuesday["rule"]["named"]) == (3, "db-1")
    disk = (await client.get(f"/api/issues/{scene.issues['disk']}")).json()
    assert disk["story"] == {"id": tonight["id"], "shown": 3, "title": tonight["title"]}
    # Nor any set aside: there are no stories but these two.
    assert (await client.get("/api/stories/3")).status_code == 404


async def test_the_issues_page_reads_its_groups_in_the_order_of_its_reference(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    names = {issue_id: name for name, issue_id in scene.issues.items()}
    first = {
        "needs": ["disk"],
        "live": ["backup", "billing", "bt"],
        # The named issues come before the 42 others that can wait, as the reference tells them.
        "wait": ["lag", "slow", "export"],
        "stopped": ["renew", "cache", "missed", "paused", "refused", "logins"],
    }
    for bucket, told in first.items():
        body = (
            await client.get("/api/issues", params={"bucket": bucket, "limit": len(told)})
        ).json()
        assert [names.get(i["id"]) for i in body["issues"]] == told, bucket
    # Set aside holds the patterns the page offers to add ignore rules for together.
    assert body["totals"]["suggested_ignores"] == 72


async def test_a_named_issue_has_its_type_its_name_and_its_lines(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    export = (await client.get(f"/api/issues/{scene.issues['export']}")).json()
    assert (export["kind"], export["level"]) == ("log", 40)
    assert export["topic"] == "Invoice export gave up after three tries"
    assert export["title"] == "job invoice_export failed: retries exhausted (<n> of <n>)"
    assert export["assessment"]["summary"].startswith("The invoice export job failed three times")
    assert [sample["text"] for sample in export["samples"]] == [
        "job invoice_export failed: connection reset by peer",
        "job invoice_export failed: retries exhausted (3 of 3)",
    ]
    # Twice in the hour from 16:00 and once in the next, three tries each.
    assert [hour["count"] for hour in export["hours"]][-7:-5] == [6, 3]
    cert = (await client.get(f"/api/issues/{scene.issues['cert']}")).json()
    assert cert["status"] == "resolved"
    assert cert["alert_sent_ms"] == MIDNIGHT + 9 * H + 40 * MIN


async def test_the_maintenance_windows_of_today_list_their_issues(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    windows = (await client.get("/api/maintenance")).json()["windows"]
    assert [(w["id"], w["words"], w["began"], w["stopped"], w["still"]) for w in windows] == [
        (
            scene.windows["ha-update"],
            "Home Assistant Core updated 2026.11.0 → 2026.12.0",
            123,
            123,
            0,
        ),
        (scene.windows["runner"], "runner-2 recreated on build-1", 24, 24, 0),
    ]
    for window in windows:
        assert window["settled"]
        linked = await client.get("/api/issues", params={"maintenance": window["id"], "limit": 200})
        issues = linked.json()["issues"]
        assert len(issues) == window["began"]
        assert {issue["status"] for issue in issues} == {"resolved"}
        assert {issue["maintenance"]["id"] for issue in issues} == {window["id"]}


async def test_the_day_has_the_figures_of_the_reference(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, _ = scene_client
    # As the page asks, with its own midnight.
    found = await client.get("/api/dashboard", params={"day_start_ms": MIDNIGHT})
    pipeline = found.json()["pipeline"]
    assert pipeline["patterns"] == 1_374
    assert pipeline["digest_items"] == 125
    assert pipeline["alerts"] == 2
    # The reference's 436 and 14 cents are those of the 24 hours its strip draws, which begin
    # an hour before midnight.
    assert pipeline["triaged"] == 433
    assert pipeline["model_cost_usd"] == "0.139037"
    lanes = (await client.get("/api/sources/lanes", params={"hours": 24})).json()
    read = [sum(lane["events"][hour] for lane in lanes["lanes"]) for hour in range(24)]
    # The strip's first hours and its two bursts, at 02:00 and 12:00.
    assert read[:4] == [1_700, 1_480, 1_350, 2_900]
    assert read[13] == 8_200
    assert pipeline["events_read"] == sum(read[1:])
    # Today's funnel narrows at every stage: most of what was worth a look matched a rule or
    # was known, and a few lines of each pattern that was sent are what was new.
    worth = pipeline["candidates"]
    fell = pipeline["ignored_events"] + pipeline["known_events"]
    assert pipeline["ignored_events"] > pipeline["known_events"] > 0
    assert worth - fell == 3 * pipeline["triaged"]
    assert pipeline["events_read"] > worth > worth - fell > pipeline["triaged"]


async def test_the_owner_last_looked_yesterday_evening(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, _ = scene_client
    looked = await client.post("/api/issues/looked", headers=await csrf_headers(client))
    # Wednesday at 22:14, so that Today lists what has changed in a day.
    since = looked.json()["since_ms"]
    assert since == NOW - 24 * H - 33 * MIN
    changed = (await client.get("/api/changes", params={"since_ms": since})).json()
    assert {change["kind"] for change in changed["changes"]} >= {
        "issue_new",
        "issue_stopped",
        "issue_resolved",
        "service_updated",
    }


async def test_the_six_mornings_before_today_each_have_their_digest(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    eight = MIDNIGHT + 8 * H
    listed = (await client.get("/api/digests")).json()["digests"]
    # Wednesday's back to last Friday's, each for the day that ended at 08:00, and each sent.
    assert [d["period_end_ms"] for d in listed] == [eight - n * DAY for n in range(1, 7)]
    assert all(d["period_end_ms"] - d["period_start_ms"] == DAY for d in listed)
    assert [d["kind"] for d in listed] == ["summary", "list", *["summary"] * 4]
    assert {d["delivered"] for d in listed} == {"sent"}

    wednesday = (await client.get(f"/api/digests/{listed[0]['id']}")).json()
    assert wednesday["newer"] is None
    assert wednesday["older"] == {"id": listed[1]["id"], "period_end_ms": eight - 2 * DAY}
    assert all(wednesday["summary"][part] for part in ("broke", "still_broken", "can_wait"))
    assert wednesday["reason_sentence"] is None
    # Every item is an issue of the story, named and placed as the hub holds it.
    by_id = {issue_id: name for name, issue_id in scene.issues.items()}
    assert [(by_id[i["issue_id"]], i["category"]) for i in wednesday["items"]] == [
        ("cache", "new"),
        ("slow", "worse"),
        ("billing", "open"),
        ("bt", "open"),
    ]
    for item in wednesday["items"]:
        issue = (await client.get(f"/api/issues/{item['issue_id']}")).json()
        assert (item["title"], item["source"], item["stream"]) == (
            issue["title"],
            issue["source"]["name"],
            issue["stream"]["name"],
        )
    counted = {
        (host, stream): found
        for host, streams in wednesday["counts"].items()
        for stream, found in streams.items()
    }
    assert counted[("build-1", "runner-1")] == {"new": 1}
    assert counted[("db-1", "postgres")] == {"worse": 1}
    assert (wednesday["muted"], wednesday["ignored"], wednesday["learning"]) == (0, 2, 0)

    tuesday = (await client.get(f"/api/digests/{listed[1]['id']}")).json()
    assert tuesday["summary"] is None
    assert tuesday["reason_sentence"] == (
        "The model provider did not answer in time, so the digest was made as a list."
    )
    # Monday's out-of-memory restart alerted and was fixed within the day.
    assert [(by_id[i["issue_id"]], i["category"], i["severity"]) for i in tuesday["items"]][-1] == (
        "oom",
        "fixed",
        "alert",
    )


async def test_sign_in_leads_with_a_passkey_at_localhost(
    settings: Settings, engine: AsyncEngine, box: SecretBox
) -> None:
    await build_scene(engine, box, NOW)
    app = create_app(settings, engine, box=box, clock=Clock(NOW), sources={})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        state = (await client.get("/api/auth/state")).json()
    assert state["passkey"] is True


async def test_the_overview_draws_the_issues_of_its_reference(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    body = (await client.get("/api/timeline")).json()
    names = {issue_id: name for name, issue_id in scene.issues.items()}
    assert [names.get(issue["id"]) for issue in body["issues"]] == [
        "bt",
        "billing",
        "cert",
        "disk",
        "backup",
    ]
    assert body["first_hour_ms"] == MIDNIGHT - H


async def test_the_sidebar_counts_eleven_suggestions_each_of_which_can_be_accepted(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, _ = scene_client
    listed = (await client.get("/api/suggestions")).json()
    assert listed["open_total"] == 11
    assert (await client.get("/api/attention")).json()["suggestions"] == 11
    for suggestion in listed["open"]:
        accepted = await client.post(
            f"/api/suggestions/{suggestion['id']}/accept",
            json={"revision": suggestion["revision"]},
            headers=await csrf_headers(client),
        )
        assert accepted.status_code == 200, (suggestion["title"], accepted.text)


async def test_home_assistant_is_read_with_a_stored_token(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, _ = scene_client
    sources = {s["name"]: s for s in (await client.get("/api/sources")).json()["sources"]}
    assert sources["Home Assistant"]["token_set"] is True


async def test_the_hosts_page_reads_what_changed_on_each_host(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    told = {}
    for name, source_id in scene.sources.items():
        body = (await client.get(f"/api/sources/{source_id}/changes")).json()
        told[name] = [(c["stream"]["name"], c["kind"], c["first"]) for c in body["changes"]]
    assert told == {
        "db-1": [("exporter", "created", True), ("postgres", "image_changed", False)],
        "web-1": [("mailer", "created", True), ("app", "created", False)],
        "Home Assistant": [("core", "updated", False)],
        "build-1": [("runner-2", "created", False)],
        "files-1": [],
    }


async def test_the_logs_page_reads_each_stream_from_its_made_up_host(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    postgres = f"/api/streams/{scene.streams['db-1/postgres']}"
    hour = (await client.get(f"{postgres}/logs", params={"from_ms": NOW - H, "limit": 170})).json()
    # The last hour at the stream's lines an hour, and its newest lines up to its last at 22:46.
    assert 1_400 <= hour["matched"] <= 1_500
    assert len(hour["events"]) == 170 and hour["truncated"] is True
    newest = int(hour["events"][-1]["ts_ns"]) // 1_000_000
    assert NOW - 2 * MIN < newest <= NOW - MIN
    assert sum("connection authorized" in e["text"] for e in hour["events"]) >= 150
    # The same lines each time it is read.
    again = (await client.get(f"{postgres}/logs", params={"from_ms": NOW - H, "limit": 170})).json()
    assert again == hour
    # The disk issue's lines are the stream's own, as is the hourly warning before them.
    found: list[str] = []
    for start in (MIDNIGHT + 19 * H, MIDNIGHT + 20 * H, MIDNIGHT + 21 * H, MIDNIGHT + 22 * H):
        params: dict[str, str | int] = {"from_ms": start, "to_ms": start + H, "level": "warning"}
        warned = (await client.get(f"{postgres}/logs", params=params)).json()
        assert warned["truncated"] is False
        found += [e["text"][-3:] for e in warned["events"]]
    assert found == ["91%", "92%", "93%", "94%"]
    # Every stream that logs today can be read, Home Assistant's too.
    for place in ("db-1/backup", "web-1/app", "Home Assistant/core", "files-1/nextcloud"):
        r = await client.get(f"/api/streams/{scene.streams[place]}/logs")
        assert r.status_code == 200 and r.json()["events"], place


async def test_the_logs_page_tells_what_became_of_postgress_lines(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    postgres = f"/api/streams/{scene.streams['db-1/postgres']}"
    params: dict[str, int] = {"from_ms": NOW - H, "limit": 170, "sample": 1}
    hour = (await client.get(f"{postgres}/logs", params=params)).json()
    made = {p["text"]: p["made"] for p in hour["patterns"]}
    rules = {int(k): v["note"] for k, v in hour["rules"].items()}
    issues = {int(k): v for k, v in hour["issues"].items()}
    connections = made["connection authorized: user=app database=prod application_name=web"]
    assert connections["kind"] == "ignored" and rules[connections["rule"]] == "Routine connections"
    disk = made["WARNING: disk usage on /var/lib/postgresql at <n>"]
    assert disk == {"kind": "issue", "issue": scene.issues["disk"]}
    assert issues[scene.issues["disk"]] == {"name": "Disk nearly full", "level": 30, "needs": True}
    assert made["temporary file: path <str>, size <n>"] == {
        "kind": "harmless",
        "issue": scene.issues["temporary"],
    }
    assert made["automatic vacuum of table <str>: index scans: <n>"] == {"kind": "known"}
    assert made["checkpoint complete: wrote <n> buffers (<n>); write=<n> ms"] == {"kind": "known"}
    assert hour["fold"]["patterns"] == 5 and hour["fold"]["in_issue"] == 1
    # A sample of each pattern, the disk's warning at 22:38 among them.
    texts = [e["text"] for e in hour["events"]]
    assert "WARNING: disk usage on /var/lib/postgresql at 94%" in texts
    only = (await client.get(f"{postgres}/logs", params=params | {"only": 1})).json()
    assert {e["made"]["kind"] for e in only["events"]} == {"issue", "harmless"}
    # The day's slow queries are the issue's own pattern.
    afternoon: dict[str, str | int] = {
        "from_ms": MIDNIGHT + 15 * H,
        "to_ms": MIDNIGHT + 16 * H,
        "q": "duration:",
    }
    slow = (await client.get(f"{postgres}/logs", params=afternoon)).json()
    assert slow["events"]
    assert {e["made"].get("issue") for e in slow["events"]} == {scene.issues["slow"]}
    # The strip's hours since 19:00 hold the disk, which needs the owner; the slow queries'
    # afternoon is marked by its level, or by the worse of what can wait from then.
    caps = {
        (h["hour_ms"] - MIDNIGHT) // H: h["cap"]
        for h in (await client.get(f"{postgres}/hours")).json()["hours"]
        if h["hour_ms"] >= MIDNIGHT
    }
    assert [caps[h] for h in (19, 20, 21, 22)] == ["needs"] * 4
    assert caps[15] in ("warning", "error") and caps[18] is None


async def test_a_stream_draws_its_hours_of_volume(scene_client: tuple[AsyncClient, Scene]) -> None:
    client, scene = scene_client
    found = (await client.get(f"/api/streams/{scene.streams['db-1/backup']}/hours")).json()
    by_hour = {(h["hour_ms"] - MIDNIGHT) // H: h["events"] for h in found["hours"]}
    # Tonight's backup from 19:10 on, its first copy adding to the two hours from 19:00.
    assert by_hour[18] == 0 and by_hour[19] > 2_000 and by_hour[20] > 2_000


async def test_the_overviews_week_draws_what_was_alerted_in_it_from_fridays_midnight(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    hours = 6 * 24 + 23
    body = (await client.get(f"/api/timeline?hours={hours}")).json()
    names = {issue_id: name for name, issue_id in scene.issues.items()}
    assert body["first_hour_ms"] == MIDNIGHT - 6 * 24 * H
    assert {names.get(issue["id"]) for issue in body["issues"]} == {
        "bt",
        "billing",
        "cert",
        "disk",
        "backup",
        "oom",
        "outage",
    }
    # Every hour of the week was read and passes sent some of each to the model.
    assert all(sum(v["events"][i] for v in body["volume"]) > 0 for i in range(hours))
    assert sum(body["sent"]) > 0 and len(body["sent"]) == hours
    windows = (await client.get("/api/maintenance?hours=168")).json()["windows"]
    assert {w["id"] for w in windows} == set(scene.windows.values())


async def test_where_it_hurts_holds_the_month_of_the_named_issues(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    body = (await client.get(f"/api/issues/trouble?hours={29 * 24 + 23}")).json()
    found = {i["id"]: i for i in body["issues"]}
    assert found[scene.issues["disk"]]["bucket"] == "needs"
    # The patterns' troubles earlier in the month, each resolved since.
    for name, back in (("oom-earlier", 12), ("cache-earlier", 21), ("lag-earlier", 22)):
        seen = found[scene.issues[name]]["seen"]
        assert {29 - offset // 24 for offset in seen} >= {back}
    # Slow queries an hour longer each day they came back.
    slow = found[scene.issues["slow"]]["seen"]
    by_day: dict[int, int] = {}
    for offset in slow:
        by_day[29 - offset // 24] = by_day.get(29 - offset // 24, 0) + 1
    assert [by_day[d] for d in (5, 3, 2, 1)] == [1, 2, 3, 4]
    # Each window on every service its issues were on.
    assert {w["id"] for w in body["maintenance"]} == set(scene.windows.values())
    assert body["services"] == 26 and body["more"] == 0


async def test_db_1_has_the_three_routines_of_the_hosts_reference(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    from_ms = MIDNIGHT - 6 * 24 * H
    body = (
        await client.get(f"/api/sources/{scene.sources['db-1']}/routines?from_ms={from_ms}")
    ).json()
    told = {r["name"]: r for r in body["routines"]}
    assert list(told) == ["Backup", "WAL archive", "Vacuum"]
    backup, wal, vacuum = told.values()
    assert backup["schedule"] == {
        "period_minutes": 1440,
        "weekdays": 127,
        "phase_minute": 19 * 60 + 10,
        "tolerance_minutes": 10,
        "frame": "local",
        "learned_offset_minutes": None,
    }
    assert [r["state"] for r in backup["runs"]] == ["ok"] * 6 + ["running"]
    assert backup["runs"][-1]["start_ms"] == MIDNIGHT + 19 * H + 10 * MIN + 11_000
    assert wal["stream"]["name"] == "wal-archiver"
    friday = MIDNIGHT - 6 * 24 * H
    assert wal["last_run"]["start_ms"] == friday + 21 * H + 11_000
    assert {r["state"] for r in wal["runs"] if r["slot_ms"] > friday + 21 * H} == {"missed"}
    assert wal["runs"][-1]["slot_ms"] == MIDNIGHT + 22 * H
    assert [r["state"] for r in vacuum["runs"]] == ["ok"] * 7
    assert body["offered"] == []
    for name in ("web-1", "Home Assistant", "build-1", "files-1"):
        other = (await client.get(f"/api/sources/{scene.sources[name]}/routines")).json()
        assert other["routines"] == [] and other["offered"] == []
