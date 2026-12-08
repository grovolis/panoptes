"""The Home Assistant source: the logs of its core, Supervisor, host and add-ons, read through the
Supervisor's journal by cursor.

The Supervisor gives only the cursor of the first entry it returns, and an entry can span several
lines, so a pass cannot learn where its read ended from the read itself. It fixes the newest entry
first, then reads up to it: entries that arrive meanwhile wait for the next pass. A range is never
sent without a positive count: `entries=:-0:` is the whole journal, and `entries=:0:1` its oldest
entry.
"""

import dataclasses
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from panoptes.pipeline.normalise import clean_text
from panoptes.pipeline.observations import Observation
from panoptes.pipeline.types import RawLine
from panoptes.sources.base import (
    ChecksUnreadable,
    ConnectionLost,
    ContainerGone,
    ContainerState,
    InvalidCheckpoint,
    LogBatch,
    LogRead,
    PositionLost,
    SourceUnreachable,
    StreamInfo,
)
from panoptes.sources.ha_client import _CURSOR, BAD_RESPONSE, HaClient, ReadTimedOut, TextReply
from panoptes.sources.ha_health import (
    integrations,
    offline_devices,
    repairs,
    run_errors,
    run_names,
)
from panoptes.store.settings import PipelineSettings

__all__ = [
    "CHECKS_STARTING",
    "CHECKS_UNREADABLE",
    "POSITION_LOST",
    "VIEW_ENTRIES",
    "HomeAssistantSource",
    "line_time",
    "parse_lines",
]

CHECKS_UNREADABLE = (
    "Home Assistant did not answer its health checks in a form Panoptes could read, so what they "
    "found last stands."
)
POSITION_LOST = (
    "Home Assistant could not read this log on from where Panoptes left off, so it was read again "
    "from its last event counted."
)
CHECKS_STARTING = (
    "Home Assistant is not running yet, so its health checks are not read until it is, and what "
    "they found last stands."
)
# Home Assistant is only done starting, and its devices only connected, once it says it runs.
_RUNNING = "RUNNING"
_RUN_DOMAINS = ("automation", "script")
# The failed runs remembered as reported, for each of automations and scripts. Home Assistant
# keeps five traces of each by default, so this is far more than it lists at once.
REPORTED_RUNS = 1000

PREVIOUS_BOOT_ENTRIES = 200
# The journals whose previous boot the Supervisor is known to serve.
_PREVIOUS_BOOT_TARGETS = frozenset({"core", "supervisor", "host"})
# What the logs view may read in one go. The Supervisor parses each entry it serves, so a view
# asks it for few.
_MAX_VIEW_BYTES = 16 * 1024 * 1024
VIEW_ENTRIES = 500
# A raw body may be this much larger than the cleaned text kept from it: colour codes go.
_RAW_SLACK = 2
_DAY_NS = 24 * 3600 * 1_000_000_000
_EARLIEST_NS = int(datetime(2000, 1, 1, tzinfo=UTC).timestamp()) * 1_000_000_000
# Each read that the byte budget cuts, or that times out, asks again for at most half as many
# entries; after this many it asks for one, so that a pass always ends.
_SHRINKS = 6

_ANSWERED = frozenset({httpx.codes.OK, httpx.codes.PARTIAL_CONTENT})
# The Supervisor's own alphabet for a slug, less `.` and `..`, which would be a step in the path.
_SLUG_PATTERN = r"(?!\.\.?$)[-_.A-Za-z0-9]{1,64}"
_TARGET = re.compile(rf"core|supervisor|host|addons/{_SLUG_PATTERN}", flags=re.ASCII)
_SLUG = re.compile(_SLUG_PATTERN, flags=re.ASCII)
# Home Assistant and the host write the ISO form; some add-ons write Go's `YYYY/MM/DD HH:MM:SS`
# and others put either inside a single opening bracket.
_STAMP = re.compile(
    r"(?:\x1b\[[0-9;]*m)?\[?(\d{4}-\d\d-\d\d[T ]|\d{4}/\d\d/\d\d )(\d\d:\d\d:\d\d)"
    r"(?:[.,](\d{1,9}))?(Z|[+-]\d\d(?::?\d\d)?)?",
    flags=re.ASCII,
)
_BOOT = re.compile(r"(?:^|;)b=([0-9a-f]+)(?:;|$)", flags=re.ASCII)
# A stopped add-on has said what it had to say; one in any other state may still be failing.
_QUIET_ADDON_STATE = "stopped"


