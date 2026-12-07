"""The made-up hosts' own logs, which the Logs page reads from its source when asked, as it would
from Docker or Home Assistant. Nothing here is stored: each read writes the lines the stream would
hold, the same for the same moment, at the stream's lines an hour and with the lines of its
issues at their times. A service's ordinary lines carry a level as its logger would write one,
so that the page has levels to show and to filter by. Every line is synthetic."""

import hashlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from panoptes.pipeline.observations import Observation
from panoptes.pipeline.types import RawLine
from panoptes.sources.base import (
    ContainerGone,
    LogBatch,
    LogRead,
    Source,
    SourceUnreachable,
    StreamInfo,
)
from scene import Scene, _at, _digest, _Stream, _Told, _told
from seed import MIN

_NS = 1_000_000
_HOUR_NS = 3_600_000 * _NS
# A read reaches back no further than this: the hub asks for at most seven days.
_KEPT_MS = 7 * 86_400_000

# No "sessions": Postgres quotes the table before its value, which redaction reads as a session
# token.
_TABLES = ("invoices", "customers", "orders", "events")
_PATHS = ("invoices", "customers/412", "health", "search", "export/status")
_ROOMS = ("office", "hall", "kitchen", "stairs", "workshop")


def _pick(key: str, choices: tuple[str, ...]) -> str:
    return choices[_number(key) % len(choices)]


def _number(key: str) -> int:
    return int.from_bytes(hashlib.blake2b(key.encode(), digest_size=8).digest())


def _fraction(key: str) -> float:
    return _number(key) / 2**64


# What a line says, from a key that is the same for the same line.
Say = Callable[[str], str]


@dataclass(frozen=True)
class _Steady:
    say: Say
    # Of the stream's lines an hour.
    share: float
    # Minutes before now it logs between, for one that does not log all the time.
    between: tuple[int, int] | None = None


def _n(key: str, low: int, high: int) -> int:
    return low + _number(key) % (high - low)


_SAYINGS: dict[str, tuple[_Steady, ...]] = {
    "db-1/postgres": (
        _Steady(
            lambda k: "INFO: connection authorized: user=app database=prod application_name=web",
            0.955,
        ),
        _Steady(
            lambda k: (
                f'INFO: automatic vacuum of table "prod.public.{_pick(k, _TABLES)}": '
                f"index scans: {_n(k + 'n', 2, 900)}"
            ),
            0.015,
        ),
        _Steady(
            lambda k: (
                f"INFO: checkpoint complete: wrote {_n(k, 2, 900)} buffers "
                f"({_n(k + 'p', 2, 90)}%); write={_n(k + 'w', 2000, 3400)}.{_n(k, 100, 999)} ms"
            ),
            0.008,
        ),
        _Steady(
            lambda k: (
                f'INFO: temporary file: path "base/pgsql_tmp/pgsql_tmp{_n(k, 100, 999)}.'
                f'{_n(k + "x", 2, 90)}", size {_n(k + "s", 2, 900)}'
            ),
            0.006,
            (0, 93),
        ),
        _Steady(
            # A slow query as the issue's sample has it, which carries no level: text, never run.
            lambda k: (
                f"duration: {_n(k, 2000, 3400)}.{_n(k + 'f', 100, 999)} ms  statement: "  # noqa: S608
                "SELECT * FROM invoices WHERE ..."
            ),
            0.021,
            (337, 527),
        ),
    ),
    "db-1/backup": (_Steady(lambda k: f"INFO copied {_n(k, 2, 900)} MB of 48210 MB", 1.0),),
    "web-1/app": (
        _Steady(lambda k: f"[info] GET /api/{_pick(k, _PATHS)} 200 {_n(k + 'm', 2, 300)} ms", 0.93),
        _Steady(lambda k: f"[info] user {_n(k, 100, 999)} signed in", 0.06),
        _Steady(
            lambda k: f"[warn] slow request: POST /api/export took {_n(k, 2000, 3400)} ms", 0.01
        ),
    ),
    "Home Assistant/core": (
        _Steady(
            lambda k: (
                "INFO (MainThread) [homeassistant.components.zha] Device "
                f"{_pick(k, _ROOMS)}_sensor_{_n(k + 'd', 2, 90)} announced itself"
            ),
            0.8,
        ),
        _Steady(
            lambda k: (
                "DEBUG (MainThread) [homeassistant.components.weather] Finished fetching "
                f"weather data in 0.{_n(k, 100, 999)} s"
            ),
            0.2,
        ),
    ),
}


