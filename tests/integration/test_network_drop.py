"""Several hosts lost in one pass, from the pass that lost them to the drop settling: one story,
one alert, no maintenance made of the restarts it caused, and whatever stays broken still told."""

import itertools
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from fakes.docker import FakeContainer, FakeDocker, client_for, docker_ts
from panoptes.db import schema
from panoptes.digest.content import digest_input
from panoptes.notify.alerts import plan_alerts
from panoptes.pipeline import runner
from panoptes.pipeline.runner import run_once
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.sources.local import close_sources
from panoptes.store import drops
from panoptes.store.notify import set_notification_settings
from panoptes.store.stories import list_stories, read_story
from panoptes.store.triage import Verdict, write_verdict
from panoptes.triage.severity import Severity
from seed import MIN, H, Seed

_ids = itertools.count(1)


@dataclass
class Network:
    """The hub's own host and three others, read by real passes over fake Dockers."""

    engine: AsyncEngine
    t: int
    hosts: dict[str, FakeDocker] = field(default_factory=dict)
    ids: dict[str, int] = field(default_factory=dict)
    sources: dict[int, Source] = field(default_factory=dict)
    boxes: dict[str, FakeContainer] = field(default_factory=dict)
    alerting: bool = True

    async def start(self) -> None:
        seed = Seed(self.engine, self.t)
        for name in ("hub", "nas", "attic", "shed"):
            docker = FakeDocker()
            kind = "docker_local" if name == "hub" else "docker_agent"
            source_id = await seed.source(name, kind=kind)
            self.hosts[name], self.ids[name] = docker, source_id
            self.sources[source_id] = DockerSource(client_for(docker))
            for app in ("tunnel", "radio", "web"):
                self.boxes[f"{name}/{app}"] = docker.add(
                    FakeContainer(id=f"{next(_ids):012x}" + "0" * 52, name=app)
                )
        async with self.engine.begin() as conn:
            await set_notification_settings(conn, {"digest_timezone": "UTC"})
        await self.at(0)

    def log(self, where: str, minute: float, text: str) -> None:
        at_ns = int(self.t + minute * MIN) * 1_000_000
        self.boxes[where].lines.append((at_ns, False, text.encode()))

    def lose(self, *names: str) -> None:
        for name in names:
            self.hosts[name].fail_status = 503

    def find(self, *names: str) -> None:
        for name in names:
            self.hosts[name].fail_status = None

    async def at(self, minute: float, *, alert: bool = True) -> None:
        """A pass, in which triage makes an alert of whatever is new when `alert` is set."""
        self.alerting = alert
        now = int(self.t + minute * MIN)
        await run_once(self.engine, self.sources, now_ms=now, box=BOX)

    async def judge(self, now: int) -> None:
        i = schema.issues.c
        async with self.engine.begin() as conn:
            rows = await conn.execute(sa.select(i.id, i.status).where(i.severity.is_(None)))
            for row in list(rows):
                await write_verdict(
                    conn,
                    row.id,
                    row.status,
                    Verdict(
                        severity=Severity.ALERT,
                        model_severity=Severity.ALERT,
                        summary="It lost its connection.",
                        cause="",
                        next_step="",
                        by="model",
                        note=None,
                        model="example-model",
                        base=Severity.ALERT,
                        topic=None,
                    ),
                    reason="new",
                    baseline=False,
                    now_ms=now,
                )

    async def rows(self, table: sa.Table) -> list[Any]:
        async with self.engine.connect() as conn:
            return list(await conn.execute(sa.select(table).order_by(table.c[0])))

    async def alerts(self) -> list[Any]:
        return [n for n in await self.rows(schema.notifications) if n.kind == "alert"]

    async def titles(self) -> list[str]:
        async with self.engine.connect() as conn:
            now = self.t + 30 * MIN
            return [s.title for s in await list_stories(conn, now_ms=now)]

    def clock(self, minute: float) -> str:
        return datetime.fromtimestamp((self.t + minute * MIN) / 1000, UTC).strftime("%H:%M")


