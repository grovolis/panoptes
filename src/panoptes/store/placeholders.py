"""The numbers that stand for addresses and hostnames in what a model is sent, kept in the
database so that a value has the same one in every request and every pass, with when each was
last used, so that housekeeping can forget those no request has needed for a long time."""

from collections.abc import Iterable

from sqlalchemy import func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import placeholders

# Every value an attacker can make a log mention is a row, so the table is bounded, and past it a
# request is not sent at all rather than sent with the value in clear.
MAX_PLACEHOLDERS = 100_000

# Well inside SQLite's limit on the parameters of one statement.
_CHUNK = 500
# A number taken by a concurrent assignment is found on the next attempt, which reads the
# maximum again inside the write lock, so one retry is enough and the rest is margin.
_ATTEMPTS = 5

Key = tuple[str, str]


class TooManyPlaceholders(Exception):
    def __init__(self) -> None:
        super().__init__("The table of placeholders is full.")


async def load_placeholders(conn: AsyncConnection, values: Iterable[Key]) -> dict[Key, int]:
    """The numbers already given to these (kind, value) pairs; the others are left out."""
    found: dict[Key, int] = {}
    for kind, names in _by_kind(values).items():
        for start in range(0, len(names), _CHUNK):
            chunk = names[start : start + _CHUNK]
            rows = await conn.execute(
                select(placeholders.c.value, placeholders.c.number).where(
                    placeholders.c.kind == kind, placeholders.c.value.in_(chunk)
                )
            )
            for value, number in rows:
                found[(kind, value)] = number
    return found


def _by_kind(values: Iterable[Key]) -> dict[str, list[str]]:
    by_kind: dict[str, list[str]] = {}
    for kind, value in dict.fromkeys(values):
        by_kind.setdefault(kind, []).append(value)
    return by_kind


async def touch_placeholders(conn: AsyncConnection, values: Iterable[Key], now_ms: int) -> None:
    """Record that these pairs were used at `now_ms`, in the caller's transaction."""
    for kind, names in _by_kind(values).items():
        for start in range(0, len(names), _CHUNK):
            await conn.execute(
                update(placeholders)
                .where(
                    placeholders.c.kind == kind,
                    placeholders.c.value.in_(names[start : start + _CHUNK]),
                )
                .values(last_used_ms=now_ms)
            )


async def _highest(conn: AsyncConnection) -> dict[str, int]:
    rows = await conn.execute(
        select(placeholders.c.kind, func.max(placeholders.c.number)).group_by(placeholders.c.kind)
    )
    return {kind: number for kind, number in rows}


async def placeholder_count(conn: AsyncConnection) -> int:
    return (await conn.execute(select(func.count()).select_from(placeholders))).scalar_one()


async def assign_placeholders(
    conn: AsyncConnection, new: Iterable[Key], *, now_ms: int
) -> dict[Key, int]:
    """The number of every pair given, giving the next one in its kind to those without, used
    at `now_ms`. It runs in the caller's transaction and is safe against another one doing the
    same: an insert that loses a race is ignored and the pair read again, so that two requests
    agree on a number."""
    wanted = list(dict.fromkeys(new))
    result = await load_placeholders(conn, wanted)
    for _ in range(_ATTEMPTS):
        missing = [pair for pair in wanted if pair not in result]
        if not missing:
            return result
        if await placeholder_count(conn) + len(missing) > MAX_PLACEHOLDERS:
            raise TooManyPlaceholders
        highest = await _highest(conn)
        for kind, value in missing:
            highest[kind] = highest.get(kind, 0) + 1
            await conn.execute(
                sqlite_insert(placeholders)
                .values(kind=kind, value=value, number=highest[kind], last_used_ms=now_ms)
                .on_conflict_do_nothing()
            )
        result.update(await load_placeholders(conn, missing))
    raise RuntimeError("Placeholder numbers kept being taken by another request.")
