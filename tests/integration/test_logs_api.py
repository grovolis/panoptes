from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, sign_in
from fakes.docker import FakeContainer, FakeDocker, client_for
from fakes.home_assistant import TOKEN, FakeHomeAssistant
from panoptes.api.app import create_app
from panoptes.api.logs import NO_LIVE
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.pipeline.fingerprint import fingerprint, template
from panoptes.sources.docker import DockerSource
from panoptes.sources.home_assistant import VIEW_ENTRIES, HomeAssistantSource
from panoptes.store.secrets import put_secret
from panoptes.store.settings import PipelineSettings
from seed import DAY, MIN, Seed

CONTAINER = "c0ffee" + "0" * 58
MS = 1_000_000


@dataclass
class Hub:
    client: AsyncClient
    fake: FakeDocker
    seed: Seed
    source_id: int
    stream_id: int
    now_ms: int
    app: FastAPI

    def at(self, ms_ago: float) -> int:
        """A time in nanoseconds, `ms_ago` milliseconds before the clock."""
        return (self.now_ms - int(ms_ago)) * MS

    def log(self, ms_ago: float, text: str, *, stderr: bool = False) -> int:
        ts_ns = self.at(ms_ago)
        self.fake.containers[CONTAINER].lines.append((ts_ns, stderr, text.encode()))
        return ts_ns

    async def logs(self, **params: str | int) -> dict[str, Any]:
        r = await self.get(**params)
        assert r.status_code == 200, r.text
        body: dict[str, Any] = r.json()
        return body

    async def get(self, stream_id: int | str | None = None, /, **params: str | int) -> Response:
        wanted = self.stream_id if stream_id is None else stream_id
        return await self.client.get(f"/api/streams/{wanted}/logs", params=params)


def texts(body: dict[str, Any]) -> list[str]:
    return [event["text"] for event in body["events"]]


@pytest.fixture
async def hub(
    settings: Settings, engine: AsyncEngine, clock: Clock, account: Owner
) -> AsyncIterator[Hub]:
    fake = FakeDocker()
    fake.add(FakeContainer(id=CONTAINER, name="app"))
    seed = Seed(engine, clock.now_ms)
    source_id = await seed.source()
    stream_id = await seed.stream(source_id, "app", container_id=CONTAINER)
    source = DockerSource(client_for(fake))
    app = create_app(settings, engine, box=BOX, clock=clock, sources={source_id: source})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await sign_in(client, account)).status_code == 200
        yield Hub(client, fake, seed, source_id, stream_id, clock.now_ms, app)
    await source.aclose()


async def test_the_last_fifteen_minutes_by_default_oldest_first(hub: Hub) -> None:
    hub.log(20 * MIN, "too old")
    hub.log(10 * MIN, "first")
    hub.log(5 * MIN, "second", stderr=True)
    hub.log(1 * MIN, "third")
    body = await hub.logs()
    assert texts(body) == ["first", "second", "third"]
    assert [e["stderr"] for e in body["events"]] == [False, True, False]
    assert body["truncated"] is False
    assert {method for method, _ in hub.fake.requests} == {"GET"}


async def test_the_view_redacts_a_secret_the_hub_holds(hub: Hub) -> None:
    held = "plainpath" + "segment" + "0043"
    async with hub.app.state.engine.begin() as conn:
        await put_secret(conn, BOX, "heartbeat_url", f"https://ping.example.test/{held}", 0)
    hub.log(1 * MIN, f"GET /{held} 200")
    body = await hub.logs()
    assert held not in str(body)
    assert texts(await hub.logs(q=held)) == []


async def test_logs_api_redacts_and_filters_on_redacted_text(hub: Hub) -> None:
    secret = "hunter2-" + "very-secret"
    hub.log(3 * MIN, f'login failed password="{secret}" user=alice')
    hub.log(2 * MIN, "hunter gatherer")
    body = await hub.logs()
    assert secret not in str(body)
    assert "[redacted]" in texts(body)[0]
    assert texts(await hub.logs(q="hunter2")) == []
    assert texts(await hub.logs(q="HUNTER")) == ["hunter gatherer"]
    assert len(texts(await hub.logs(q="[REDACTED]"))) == 1