@pytest.fixture
async def network(engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Network]:
    # The Docker source holds back lines stamped ahead of the wall clock.
    now = time.time_ns() // 1_000_000 - 3 * H
    found = Network(engine, now - now % H)

    async def judged(engine: AsyncEngine, now_ms: int, **quiet: Any) -> Any:
        if found.alerting:
            await found.judge(now_ms)
        return await plan_alerts(engine, now_ms, **quiet)

    monkeypatch.setattr(runner, "plan_alerts", judged)
    await found.start()
    yield found
    await close_sources(found.sources)


async def the_evening(n: Network) -> None:
    """Three hosts lost at minute 5, two back at 7 and the last at 9."""
    n.lose("nas", "attic", "shed")
    n.log("hub/tunnel", 5.1, "ERROR connection to the edge timed out")
    await n.at(5)
    n.log("hub/radio", 5.6, "ERROR adapter disconnected")
    await n.at(6)
    n.log("nas/tunnel", 5.2, "ERROR stream to the peer lost")
    n.log("attic/web", 5.3, "ERROR network unreachable")
    n.find("nas", "attic")
    await n.at(7)
    n.log("shed/web", 5.4, "ERROR upstream gone")
    n.find("shed")
    await n.at(9)


async def test_the_evening_is_one_story_and_one_alert(network: Network) -> None:
    n = network
    await the_evening(n)
    title = f"Three hosts dropped off the network at {n.clock(5)}"
    assert await n.titles() == [title]
    [alert] = await n.alerts()
    assert alert.title == title
    said = alert.message["sections"][0]
    assert said["untrusted"] is True
    assert said["text"].startswith("hub lost sight of nas, attic and shed at once. ")
    assert (
        "nas and attic were back within 2 minutes and shed was back within 4 minutes."
        in (said["text"])
    )
    # Nothing is seen again, so its settling says nothing more.
    for minute in (10, 12, 14.5, 16):
        await n.at(minute)
    assert len(await n.alerts()) == 1
    assert await n.rows(schema.alert_queue) == []
    [drop] = await n.rows(schema.network_drops)
    assert drop.settled_ms is not None
    assert drop.end_ms == n.t + 9 * MIN


async def test_no_alert_goes_out_while_the_hosts_are_away(network: Network) -> None:
    n = network
    n.lose("nas", "attic")
    n.log("hub/tunnel", 5.1, "ERROR connection to the edge timed out")
    await n.at(5)
    await n.at(6)
    assert await n.alerts() == []
    assert len(await n.rows(schema.alert_queue)) == 1


async def test_what_stays_broken_alerts_once_the_drop_settles(network: Network) -> None:
    n = network
    await the_evening(n)
    for minute in (10, 11, 12, 13, 14, 15):
        n.log("hub/radio", minute - 0.5, "ERROR adapter disconnected")
        await n.at(minute)
    first, second = await n.alerts()
    assert "dropped off the network" in first.title
    ni = await n.rows(schema.notification_issues)
    [radio] = [i.id for i in await n.rows(schema.issues) if "adapter" in i.title]
    assert [r.issue_id for r in ni if r.notification_id == second.id] == [radio]


async def test_a_drop_that_alerts_nobody_sends_nothing_and_is_in_the_digest(
    network: Network,
) -> None:
    n = network
    n.lose("nas", "attic")
    n.log("hub/tunnel", 5.1, "ERROR connection to the edge timed out")
    await n.at(5, alert=False)
    n.find("nas", "attic")
    await n.at(6, alert=False)
    await n.at(12, alert=False)
    assert await n.alerts() == []
    async with n.engine.connect() as conn:
        content = await digest_input(conn, start_ms=n.t, end_ms=n.t + H)
    assert [(d.title, d.began) for d in content.drops] == [
        (f"Two hosts dropped off the network at {n.clock(5)}", 1)
    ]