def _generic(name: str) -> tuple[_Steady, ...]:
    return (
        _Steady(lambda k: f"INFO {name}: handled {_n(k, 2, 900)} requests", 0.7),
        _Steady(lambda k: f"DEBUG {name}: health check passed in {_n(k, 2, 90)} ms", 0.3),
    )


def _exact(now_ms: int, place: str, told: _Told) -> list[tuple[int, str]]:
    """The lines of the stream's issues at their times, and the disk's hourly warning, which the
    disk issue's lines are two of, on a day that has it."""
    found = [
        (_at(now_ms, moment) * _NS, text)
        for issue in told.issues
        if issue.place == place
        for moment, text in issue.lines
    ]
    if place == "db-1/postgres" and any(issue.name == "disk" for issue in told.issues):
        for moment, pct in (("19:38:05", 91), ("20:38:03", 92)):
            found.append(
                (_at(now_ms, moment) * _NS, f"WARNING: disk usage on /var/lib/postgresql at {pct}%")
            )
    return found


class SceneLogs:
    """One made-up host's logs, read as the logs view reads a source. It lists no streams and is
    never read by a pass: the scene's hub runs without its schedule."""

    def __init__(self, host: str, now_ms: int, told: _Told) -> None:
        self._now_ms = now_ms
        self._told = told
        self._places: dict[str, tuple[str, _Stream]] = {}
        for place, spec in told.places.items():
            if place.split("/")[0] != host:
                continue
            container = spec.target if spec.target is not None else _digest(f"{place} container")
            self._places[container] = (place, spec)

    def _span(self, spec: _Stream) -> tuple[int, int]:
        """When the stream logs, in nanoseconds: up to its last line, and for a daily job only
        while tonight's run goes on."""
        end = _at(self._now_ms, spec.last) * _NS
        start = (self._now_ms - _KEPT_MS) * _NS
        if spec.job is not None:
            start = _at(self._now_ms, spec.job[0]) * _NS
        return start, end

    def _lines(self, place: str, spec: _Stream, since_ns: int, until_ns: int) -> Iterator[RawLine]:
        start, end = self._span(spec)
        low, high = max(since_ns, start), min(until_ns, end)
        now_ns = self._now_ms * _NS
        for at, text in _exact(self._now_ms, place, self._told):
            if since_ns < at <= until_ns:
                yield RawLine(at, text)
        if low >= high:
            return
        for i, steady in enumerate(_SAYINGS.get(place, _generic(spec.name))):
            rate = spec.rate * steady.share
            if rate <= 0:
                continue
            first, last = low, high
            if steady.between is not None:
                first = max(first, now_ns - steady.between[1] * MIN * _NS)
                last = min(last, now_ns - steady.between[0] * MIN * _NS)
            step = int(_HOUR_NS / rate)
            for k in range(first // step, last // step + 1):
                key = f"{place}:{i}:{k}"
                at = k * step + int(_fraction(key) * step)
                if first < at <= last:
                    yield RawLine(at, steady.say(key))

    async def read_logs(
        self,
        container_id: str,
        *,
        since_ns: int,
        until_ns: int | None,
        tail: int,
        max_line_bytes: int,
    ) -> LogRead:
        found = self._places.get(container_id)
        if found is None:
            raise ContainerGone(container_id)
        place, spec = found
        end = self._now_ms * _NS if until_ns is None else until_ns
        lines = sorted(self._lines(place, spec, since_ns, end), key=lambda line: line.ts_ns)
        return LogRead(lines=lines[-tail:], cut=len(lines) > tail)

    async def list_streams(self) -> list[StreamInfo]:
        return []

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
        raise SourceUnreachable("The scene's hosts are never read by a pass.")

    async def health(self) -> list[Observation]:
        return []

    async def aclose(self) -> None:
        return None


def scene_sources(scene: Scene, now_ms: int) -> dict[int, Source]:
    """Each made-up host's logs, by its source's id, for the hub's logs view."""
    told = _told(scene.day)
    return {source_id: SceneLogs(host, now_ms, told) for host, source_id in scene.sources.items()}