def _zone(name: object) -> tzinfo | None:
    if not isinstance(name, str) or not name:
        return None
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        return None


def line_time(line: str, zone: tzinfo) -> int | None:
    """The time a line starts with, in nanoseconds, or None; a time without a zone is in
    `zone`. Log text is untrusted: a time that cannot be built is no time, never an error."""
    match = _STAMP.match(line)
    if match is None:
        return None
    day, clock, fraction, offset = match.groups()
    day = day[:10].replace("/", "-")
    try:
        if offset is None:
            moment = datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=zone)
        else:
            zone_text = "+00:00" if offset == "Z" else offset
            moment = datetime.fromisoformat(f"{day}T{clock}{zone_text}")
        seconds = int(moment.timestamp())
    except ValueError, OverflowError, OSError:
        return None
    return seconds * 1_000_000_000 + int((fraction or "").ljust(9, "0"))


def parse_lines(
    text: str,
    zone: tzinfo,
    *,
    start_ns: int,
    max_line_bytes: int,
    max_bytes: int | None = None,
    lead_from_first: bool = False,
) -> tuple[list[RawLine], bool]:
    """The lines of a log body, each with its own time or the time of the line before it, the
    first with `start_ns` when it has none, or with `lead_from_first` the time of the first line
    that has one; and whether `max_bytes` of cleaned text cut them short. A time before 2000, or
    more than a day after `start_ns`, is taken for no time: one line could otherwise date
    everything after it to a year that never comes."""
    lines: list[RawLine] = []
    kept_bytes = 0
    latest_ns = start_ns + _DAY_NS
    raw_lines = text.split("\n")
    if raw_lines and raw_lines[-1] == "":
        raw_lines.pop()
    times = (_believed(line_time(raw[:64], zone), latest_ns) for raw in raw_lines)
    last_ns = next((t for t in times if t is not None), start_ns) if lead_from_first else start_ns
    for raw in raw_lines:
        stamped = _believed(line_time(raw[:64], zone), latest_ns)
        if stamped is not None:
            last_ns = stamped
        cleaned = clean_text(raw, max_line_bytes)
        size = len(cleaned.encode("utf-8"))
        # The first line is always kept, so that a read always moves on.
        if max_bytes is not None and lines and kept_bytes + size > max_bytes:
            return lines, True
        lines.append(RawLine(last_ns, cleaned))
        kept_bytes += size
    return lines, False


def _believed(stamped: int | None, latest_ns: int) -> int | None:
    return stamped if stamped is not None and _EARLIEST_NS <= stamped <= latest_ns else None


def _log_path(target: str) -> str:
    """The log endpoint of a target `_TARGET` matched, its slug quoted for the path."""
    kind, _, slug = target.partition("/")
    return f"/api/hassio/{kind}/{quote(slug, safe='')}/logs" if slug else f"/api/hassio/{kind}/logs"


def _read_made(reply: TextReply) -> TextReply:
    """The reply, unless it shows that the read could not be made. Away from a cursor's own entry,
    a 400, or text without a cursor, is the Supervisor's connection to the journal failing, never
    an empty journal."""
    if reply.status == httpx.codes.BAD_REQUEST or (reply.first_cursor is None and reply.text):
        raise SourceUnreachable(BAD_RESPONSE)
    return reply


def _missing(reply: TextReply) -> bool:
    # An empty journal answers 200 and has been read; a 404 has not.
    return reply.status == httpx.codes.NOT_FOUND


