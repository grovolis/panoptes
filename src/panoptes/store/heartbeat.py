"""The outside monitor's address, sealed like a channel's, and how its pings have gone."""

import json
from dataclasses import asdict, dataclass, replace

from sqlalchemy import Text, cast, delete, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.crypto import SecretBox
from panoptes.db.schema import settings
from panoptes.store.secrets import delete_secret, put_secret
from panoptes.store.settings import lock_settings, set_setting

SECRET = "heartbeat_url"  # noqa: S105  (the name it is sealed under)
STATE = "heartbeat.state"
# What a failed ping can be, each with its sentence in `notify/heartbeat.py`.
PROBLEMS = ("unreachable", "timeout", "redirect", "status")


@dataclass(frozen=True)
class HeartbeatState:
    last_ms: int | None = None
    ok: bool | None = None
    problem: str | None = None
    # The failed pings since the last one that was answered.
    failures: int = 0
    # When the current run of failures began, which names its notice.
    failing_since_ms: int | None = None


def _whole(value: object) -> bool:
    # A bool is an int to Python, but not a time.
    return type(value) is int


def _parsed(raw: str | None) -> HeartbeatState:
    try:
        value = None if raw is None else json.loads(raw)
    except ValueError, RecursionError:
        return HeartbeatState()
    if not isinstance(value, dict) or set(value) != set(HeartbeatState.__dataclass_fields__):
        return HeartbeatState()
    last_ms, ok, problem = value["last_ms"], value["ok"], value["problem"]
    failures, since = value["failures"], value["failing_since_ms"]
    if (
        (last_ms is not None and not _whole(last_ms))
        or (ok is not None and not isinstance(ok, bool))
        or (problem is not None and problem not in PROBLEMS)
        or not _whole(failures)
        or failures < 0
        or (since is not None and not _whole(since))
    ):
        return HeartbeatState()
    return HeartbeatState(last_ms, ok, problem, failures, since)


async def read_state(conn: AsyncConnection) -> HeartbeatState:
    """The default when there is none, or when the row is not one Panoptes wrote."""
    # As text, so that a row which is not JSON reads as the default rather than raising.
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == STATE))
    ).scalar()
    return _parsed(raw)


async def record_ping(
    conn: AsyncConnection, now_ms: int, problem: str | None, *, test: bool = False
) -> HeartbeatState:
    """Record a ping that was answered (`problem` None) or failed, and return the new state. A
    test ping is shown like any other but leaves the streak alone, so that the owner's tests
    neither raise the "Heartbeat failing" notice nor end the run a pass's pings are in."""
    await lock_settings(conn)
    if test:
        current = await read_state(conn)
        recorded = replace(current, last_ms=now_ms, ok=problem is None, problem=problem)
    elif problem is None:
        recorded = HeartbeatState(last_ms=now_ms, ok=True)
    else:
        current = await read_state(conn)
        recorded = HeartbeatState(
            last_ms=now_ms,
            ok=False,
            problem=problem,
            failures=current.failures + 1,
            failing_since_ms=(
                now_ms if current.failing_since_ms is None else current.failing_since_ms
            ),
        )
    await set_setting(conn, STATE, asdict(recorded))
    return recorded


async def store_url(conn: AsyncConnection, box: SecretBox, url: str, now_ms: int) -> None:
    """Keep a new address. How the last one's pings went says nothing about it, so its record
    goes."""
    await put_secret(conn, box, SECRET, url, now_ms)
    await conn.execute(delete(settings).where(settings.c.key == STATE))


async def clear(conn: AsyncConnection) -> None:
    """Forget the address and its record, in the caller's transaction."""
    await delete_secret(conn, SECRET)
    await conn.execute(delete(settings).where(settings.c.key == STATE))