async def test_hosts_still_away_are_told_after_the_owners_patience(network: Network) -> None:
    n = network
    n.lose("nas", "attic")
    for minute in range(5, 15):
        await n.at(minute)
    assert await n.alerts() == []
    await n.at(15)
    [alert] = await n.alerts()
    assert "nas and attic are still away." in alert.message["sections"][0]["text"]
    # Their own "cannot be reached" is told by it, and nothing holds past the hour.
    for minute in (30, 50, 66, 67):
        await n.at(minute)
    assert len(await n.alerts()) == 1
    [drop] = await n.rows(schema.network_drops)
    assert (drop.end_ms, drop.settled_ms is not None) == (None, True)


async def test_restarts_in_the_drop_are_no_maintenance_and_an_update_is(network: Network) -> None:
    n = network
    n.lose("nas", "attic")
    await n.at(5)
    n.boxes["hub/radio"].started_at = docker_ts(int(n.t + 6 * MIN) * 1_000_000)
    n.find("nas", "attic")
    await n.at(7)
    assert await n.rows(schema.maintenance_windows) == []
    n.hosts["hub"].server_version = "99.0.0"
    await n.at(8)
    assert [e.kind for e in await n.rows(schema.maintenance_events)] == ["docker_upgraded"]


async def test_a_host_back_with_every_container_new_is_said_to_have_restarted(
    network: Network,
) -> None:
    n = network
    n.lose("nas", "attic")
    await n.at(5)
    for app in ("tunnel", "radio", "web"):
        n.boxes[f"nas/{app}"].started_at = docker_ts(int(n.t + 6 * MIN) * 1_000_000)
    n.find("nas", "attic")
    await n.at(8)
    hosts = {h.source_id: h.restarted for h in await n.rows(schema.network_drop_hosts)}
    assert hosts == {n.ids["nas"]: True, n.ids["attic"]: False}


async def test_hosts_lost_in_different_passes_are_no_drop(network: Network) -> None:
    n = network
    n.lose("nas")
    await n.at(5)
    n.lose("attic")
    await n.at(6)
    assert await n.rows(schema.network_drops) == []


async def test_a_host_the_others_depend_on_is_no_drop(network: Network) -> None:
    n = network
    await Seed(n.engine, n.t).put(
        schema.dependencies,
        source_id=n.ids["attic"],
        on_source_id=n.ids["nas"],
        origin="owner",
        created_ms=n.t,
    )
    n.lose("nas", "attic")
    await n.at(5)
    assert await n.rows(schema.network_drops) == []


async def test_a_second_drop_before_the_first_settles_extends_it(network: Network) -> None:
    n = network
    await the_evening(n)
    n.lose("nas", "attic")
    await n.at(11)
    [drop] = await n.rows(schema.network_drops)
    assert drop.end_ms is None
    n.find("nas", "attic")
    await n.at(12)
    [drop] = await n.rows(schema.network_drops)
    assert drop.end_ms == n.t + 12 * MIN
    assert len(await n.alerts()) == 1
    # One after it has settled is another.
    await n.at(18)
    n.lose("nas", "attic")
    await n.at(20)
    assert len(await n.rows(schema.network_drops)) == 2


async def test_a_pass_cut_short_leaves_the_drop_to_the_next(network: Network) -> None:
    n = network
    n.lose("nas", "attic")
    await n.at(5)
    async with n.engine.begin() as conn:
        await conn.execute(sa.delete(schema.stories))
    assert await n.rows(schema.network_drops) == []
    await n.at(6)
    [drop] = await n.rows(schema.network_drops)
    assert drop.start_ms == n.t + 5 * MIN


async def test_a_host_turned_off_is_not_waited_for(network: Network) -> None:
    n = network
    n.lose("nas", "attic")
    await n.at(5)
    n.find("nas")
    await n.at(6)
    from panoptes.store.pipeline import set_source_enabled

    async with n.engine.begin() as conn:
        await set_source_enabled(conn, n.ids["attic"], False, n.t + 7 * MIN)
    n.sources.pop(n.ids["attic"])
    await n.at(8)
    [drop] = await n.rows(schema.network_drops)
    assert drop.end_ms == n.t + 7 * MIN