async def test_traceback_comes_back_as_one_event(hub: Hub) -> None:
    trace = [
        "Traceback (most recent call last):",
        '  File "/srv/app/main.py", line 3, in <module>',
        "    run()",
        "ValueError: synthetic failure",
    ]
    for i, line in enumerate(trace):
        hub.log(4 * MIN - i, line, stderr=True)
    # Written to stdout between the trace's lines; it must not split the trace.
    hub.log(4 * MIN - 1.5, "a request on stdout")
    body = await hub.logs()
    assert texts(body) == ["\n".join(trace), "a request on stdout"]
    first = body["events"][0]
    assert first["stderr"] is True and first["level"] == 40


async def test_logs_api_live_tail_after_ns(hub: Hub) -> None:
    hub.log(3 * MIN, "before")
    newest = hub.log(2 * MIN, "at the position")
    body = await hub.logs()
    assert body["until_ns"] == str(newest)
    # Nothing new: the position stays where it was.
    again = await hub.logs(after_ns=body["until_ns"])
    assert again == {
        "events": [],
        "truncated": False,
        "until_ns": str(newest),
        "matched": 0,
        "cut": False,
        "patterns": [],
        "fold": {"lines": 0, "patterns": 0, "in_issue": 0, "ignored": 0},
        "rules": {},
        "issues": {},
        "rules_cut_short": False,
    }
    later = hub.log(1 * MIN, "after")
    # A range given with a tail position is left aside.
    tail = await hub.logs(after_ns=str(newest), from_ms=hub.now_ms - DAY - 1, to_ms=0)
    assert texts(tail) == ["after"] and tail["until_ns"] == str(later)


async def test_an_explicit_range_reads_only_it(hub: Hub) -> None:
    hub.log(3 * 60 * MIN, "three hours ago")
    hub.log(2 * 60 * MIN, "two hours ago")
    hub.log(1 * MIN, "now")
    start, end = hub.now_ms - 3 * 60 * MIN, hub.now_ms - 2 * 60 * MIN
    body = await hub.logs(from_ms=start, to_ms=end)
    assert texts(body) == ["three hours ago", "two hours ago"]
    # Nothing in the range: the next tail starts at its end.
    empty = await hub.logs(from_ms=start - 60 * MIN, to_ms=start - 1)
    assert empty["events"] == [] and empty["until_ns"] == str((start - 1) * MS + MS - 1)


async def test_the_newest_are_kept_up_to_the_limit(hub: Hub) -> None:
    for i in range(12):
        hub.log(10 * MIN - i * 1000, f"line {i}")
    body = await hub.logs(limit=5)
    assert texts(body) == [f"line {i}" for i in range(7, 12)]
    assert body["truncated"] is True
    assert (await hub.logs(limit=12))["truncated"] is False