def _boot_of(cursor: str) -> str | None:
    match = _BOOT.search(cursor)
    return None if match is None else match.group(1)


@dataclass(frozen=True)
class _Position:
    cursor: str
    # Whether the cursor's own entry has been read: after a cut batch, the checkpoint is the
    # first entry left unread.
    read: bool

    @property
    def skip(self) -> int:
        return 1 if self.read else 0

    def token(self) -> str:
        return json.dumps({"cursor": self.cursor, "read": self.read}, separators=(",", ":"))


_EMPTY = json.dumps({"cursor": None, "read": False}, separators=(",", ":"))


def _position(checkpoint: str) -> _Position | None:
    try:
        token = json.loads(checkpoint)
    except ValueError, RecursionError:
        raise InvalidCheckpoint("not a Home Assistant checkpoint") from None
    if not isinstance(token, dict) or set(token) != {"cursor", "read"}:
        raise InvalidCheckpoint("not a Home Assistant checkpoint")
    cursor, read = token["cursor"], token["read"]
    if not isinstance(read, bool):
        raise InvalidCheckpoint("not a Home Assistant checkpoint")
    if cursor is None:
        return None
    if not isinstance(cursor, str) or not _CURSOR.fullmatch(cursor):
        raise InvalidCheckpoint("not a Home Assistant checkpoint")
    return _Position(cursor, read)


def _through_last(body: str, entry: str) -> str | None:
    """`body` up to and including the last whole occurrence of `entry`, or None."""
    end = len(body)
    while (at := body.rfind(entry, 0, end)) >= 0:
        if at == 0 or body[at - 1] == "\n":
            return body[: at + len(entry)]
        end = at + len(entry) - 1
    return None


def _addon_streams(addons: object) -> list[dict[str, Any]]:
    listed = addons.get("addons") if isinstance(addons, dict) else None
    if not isinstance(listed, list):
        raise SourceUnreachable(BAD_RESPONSE)
    return [
        addon
        for addon in listed
        if isinstance(addon, dict)
        and isinstance(addon.get("slug"), str)
        and _SLUG.fullmatch(addon["slug"])
        and addon.get("state") != _QUIET_ADDON_STATE
    ]


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _stream(key: str, name: str, target: str, version: str, kind: str, status: str) -> StreamInfo:
    return StreamInfo(
        key=key,
        name=name,
        container_id=target,
        image=name,
        image_id=version,
        created_ms=0,
        log_driver="journal",
        logs_available=True,
        ignored=False,
        tty=False,
        state=ContainerState(
            status=status,
            health=None,
            restart_count=0,
            oom_killed=False,
            exit_code=None,
            finished_ms=None,
        ),
        kind=kind,
    )