async def test_it_takes_its_issues_from_a_story_they_had_formed(network: Network) -> None:
    n = network
    seed = Seed(n.engine, n.t)
    streams = {s.name: s.id for s in await n.rows(schema.streams) if s.source_id == n.ids["hub"]}
    at = int(n.t + 4.5 * MIN)
    kept = {"onset_ms": at, "episode_started_ms": at, "first_seen_ms": at, "status": "open"}
    ids = [
        await seed.issue(n.ids["hub"], streams[name], f"ERROR {name}", last_seen_ms=at, **kept)
        for name in ("tunnel", "radio")
    ]
    crash = await seed.issue(
        n.ids["hub"], streams["web"], "ERROR crash", last_seen_ms=at, hard_rule=True, **kept
    )
    story = await seed.insert(schema.stories, began_ms=at, created_ms=at)
    for issue in ids:
        await seed.put(
            schema.story_members, story_id=story, issue_id=issue, onset_ms=at, joined_by="together"
        )
    n.lose("nas", "attic")
    await n.at(5, alert=False)
    [drop] = await n.rows(schema.network_drops)
    async with n.engine.connect() as conn:
        view = await read_story(conn, drop.story_id, now_ms=n.t + 6 * MIN)
    assert view is not None
    assert {m.issue_id for m in view.members} == set(ids)
    assert crash not in {m.issue_id for m in view.members}
    assert (view.cause_issue_id, view.link, view.evidence) == (None, "related", None)
    assert view.drop is not None and view.drop[-1].startswith("Look first at what they share")


async def test_nothing_is_held_for_good(network: Network) -> None:
    n = network
    n.lose("nas", "attic")
    n.log("hub/tunnel", 5.1, "ERROR connection to the edge timed out")
    await n.at(5)
    async with n.engine.connect() as conn:
        assert len(list(await conn.scalars(drops.holding(n.t + 6 * MIN)))) == 1
        assert list(await conn.scalars(drops.holding(n.t + 5 * MIN + H + 10 * MIN))) == []


async def test_a_host_lost_again_after_the_message_said_it_was_back_alerts(
    network: Network,
) -> None:
    n = network
    await the_evening(n)
    [told] = await n.alerts()
    assert "still away" not in told.message["sections"][0]["text"]
    n.lose("nas")
    for minute in (11, 22, 40, 66, 67):
        await n.at(minute)
    _, again = await n.alerts()
    [away] = [i.id for i in await n.rows(schema.issues) if i.key == drops.UNREACHABLE_KEY]
    ni = await n.rows(schema.notification_issues)
    assert [r.issue_id for r in ni if r.notification_id == again.id] == [away]


# --- read every five minutes, as a hub is by default ---------------------------------------------


async def test_what_was_logged_before_the_pass_that_lost_them_is_of_the_drop(
    network: Network,
) -> None:
    n = network
    n.log("hub/tunnel", 0.5, "ERROR connection to the edge timed out")
    n.lose("nas", "attic")
    await n.at(5)
    assert await n.alerts() == []
    n.find("nas", "attic")
    await n.at(10)
    [alert] = await n.alerts()
    assert "dropped off the network" in alert.title


async def test_a_last_error_as_the_network_returns_is_not_still_going(network: Network) -> None:
    n = network
    n.lose("nas", "attic")
    n.log("hub/radio", 4, "ERROR adapter disconnected")
    await n.at(5)
    n.find("nas", "attic")
    await n.at(10)
    n.log("hub/radio", 10.4, "ERROR adapter disconnected")
    await n.at(15)
    await n.at(20)
    assert len(await n.alerts()) == 1
    assert await n.rows(schema.alert_queue) == []