async def test_a_read_that_reaches_the_line_cap_says_more_may_exist(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("panoptes.api.logs.READ_LINES", 4)
    for i in range(6):
        hub.log(10 * MIN - i * 1000, f"line {i}")
    body = await hub.logs()
    # The oldest of the four kept may be the middle of an event, so its event is left out.
    assert texts(body) == [f"line {i}" for i in range(3, 6)] and body["truncated"] is True
    # Cut short of the range, so that the page does not take the lines read for all of them.
    assert body["cut"] is True and body["matched"] == 3
    assert "tail=4" in hub.fake.requests[-1][1]


async def test_matched_counts_every_event_the_filter_kept_before_the_limit(hub: Hub) -> None:
    for i in range(12):
        hub.log(10 * MIN - i * 1000, f"line {i}" if i % 3 else f"other {i}")
    body = await hub.logs(limit=5)
    assert body["matched"] == 12 and len(body["events"]) == 5 and body["cut"] is False
    assert (await hub.logs(q="other", limit=2))["matched"] == 4


async def test_lines_can_be_narrowed_to_levels(hub: Hub) -> None:
    hub.log(6 * MIN, "DEBUG cache warmed")
    hub.log(5 * MIN, "INFO request served")
    hub.log(4 * MIN, "WARNING disk at 91%")
    hub.log(3 * MIN, "ERROR write failed")
    hub.log(2 * MIN, "CRITICAL shutting down")
    hub.log(1 * MIN, "a line that names no level")
    assert len(texts(await hub.logs())) == 6
    assert texts(await hub.logs(level="warning")) == ["WARNING disk at 91%"]
    # Debug is shown with Info, and Critical with Error; a line without a level with neither.
    assert texts(await hub.logs(level="info")) == ["DEBUG cache warmed", "INFO request served"]
    assert texts(await hub.logs(level="error,warning")) == [
        "WARNING disk at 91%",
        "ERROR write failed",
        "CRITICAL shutting down",
    ]
    body = await hub.logs(level="error", q="write")
    assert texts(body) == ["ERROR write failed"] and body["matched"] == 1


@pytest.mark.parametrize("level", ["loud", "info,", "INFO", ""])
async def test_an_unknown_level_is_refused(hub: Hub, level: str) -> None:
    r = await hub.get(level=level)
    assert r.status_code == 422
    assert "level" in r.json()["detail"]


async def test_nanosecond_positions_are_strings(hub: Hub) -> None:
    ts = hub.log(MIN, "precise") + 123_456
    hub.fake.containers[CONTAINER].lines[-1] = (ts, False, b"precise")
    body = await hub.logs()
    [event] = body["events"]
    assert event["ts_ns"] == str(ts) and body["until_ns"] == str(ts)
    assert isinstance(event["ts_ns"], str) and isinstance(body["until_ns"], str)


@pytest.mark.parametrize(
    ("params", "word"),
    [
        ({"from_ms": 1_000_000, "to_ms": 1_000_000 + 8 * DAY}, "7 days"),
        ({"from_ms": 2_000_000, "to_ms": 1_000_000}, "before"),
        ({"limit": 5000}, "limit"),
        ({"limit": 0}, "limit"),
        ({"limit": "many"}, "limit"),
        ({"q": "x" * 201}, "200 characters"),
        ({"from_ms": "-1"}, "from_ms"),
        ({"to_ms": "soon"}, "to_ms"),
        ({"after_ns": "1e9"}, "after_ns"),
    ],
)
async def test_ranges_and_limits_are_bounded(
    hub: Hub, params: dict[str, str | int], word: str
) -> None:
    r = await hub.get(**params)
    assert r.status_code == 422
    assert word in r.json()["detail"]
    assert not [path for _, path in hub.fake.requests if "/logs" in path]


async def test_a_range_without_a_start_or_end_is_bounded_too(hub: Hub) -> None:
    # Only a start, more than 7 days before the clock.
    r = await hub.get(from_ms=hub.now_ms - 8 * DAY)
    assert r.status_code == 422
    assert (await hub.get(from_ms=hub.now_ms - 7 * DAY)).status_code == 200
    # Only an end: the 15 minutes before it.
    hub.log(60 * MIN, "an hour ago")
    hub.log(80 * MIN, "too early")
    assert texts(await hub.logs(to_ms=hub.now_ms - 55 * MIN)) == ["an hour ago"]


async def test_gone_stream_unavailable_logs_and_unreachable_source(hub: Hub) -> None:
    for wanted in ("999", "0", "abc", "9" * 30):
        r = await hub.get(wanted)
        assert r.status_code == 404 and r.json()["detail"] == "No such stream."

    gone = await hub.seed.stream(hub.source_id, "gone", container_id=CONTAINER, gone=True)
    r = await hub.get(gone)
    assert r.status_code == 404
    assert r.json()["detail"] == "This stream's container no longer exists."

    removed = await hub.seed.stream(hub.source_id, "removed", container_id="ab" * 32)
    r = await hub.get(removed)
    assert r.status_code == 404
    assert r.json()["detail"] == "This stream's container no longer exists."

    unreadable = await hub.seed.stream(
        hub.source_id, "syslog", logs_available=False, log_driver="syslog"
    )
    r = await hub.get(unreadable)
    assert r.status_code == 409
    assert r.json()["detail"] == "Logs unavailable: the syslog log driver cannot be read back."
    ignored = await hub.seed.stream(hub.source_id, "quiet", ignored=True)
    assert (await hub.get(ignored)).status_code == 409

    other = await hub.seed.source("elsewhere")
    elsewhere = await hub.seed.stream(other, "app", container_id=CONTAINER)
    r = await hub.get(elsewhere)
    assert r.status_code == 503
    assert r.json()["detail"] == "Panoptes is not reading this stream's source now."

    hub.fake.transport_failure = "refuse"
    r = await hub.get()
    assert r.status_code == 503
    assert r.json()["detail"].startswith("Nothing accepted the connection")


async def test_a_source_turned_off_is_not_read(hub: Hub) -> None:
    hub.log(MIN, "still in the log")
    await hub.seed.update(schema.sources, hub.source_id, enabled=False)
    requests = len(hub.fake.requests)
    r = await hub.get()
    assert r.status_code == 503
    assert r.json()["detail"] == "Panoptes is not reading this stream's source now."
    assert len(hub.fake.requests) == requests


async def test_logs_need_a_session(
    settings: Settings, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    app: FastAPI = create_app(settings, engine, box=BOX, clock=clock)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.get(f"/api/streams/{hub.stream_id}/logs")
    assert r.status_code == 401


# --- windows that start inside an event ---------------------------------------------------------

# Built from parts, so that no committed line looks like a secret to a scanner.
SECRET = "hunter2-" + "very-" + "secret"
ARMOUR = "-" * 5 + "{} RSA " + "PRIVATE KEY" + "-" * 5
BODY = ["MIIEowIBAAKCAQEA" + "x7" * 12 + str(i) for i in range(4)]


def key_block() -> list[str]:
    return [ARMOUR.format("BEGIN"), *BODY, ARMOUR.format("END")]


def leaked(body: dict[str, Any]) -> bool:
    shown = str(body)
    return SECRET in shown or any(line in shown for line in BODY)


async def test_a_value_on_the_line_after_its_key_is_not_shown_without_it(hub: Hub) -> None:
    start = hub.now_ms - 10 * MIN
    hub.log(10 * MIN + 1000, "password:")
    hub.log(10 * MIN - 1000, f"  {SECRET}")
    hub.log(9 * MIN, "after")
    body = await hub.logs(from_ms=start, to_ms=hub.now_ms)
    assert not leaked(body)
    assert texts(body) == ["after"]


async def test_a_key_block_split_by_the_window_start_shows_no_line_of_its_body(hub: Hub) -> None:
    start = hub.now_ms - 10 * MIN
    lines = key_block()
    for i, line in enumerate(lines):
        # The window starts after the second line of the body.
        hub.log(10 * MIN + (3 - i) * 100, line, stderr=True)
    hub.log(9 * MIN, "after", stderr=True)
    body = await hub.logs(from_ms=start, to_ms=hub.now_ms)
    assert not leaked(body)
    assert texts(body) == ["after"]


async def test_a_read_cut_inside_an_event_does_not_show_the_fragment(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("panoptes.api.logs.READ_LINES", 7)
    key = key_block()
    written = [
        (key[0], True),
        (key[1], True),
        ("password:", False),
        (key[2], True),
        (f"  {SECRET}", False),
        *((line, True) for line in key[3:]),
        ("after", False),
        ("after on stderr", True),
    ]
    for i, (line, stderr) in enumerate(written):
        hub.log(5 * MIN - i * 100, line, stderr=stderr)
    # Docker keeps the newest seven: on stdout the secret's line without its key, and on
    # stderr the key's body from its second line.
    body = await hub.logs()
    assert not leaked(body)
    assert texts(body) == ["after", "after on stderr"] and body["truncated"] is True


async def test_context_cut_short_inside_a_key_block_shows_none_of_it(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("panoptes.api.logs.CONTEXT_LINES", 2)
    start = hub.now_ms - 10 * MIN
    lines = key_block()
    for i, line in enumerate(lines):
        # Three lines before the start, of which the context keeps the two of the body.
        hub.log(10 * MIN + (3 - i) * 100, line)
    hub.log(9 * MIN, "after")
    body = await hub.logs(from_ms=start, to_ms=hub.now_ms)
    assert not leaked(body)
    assert texts(body) == ["after"] and body["truncated"] is True


async def test_live_tail_between_a_key_and_its_value_hides_the_value(hub: Hub) -> None:
    position = hub.log(2 * MIN, "password:")
    hub.log(2 * MIN - 100, f"  {SECRET}")
    hub.log(MIN, "after")
    body = await hub.logs(after_ns=str(position))
    assert not leaked(body)
    assert texts(body) == ["after"]


async def test_a_tail_cut_inside_the_parts_of_a_long_line_is_a_cut(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("panoptes.api.logs.READ_LINES", 6)
    hub.log(5 * MIN, "password:")
    hub.log(5 * MIN - 100, f"  {SECRET}")
    # Four parts of 16 KiB, each an entry of Docker's tail: six entries, but three lines.
    hub.log(5 * MIN - 200, "lorem ipsum " * 5_000)
    hub.log(5 * MIN - 300, "after")
    body = await hub.logs()
    assert "tail=6" in hub.fake.requests[-1][1]
    assert not leaked(body)
    assert len(texts(body)) == 2 and texts(body)[-1] == "after"
    assert body["truncated"] is True


async def test_skipping_after_a_cut_stops_at_the_key_block_cap(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("panoptes.api.logs.READ_LINES", 12)
    monkeypatch.setattr("panoptes.api.logs.KEY_BLOCK_LINES", 3)
    for i in range(14):
        # Ordinary lines that look like the body of a key.
        hub.log(5 * MIN - i * 100, f"/srv/app/cache/items/{i:04d}")
    body = await hub.logs()
    # Twelve kept, the first left out at the cut and the three after it as a key's body could be.
    assert texts(body) == [f"/srv/app/cache/items/{i:04d}" for i in range(6, 14)]
    assert body["truncated"] is True


async def test_a_tail_position_is_within_seven_days(hub: Hub) -> None:
    old = (hub.now_ms - 7 * DAY - 1) * MS
    r = await hub.get(after_ns=str(old))
    assert r.status_code == 422 and "7 days" in r.json()["detail"]
    ahead = (hub.now_ms + 7 * DAY + 1) * MS
    assert (await hub.get(after_ns=str(ahead))).status_code == 422
    assert (await hub.get(after_ns=str(old + 2 * MS))).status_code == 200


async def test_a_read_that_takes_too_long_is_stopped(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("panoptes.api.logs.READ_DEADLINE_S", 0.05)
    hub.log(MIN, "slow")
    hub.fake.slow = 0.5
    r = await hub.get()
    assert r.status_code == 503
    assert r.json()["detail"] == "Reading these logs took too long. Choose a shorter range."
    # The slot it held is free again.
    hub.fake.slow = 0
    assert texts(await hub.logs()) == ["slow"]


async def test_only_a_few_reads_run_at_once(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("panoptes.api.logs.SLOT_WAIT_S", 0.05)
    slots = hub.app.state.log_reads
    for _ in range(2):
        await slots.acquire()
    r = await hub.get()
    assert r.status_code == 503
    assert r.json()["detail"] == "Too many log reads at once. Try again in a moment."
    assert not [path for _, path in hub.fake.requests if "/logs" in path]
    slots.release()
    assert (await hub.get()).status_code == 200
    slots.release()


async def test_an_overlong_line_from_a_terminal_marks_the_read_cut(hub: Hub) -> None:
    hub.fake.containers[CONTAINER].tty = True
    hub.log(5 * MIN, "first")
    # Past twice the 16 KiB line cap, so the stamps of its later parts are not seen.
    hub.log(5 * MIN - 100, "lorem ipsum " * 5_000)
    hub.log(5 * MIN - 200, "last")
    body = await hub.logs()
    assert len(texts(body)) == 2 and texts(body)[0].startswith("lorem ipsum")
    assert texts(body)[-1] == "last" and body["truncated"] is True


# --- Home Assistant ---------------------------------------------------------------------------


@dataclass
class HaHub:
    client: AsyncClient
    fake: FakeHomeAssistant
    stream_id: int
    now_ms: int
    hub_ms: int


@pytest.fixture
async def ha_hub(
    settings: Settings,
    engine: AsyncEngine,
    clock: Clock,
    account: Owner,
    fake_home_assistant: FakeHomeAssistant,
) -> AsyncIterator[HaHub]:
    fake = fake_home_assistant
    # The fake's own time, which the hub's clock need not share for a range it is given.
    now_ms = int(fake.now.timestamp() * 1000) + MIN
    seed = Seed(engine, clock.now_ms)
    source_id = await seed.source("Home", kind="home_assistant", config={"url": fake.base_url})
    stream_id = await seed.stream(
        source_id, "Home Assistant Core", key="core", container_id="core", log_driver="journal"
    )
    source = HomeAssistantSource(
        fake.base_url,
        TOKEN,
        time_zone_fallback="UTC",
        settings=PipelineSettings(),
        clock=lambda: now_ms * MS,
    )
    await source.list_streams()
    app = create_app(settings, engine, box=BOX, clock=clock, sources={source_id: source})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await sign_in(client, account)).status_code == 200
        yield HaHub(client, fake, stream_id, now_ms, clock.now_ms)
    await source.aclose()


async def test_a_home_assistant_log_read_twice_shows_the_same_old_lines_as_old(
    ha_hub: HaHub,
) -> None:
    path = f"/api/streams/{ha_hub.stream_id}/logs"
    params = {"from_ms": ha_hub.now_ms - DAY, "to_ms": ha_hub.now_ms}
    first = await ha_hub.client.get(path, params=params)
    assert first.status_code == 200, first.text
    events = first.json()["events"]
    assert events
    # Core's tail begins inside a traceback whose lines carry no time: they are dated by the
    # entries around them, never by the read.
    newest_ns = int(ha_hub.fake.now.timestamp()) * 1_000_000_000
    assert all(int(e["ts_ns"]) <= newest_ns for e in events)
    second = await ha_hub.client.get(path, params=params)
    assert second.json()["events"] == events
    ranges = {
        r.range for r in ha_hub.fake.requests if r.path == "/api/hassio/core/logs" and r.range
    }
    assert f"entries=:-{VIEW_ENTRIES - 1}:{VIEW_ENTRIES}" in ranges
    counts = [int(r.rsplit(":", 1)[1]) for r in ranges]
    assert max(counts) <= VIEW_ENTRIES


async def test_a_home_assistant_log_cannot_be_followed_live(ha_hub: HaHub) -> None:
    r = await ha_hub.client.get(
        f"/api/streams/{ha_hub.stream_id}/logs", params={"after_ns": ha_hub.hub_ms * MS}
    )
    assert r.status_code == 422
    assert r.json() == {"detail": NO_LIVE}
    assert [x for x in ha_hub.fake.requests if x.path.startswith("/api/hassio/")] == []


# --- what became of a line --------------------------------------------------------------------


def _fp(hub: Hub, text: str) -> str:
    # The pipeline's own functions, which a pass would have made the stored keys with.
    return fingerprint(hub.source_id, "name:app", template(text))


def _verdict(base: str) -> dict[str, Any]:
    return {"summary": "Made up.", "by": "model", "base": base, "model_severity": base}


async def _story(hub: Hub) -> dict[str, int]:
    """A rule for the connections, an issue that needs the owner, one judged harmless, one not
    judged yet and a pattern seen for days."""
    rule = await hub.seed.insert(
        schema.ignore_rules,
        kind="regex",
        stream_id=hub.stream_id,
        value="^connection authorized",
        note="Routine connections",
        created_ms=hub.now_ms - DAY,
    )
    disk = await hub.seed.issue(
        hub.source_id,
        hub.stream_id,
        "WARNING disk at <n>",
        key=_fp(hub, "WARNING disk at 91%"),
        level=30,
        topic="Disk nearly full",
        status="open",
        severity="alert",
        verdict=_verdict("alert"),
        triaged_ms=hub.now_ms - 30 * MIN,
    )
    temp = await hub.seed.issue(
        hub.source_id,
        hub.stream_id,
        "temporary file of size <n>",
        key=_fp(hub, "temporary file of size 4"),
        level=None,
        topic="",
        status="open",
        severity="ignore",
        verdict=_verdict("ignore"),
        triaged_ms=hub.now_ms - 30 * MIN,
    )
    fresh = await hub.seed.issue(
        hub.source_id,
        hub.stream_id,
        "ERROR replica gone",
        key=_fp(hub, "ERROR replica gone"),
        level=40,
        topic=None,
    )
    for text, first in (("checkpoint complete in 3 ms", 9 * DAY), ("vacuum began", 5 * MIN)):
        await hub.seed.put(
            schema.patterns,
            stream_id=hub.stream_id,
            fingerprint=_fp(hub, text),
            level=None,
            count=40,
            first_seen_ms=hub.now_ms - first,
            last_seen_ms=hub.now_ms - MIN,
        )
    return {"rule": rule, "disk": disk, "temp": temp, "fresh": fresh}


async def test_each_line_says_what_became_of_it(hub: Hub) -> None:
    ids = await _story(hub)
    hub.log(9 * MIN, "connection authorized: user=app")
    hub.log(8 * MIN, "WARNING disk at 94%")
    hub.log(7 * MIN, "temporary file of size 77")
    hub.log(6 * MIN, "ERROR replica gone")
    hub.log(5 * MIN, "checkpoint complete in 12 ms")
    hub.log(4 * MIN, "vacuum began")
    hub.log(3 * MIN, "a line never seen before")
    body = await hub.logs()
    assert [e["made"] for e in body["events"]] == [
        {"kind": "ignored", "rule": ids["rule"]},
        {"kind": "issue", "issue": ids["disk"]},
        {"kind": "harmless", "issue": ids["temp"]},
        # Not judged yet, so new whatever it is.
        {"kind": "new", "issue": ids["fresh"]},
        {"kind": "known"},
        # First seen within the period read.
        {"kind": "new"},
        {"kind": "new"},
    ]
    assert body["events"][1]["pattern"] == _fp(hub, "WARNING disk at 91%")
    assert body["rules"] == {str(ids["rule"]): {"note": "Routine connections"}}
    assert body["issues"][str(ids["disk"])] == {
        "name": "Disk nearly full",
        "level": 30,
        "needs": True,
    }
    # The model's name, else the title; only what needs the owner says so.
    assert body["issues"][str(ids["temp"])]["name"] == "temporary file of size <n>"
    assert body["issues"][str(ids["temp"])]["needs"] is False
    assert body["issues"][str(ids["fresh"])]["name"] == "ERROR replica gone"


async def test_a_read_says_when_the_rules_ran_out_of_time(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await _story(hub)
    hub.log(9 * MIN, "connection authorized: user=app")
    hub.log(8 * MIN, "connection authorized: user=web")
    body = await hub.logs()
    assert body["rules_cut_short"] is False
    assert [e["made"]["kind"] for e in body["events"]] == ["ignored", "ignored"]
    # No time at all, so the pattern rule is passed over after the first line.
    monkeypatch.setattr("panoptes.api.logs._RULE_BUDGET_S", 0.0)
    body = await hub.logs()
    assert body["rules_cut_short"] is True
    assert [e["made"] for e in body["events"]] == [
        {"kind": "ignored", "rule": ids["rule"]},
        {"kind": "new"},
    ]


async def test_a_resolved_issue_leaves_its_pattern_to_what_is_stored(hub: Hub) -> None:
    await hub.seed.issue(
        hub.source_id,
        hub.stream_id,
        "ERROR replica gone",
        key=_fp(hub, "ERROR replica gone"),
        status="resolved",
        resolved_ms=hub.now_ms - DAY,
        verdict=_verdict("alert"),
    )
    hub.log(3 * MIN, "ERROR replica gone")
    assert [e["made"] for e in (await hub.logs())["events"]] == [{"kind": "new"}]


async def test_the_lines_fold_into_their_patterns(hub: Hub) -> None:
    ids = await _story(hub)
    for n in range(6):
        hub.log(10 * MIN - n * 1000, f"connection authorized: user=app{n}")
    hub.log(8 * MIN, "WARNING disk at 93%")
    hub.log(7 * MIN, "WARNING disk at 94%")
    hub.log(5 * MIN, "checkpoint complete in 12 ms")
    body = await hub.logs()
    by_text = {p["text"]: p for p in body["patterns"]}
    disk = by_text["WARNING disk at <n>"]
    assert disk["lines"] == 2 and disk["level"] == 30
    assert disk["made"] == {"kind": "issue", "issue": ids["disk"]}
    assert disk["last_ms"] == hub.now_ms - 7 * MIN
    # Never stored, as the seeded issue left its pattern out.
    assert disk["first_seen_ms"] is None
    checkpoint = by_text["checkpoint complete in <n> ms"]
    assert checkpoint["first_seen_ms"] == hub.now_ms - 9 * DAY
    # What is worth a look comes first.
    assert body["patterns"][0]["text"] == "WARNING disk at <n>"
    connections = [p for p in body["patterns"] if p["made"]["kind"] == "ignored"]
    assert sum(p["lines"] for p in connections) == 6
    assert body["fold"] == {
        "lines": 9,
        "patterns": len(body["patterns"]),
        "in_issue": 1,
        "ignored": 6,
    }


async def test_only_what_is_new_or_part_of_an_issue_is_found_before_the_limit(hub: Hub) -> None:
    await _story(hub)
    hub.log(30 * MIN, "a line never seen before", stderr=True)
    hub.log(20 * MIN, "WARNING disk at 94%")
    for n in range(40):
        hub.log(10 * MIN - n * 1000, "connection authorized: user=app")
    hub.log(1 * MIN, "checkpoint complete in 12 ms")
    narrowed = await hub.logs(from_ms=hub.now_ms - 60 * MIN, limit=5, only=1)
    assert texts(narrowed) == ["a line never seen before", "WARNING disk at 94%"]
    assert narrowed["matched"] == 2 and narrowed["truncated"] is False
    # The folds still count every line, so that the page can say what the rest were.
    assert narrowed["fold"]["lines"] == 43
    every = await hub.logs(from_ms=hub.now_ms - 60 * MIN, limit=5)
    assert "WARNING disk at 94%" not in texts(every) and every["matched"] == 43


async def test_a_sample_keeps_a_line_of_each_pattern(hub: Hub) -> None:
    await _story(hub)
    hub.log(30 * MIN, "WARNING disk at 94%")
    for n in range(60):
        hub.log(20 * MIN - n * 1000, "connection authorized: user=app")
    for n in range(20):
        hub.log(10 * MIN - n * 1000, "checkpoint complete in 12 ms")
    body = await hub.logs(from_ms=hub.now_ms - 60 * MIN, limit=10, sample=1)
    shown = texts(body)
    assert len(shown) == 10 and body["truncated"] is True and body["matched"] == 81
    assert shown[0] == "WARNING disk at 94%"
    # Each pattern's share, spread over its lines from the newest, oldest first.
    assert shown.count("connection authorized: user=app") == 7
    assert shown.count("checkpoint complete in 12 ms") == 2
    assert [int(e["ts_ns"]) for e in body["events"]] == sorted(
        int(e["ts_ns"]) for e in body["events"]
    )
    assert body["events"][-1]["ts_ns"] == str(hub.at(10 * MIN - 19 * 1000))


async def test_a_tail_counts_as_new_what_was_first_seen_in_the_period(hub: Hub) -> None:
    await _story(hub)
    newest = hub.log(3 * MIN, "vacuum began")
    hub.log(1 * MIN, "vacuum began")
    # From its position, first seen five minutes back is not new.
    tail = await hub.logs(after_ns=str(newest))
    assert [e["made"] for e in tail["events"]] == [{"kind": "known"}]
    within = await hub.logs(after_ns=str(newest), from_ms=hub.now_ms - 15 * MIN)
    assert [e["made"] for e in within["events"]] == [{"kind": "new"}]


@pytest.mark.parametrize("name", ["only", "sample"])
async def test_a_flag_is_0_or_1(hub: Hub, name: str) -> None:
    r = await hub.get(**{name: "yes"})
    assert r.status_code == 422 and r.json()["detail"] == f"{name} must be 0 or 1."


async def test_the_lines_can_be_narrowed_to_one_pattern(hub: Hub) -> None:
    hub.log(9 * MIN, "WARNING disk at 93%")
    hub.log(8 * MIN, "something else")
    hub.log(7 * MIN, "WARNING disk at 94%")
    body = await hub.logs(pattern=_fp(hub, "WARNING disk at 91%"))
    assert texts(body) == ["WARNING disk at 93%", "WARNING disk at 94%"]
    assert body["matched"] == 2 and body["fold"]["lines"] == 3
    for wrong in ("abc", "G" * 32, _fp(hub, "x").upper()):
        r = await hub.get(pattern=wrong)
        assert r.status_code == 422
        assert r.json()["detail"] == "pattern must be a pattern's fingerprint."