class HomeAssistantSource:
    def __init__(
        self,
        url: str,
        token: str,
        *,
        time_zone_fallback: str,
        settings: PipelineSettings,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], int] = time.time_ns,
    ) -> None:
        self._client = HaClient(url, token, transport=transport)
        self.settings = settings
        self._fallback_zone: tzinfo = _zone(time_zone_fallback) or UTC
        self._zone = self._fallback_zone
        self._clock = clock
        self._pass_start_ns: int | None = None
        # The boot of the newest entry read in the latest pass, and in the pass before it: a
        # stream first seen when the two differ has just come back from a restart.
        self._boot_seen: str | None = None
        self._boot_before: str | None = None
        # For automations and scripts, the failed runs already reported, as (start, run id), and
        # the start a run must be after to be news: one interval before the first pass, raised to
        # the newest run forgotten when the list is full.
        self._reported_runs: dict[str, list[tuple[int, str]]] = {}
        self._runs_after_ms: dict[str, int] = {}
        # Whether Home Assistant said it was running when the pass listed the streams.
        self._running = False
        # The offline devices the last pass's checks found, with the start of the pass that first
        # found each. One is reported only when it is found on two passes running, so that a
        # device that reboots, or the minute after Home Assistant starts, raises nothing, and as
        # having begun when it was first found, so that one already offline when Panoptes started
        # watching is part of the first read's baseline.
        self._offline_before: dict[str, int] = {}
        # For each log a read of which timed out, the most entries one read asks for, doubled
        # after each read that does not, so that a backlog is not asked for whole on every pass.
        self._read_counts: dict[str, int] = {}

    async def aclose(self) -> None:
        await self._client.aclose()

    def use_settings(self, settings: PipelineSettings) -> None:
        self.settings = settings

    async def health(self) -> list[Observation]:
        if not self._running:
            # While it starts its entities read `unavailable` until their integrations connect:
            # no finding is a clean pass, which would resolve every device already reported.
            raise ChecksUnreadable(CHECKS_STARTING)
        pass_ns = self._pass_start_ns if self._pass_start_ns is not None else self._clock()
        settings = self.settings
        try:
            listed = await self._client.ws({"type": "repairs/list_issues"})
            entries = await self._client.ws({"type": "config_entries/get"})
            devices = await self._client.ws({"type": "config/device_registry/list"})
            entities = await self._client.ws({"type": "config/entity_registry/list"})
            labels = await self._client.ws({"type": "config/label_registry/list"})
            states = await self._client.ws({"type": "get_states"})
            traces = {
                domain: await self._client.ws({"type": "trace/list", "domain": domain})
                for domain in _RUN_DOMAINS
            }
        except ConnectionLost:
            raise
        except SourceUnreachable:
            # One command refused, while the source answers: its logs are still read.
            raise ChecksUnreadable(CHECKS_UNREADABLE) from None
        finally:
            await self._client.close_ws()
        issues = listed.get("issues") if isinstance(listed, dict) else None
        lists = (entries, devices, entities, labels, states, *traces.values())
        if not isinstance(issues, list) or not all(isinstance(value, list) for value in lists):
            raise ChecksUnreadable(CHECKS_UNREADABLE)
        offline = offline_devices(
            devices,
            entities,
            states,
            labels,
            label=settings.ha_expected_offline_label,
            entries=entries,
        )
        pass_ms = pass_ns // 1_000_000
        first_found = {o.key: self._offline_before.get(o.key, pass_ms) for o in offline}
        found = [
            *repairs(issues),
            *integrations(entries),
            *(
                dataclasses.replace(o, began_ms=first_found[o.key])
                for o in offline
                if o.key in self._offline_before
            ),
        ]
        # After a restart nothing is remembered, so the runs of the interval before this pass
        # are taken for new: an error reported just before the restart is seen once more, under
        # the same key, which only keeps its issue open.
        since_ms = pass_ns // 1_000_000 - settings.interval_seconds * 1000
        reported_runs, marks = {}, {}
        for domain in _RUN_DOMAINS:
            after_ms = self._runs_after_ms.get(domain, since_ms)
            kept = self._reported_runs.get(domain, [])
            errors, runs = run_errors(
                traces[domain],
                domain=domain,
                after_ms=after_ms,
                reported={run_id for _, run_id in kept},
                names=run_names(states, domain=domain),
            )
            found.extend(errors)
            remembered = sorted(kept + runs)
            if len(remembered) > REPORTED_RUNS:
                # A run forgotten could be reported again, so nothing as old is news any more.
                after_ms = max(after_ms, remembered[-REPORTED_RUNS - 1][0])
                remembered = remembered[-REPORTED_RUNS:]
            reported_runs[domain], marks[domain] = remembered, after_ms
        # Only once every check has been read, so that checks that fail lose no error.
        self._reported_runs, self._runs_after_ms = reported_runs, marks
        self._offline_before = first_found
        return found

    async def facts(self) -> dict[str, str] | None:
        # The boot of the newest entry read: one that differs from the last pass's is a restart of
        # the host, which no version tells.
        return {} if self._boot_seen is None else {"boot": self._boot_seen}

    async def list_streams(self) -> list[StreamInfo]:
        self._pass_start_ns = self._clock()
        self._boot_before = self._boot_seen
        try:
            config = await self._client.ws({"type": "get_config"})
            addons = await self._supervisor("/addons")
            supervisor = await self._supervisor("/supervisor/info")
            system = await self._supervisor("/os/info")
        finally:
            await self._client.close_ws()
        if not isinstance(config, dict):
            raise SourceUnreachable(BAD_RESPONSE)
        self._zone = _zone(config.get("time_zone")) or self._fallback_zone
        self._running = config.get("state") == _RUNNING
        streams = [
            _stream("core", "Home Assistant Core", "core", _version(config), "ha_core", "running"),
            _stream(
                "supervisor",
                "Supervisor",
                "supervisor",
                _version(supervisor),
                "ha_supervisor",
                "running",
            ),
            _stream("host", "Home Assistant OS", "host", _version(system), "ha_host", "running"),
        ]
        for addon in _addon_streams(addons):
            slug = addon["slug"]
            streams.append(
                _stream(
                    f"addon:{slug}",
                    _str(addon.get("name"))[:200] or slug,
                    f"addons/{slug}",
                    _str(addon.get("version")),
                    "ha_addon",
                    _str(addon.get("state")) or "unknown",
                )
            )
        return streams

    async def _supervisor(self, endpoint: str) -> Any:
        return await self._client.ws(
            {"type": "supervisor/api", "endpoint": endpoint, "method": "get"}
        )

    async def fetch_logs(
        self,
        stream: StreamInfo,
        *,
        checkpoint: str | None,
        start_ns: int,
        limit: int,
        max_line_bytes: int,
        max_bytes: int,
    ) -> LogBatch:
        if not _TARGET.fullmatch(stream.container_id):
            return LogBatch([], checkpoint or _EMPTY, False)
        path = _log_path(stream.container_id)
        limit = max(limit, 1)
        position = None if checkpoint is None else _position(checkpoint)
        unchanged = checkpoint or _EMPTY
        pass_ns = self._pass_start_ns if self._pass_start_ns is not None else self._clock()
        raw_cap = max_bytes * _RAW_SLACK
        # The cursor's own entry, which a journal that holds the cursor returns first. The
        # Supervisor answers a cursor it does not hold with its tail, so a 200 alone proves
        # nothing; and it answers 400 both for a cursor it does not hold and when its connection
        # to the journal fails, so a 400 proves nothing either. Either way the runner reads on
        # from the last event it counted, which counts no entry twice; undated lines just after
        # that event take its time and are left out with it.
        own = ""
        if position is not None:
            found = await self._client.get_text(
                path, f"entries={position.cursor}:0:1", max_bytes=raw_cap
            )
            if found.status == httpx.codes.NOT_FOUND:
                return LogBatch([], unchanged, False, unavailable=True)
            if (
                found.status == httpx.codes.BAD_REQUEST
                or found.first_cursor != position.cursor
                or found.cut
            ):
                raise PositionLost(POSITION_LOST)
            own = found.text
        newest = await self._newest(path, raw_cap)
        if newest.first_cursor is None:
            return LogBatch([], unchanged, False, unavailable=_missing(newest))
        before: list[RawLine] = []
        if position is None:
            first = _read_made(
                await self._client.get_text(path, f"entries=:-{self.settings.first_read_entries}:1")
            )
            if first.first_cursor is None:
                return LogBatch([], unchanged, False, unavailable=_missing(first))
            position, own = _Position(first.first_cursor, read=False), ""
            # The journal runs on across boots, so a tail that begins before this boot holds the
            # end of the last one already.
            boot = _boot_of(newest.first_cursor)
            if (
                checkpoint is None
                and boot is not None
                and self._boot_before not in (None, boot)
                and _boot_of(first.first_cursor) == boot
            ):
                before = await self._previous_boot(
                    stream, path, pass_ns, max_line_bytes, max(max_bytes // 2, 1)
                )
        if position.read and position.cursor == newest.first_cursor:
            lines: list[RawLine] = []
            after, truncated = position, False
        else:
            used = sum(len(line.text.encode("utf-8")) for line in before)
            lines, after, truncated = await self._read_after(
                path,
                position,
                own,
                (newest.first_cursor, newest.text),
                limit=limit,
                raw_cap=raw_cap,
                budget=max(max_bytes - used, 1),
                pass_ns=pass_ns,
                max_line_bytes=max_line_bytes,
                # A tail starts wherever the count fell, often inside a traceback: its first
                # lines are as old as the first that carries a time, and the time filter below
                # then leaves out what was counted before a checkpoint was lost.
                lead_from_first=checkpoint is None,
            )
        # Only once the read has worked: a pass that failed is tried again as it was.
        self._note_boot(newest.first_cursor)
        kept = before + lines
        if checkpoint is None:
            # A stream read for the first time, or again after a checkpoint the source could
            # not read, starts after the time it is given, as the contract says.
            kept = [line for line in kept if line.ts_ns > start_ns]
        return LogBatch(kept, after.token(), truncated)

    async def _read_after(
        self,
        path: str,
        position: _Position,
        own: str,
        newest: tuple[str, str],
        *,
        limit: int,
        raw_cap: int,
        budget: int,
        pass_ns: int,
        max_line_bytes: int,
        lead_from_first: bool,
    ) -> tuple[list[RawLine], _Position, bool]:
        """Up to `limit` entries after the position and up to the newest (its cursor and text),
        within `budget` bytes of cleaned text, with the position after them and whether entries
        were left. A read the budget cuts, or that times out, is asked again for fewer entries,
        so that the next pass starts at the first entry not delivered and loses none; one of a
        single entry that times out ends the pass, with the position where it was."""
        newest_cursor, newest_text = newest
        count = min(limit, self._read_counts.get(path, limit))
        shrinks = 0
        timed_out = False
        while True:
            # Asked for after the newest was fixed and before the read: an entry past the count
            # now means the read cannot fall short of it, and the next pass starts there.
            past = await self._client.get_text(
                path, f"entries={position.cursor}:{position.skip + count}:1"
            )
            # From the cursor's own entry, so that the answer shows it is about that cursor.
            try:
                read = await self._client.get_text(
                    path,
                    f"entries={position.cursor}:0:{position.skip + count}",
                    max_bytes=raw_cap,
                )
            except ReadTimedOut:
                if count == 1:
                    raise
                shrinks += 1
                count = 1 if shrinks >= _SHRINKS else count // 2
                timed_out = True
                continue
            # A cursor already read is dropped from the front by its text, as the first read
            # gave it.
            done = own if position.read else ""
            if (
                past.status not in _ANSWERED
                or read.first_cursor != position.cursor
                or not read.text.startswith(done)
            ):
                raise SourceUnreachable(BAD_RESPONSE)
            text = read.text[len(done) :]
            if past.first_cursor is not None:
                body, after, left = text, _Position(past.first_cursor, read=False), True
            else:
                # Cut after a whole run of lines equal to the newest entry's text. An entry that
                # arrived meanwhile and holds such a run after other lines is split there: its
                # start is read now, and the whole of it on the next pass.
                through = _through_last(text, newest_text)
                body = text if through is None else through
                after, left = _Position(newest_cursor, read=True), False
            lines, short = parse_lines(
                body,
                self._zone,
                start_ns=pass_ns,
                max_line_bytes=max_line_bytes,
                max_bytes=budget,
                lead_from_first=lead_from_first,
            )
            if not (read.cut or short):
                self._note_count(path, count, limit, timed_out=timed_out)
                return lines, after, left
            if count == 1:
                # One entry larger than the budget: what fits of it is kept, and the pass moves
                # past it.
                self._note_count(path, count, limit, timed_out=timed_out)
                return lines, after, True
            # Every entry holds a line at least, so no more entries than the lines that fitted
            # can fit.
            shrinks += 1
            count = 1 if shrinks >= _SHRINKS else max(1, min(count // 2, len(lines)))

    def _note_count(self, path: str, count: int, limit: int, *, timed_out: bool) -> None:
        if timed_out:
            self._read_counts[path] = count
        elif (held := self._read_counts.get(path)) is not None:
            if held * 2 >= limit:
                del self._read_counts[path]
            else:
                self._read_counts[path] = held * 2

    async def _newest(self, path: str, max_bytes: int) -> TextReply:
        """The newest entry, or a reply without a cursor for an empty or missing journal. The
        Supervisor counts back the way journald does: `:-1:1` is the entry before the newest."""
        before = _read_made(await self._client.get_text(path, "entries=:-1:1", max_bytes=max_bytes))
        if before.first_cursor is None:
            return before
        newest = _read_made(
            await self._client.get_text(
                path, f"entries={before.first_cursor}:1:1", max_bytes=max_bytes
            )
        )
        # Nothing after it: the journal holds a single entry.
        return before if newest.first_cursor is None else newest

    def _note_boot(self, cursor: str) -> None:
        boot = _boot_of(cursor)
        if boot is not None:
            self._boot_seen = boot

    async def _previous_boot(
        self, stream: StreamInfo, path: str, pass_ns: int, max_line_bytes: int, max_bytes: int
    ) -> list[RawLine]:
        """The end of the boot before this one, where the cause of a restart usually is, within
        `max_bytes` of cleaned text."""
        if stream.container_id not in _PREVIOUS_BOOT_TARGETS:
            return []
        boot_path = f"{path}/boots/-1"
        first = await self._client.get_text(boot_path, f"entries=:-{PREVIOUS_BOOT_ENTRIES}:1")
        if first.first_cursor is None:
            return []
        tail = await self._client.get_text(
            boot_path,
            f"entries={first.first_cursor}:0:{PREVIOUS_BOOT_ENTRIES + 1}",
            max_bytes=max_bytes * _RAW_SLACK,
        )
        if tail.first_cursor != first.first_cursor:
            return []
        lines, _ = parse_lines(
            tail.text,
            self._zone,
            start_ns=pass_ns,
            max_line_bytes=max_line_bytes,
            max_bytes=max_bytes,
        )
        return lines

    async def read_logs(
        self,
        container_id: str,
        *,
        since_ns: int,
        until_ns: int | None,
        tail: int,
        max_line_bytes: int,
    ) -> LogRead:
        if not _TARGET.fullmatch(container_id):
            raise ContainerGone
        path = _log_path(container_id)
        tail = min(max(tail, 1), VIEW_ENTRIES)
        if tail == 1:
            read = await self._newest(path, _MAX_VIEW_BYTES)
        else:
            read = await self._client.get_text(
                path, f"entries=:-{tail - 1}:{tail}", max_bytes=_MAX_VIEW_BYTES
            )
        if read.status == httpx.codes.NOT_FOUND:
            raise ContainerGone
        # A tail starts wherever the count fell, often inside a traceback whose lines carry no
        # time: they are as old as the first line that does, not as the read.
        lines, _ = parse_lines(
            read.text,
            self._zone,
            start_ns=self._clock(),
            max_line_bytes=max_line_bytes,
            lead_from_first=True,
        )
        reached_start = any(line.ts_ns <= since_ns for line in lines)
        kept = [
            line
            for line in lines
            if line.ts_ns > since_ns and (until_ns is None or line.ts_ns <= until_ns)
        ]
        if reached_start or read.first_cursor is None:
            return LogRead(kept, read.cut)
        # One entry further back is the same entry only when the read began at the oldest.
        further = await self._client.get_text(
            path, f"entries=:-{tail}:1", max_bytes=_MAX_VIEW_BYTES
        )
        return LogRead(kept, read.cut or further.first_cursor != read.first_cursor)


def _version(info: object) -> str:
    return _str(info.get("version"))[:100] if isinstance(info, dict) else ""