async def test_what_the_message_never_named_alerts_when_the_drop_settles(network: Network) -> None:
    n = network
    n.lose("nas", "attic")
    for minute in (5, 10, 15):
        await n.at(minute)
    [told] = await n.alerts()
    n.log("nas/web", 8, "ERROR filesystem remounted read-only")
    n.find("nas", "attic")
    await n.at(20)
    assert len(await n.alerts()) == 1
    await n.at(25)
    _, untold = await n.alerts()
    [disk] = [i.id for i in await n.rows(schema.issues) if "filesystem" in i.title]
    ni = await n.rows(schema.notification_issues)
    assert [r.issue_id for r in ni if r.notification_id == untold.id] == [disk]
    assert disk not in [r.issue_id for r in ni if r.notification_id == told.id]


async def test_containers_started_before_the_pass_that_lost_the_host_are_the_drops(
    network: Network,
) -> None:
    n = network
    n.lose("nas", "attic")
    await n.at(5)
    for app in ("tunnel", "radio", "web"):
        n.boxes[f"nas/{app}"].started_at = docker_ts(int(n.t + 3 * MIN) * 1_000_000)
    n.find("nas", "attic")
    await n.at(10)
    assert await n.rows(schema.maintenance_windows) == []
    hosts = {h.source_id: h.restarted for h in await n.rows(schema.network_drop_hosts)}
    assert hosts[n.ids["nas"]] is True


async def test_told_only_as_it_settles_it_says_what_is_still_going(network: Network) -> None:
    n = network
    async with n.engine.begin() as conn:
        await set_notification_settings(conn, {"alerts_per_hour": 1})
    spent = await Seed(n.engine, n.t).notification("alert", int(n.t - 48 * MIN))
    n.log("hub/tunnel", 4, "ERROR connection to the edge timed out")
    n.log("hub/radio", 4, "ERROR adapter disconnected")
    n.lose("nas", "attic")
    await n.at(5)
    n.find("nas", "attic")
    await n.at(10)
    assert [a.id for a in await n.alerts()] == [spent]
    n.log("hub/tunnel", 14, "ERROR connection to the edge timed out")
    await n.at(15)
    _, alert = await n.alerts()
    groups = {label: len(items) for label, items in alert.message["items"]}
    assert groups == {"Still going:": 1, "What it set off that would have alerted:": 1}
    assert "alerts as usual" not in alert.message["sections"][1]["text"]
    assert await n.rows(schema.alert_queue) == []


async def test_quiet_hours_hold_what_a_drop_set_off(network: Network) -> None:
    n = network
    n.log("hub/tunnel", 4, "ERROR connection to the edge timed out")
    n.lose("nas", "attic")
    await n.at(5)
    seed = Seed(n.engine, n.t)
    quiet = await seed.insert(
        schema.quiet_hours,
        source_id=n.ids["hub"],
        start_minute=0,
        minutes=600,
        weekdays=127,
        origin="owner",
        created_ms=n.t,
    )
    [tunnel] = await n.rows(schema.issues)
    await seed.update(schema.issues, tunnel.id, quiet_hours_id=quiet, quiet_until_ms=n.t + 2 * H)
    n.find("nas", "attic")
    for minute in (10, 15, 20):
        await n.at(minute)
    assert await n.alerts() == []


async def test_a_host_removed_leaves_no_drop_holding(network: Network) -> None:
    n = network
    n.log("hub/tunnel", 4, "ERROR connection to the edge timed out")
    n.lose("nas", "attic")
    await n.at(5)
    n.sources.pop(n.ids["attic"])
    async with n.engine.begin() as conn:
        await conn.execute(sa.delete(schema.sources).where(schema.sources.c.id == n.ids["attic"]))
    n.find("nas")
    await n.at(10)
    await n.at(15)
    [alert] = await n.alerts()
    assert "dropped off" not in alert.title


async def test_the_hubs_own_docker_is_never_off_the_network(network: Network) -> None:
    n = network
    n.lose("hub", "nas")
    await n.at(5)
    assert await n.rows(schema.network_drops) == []
