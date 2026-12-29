"""The hosts that depend on other hosts: what the owner set on the Tuning page or accepted from a
suggestion, read as pairs by the rule of stories and listed by name for the page."""

from dataclasses import dataclass

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import dependencies, sources
from panoptes.store.settings import lock_settings

# Far more than a small setup has, and a bound on what the rule of stories is handed.
MAX_DEPENDENCIES = 200


@dataclass(frozen=True)
class Dependency:
    id: int
    source_id: int
    source: str
    on_source_id: int
    on_source: str
    origin: str
    created_ms: int


class Refused(Exception):
    """A dependency the store will not keep, with the sentence that says why."""


async def pairs(conn: AsyncConnection) -> frozenset[tuple[int, int]]:
    """Every dependency as (dependent, depended on)."""
    d = dependencies.c
    rows = await conn.execute(select(d.source_id, d.on_source_id))
    return frozenset((row.source_id, row.on_source_id) for row in rows)


async def every(conn: AsyncConnection) -> list[Dependency]:
    """Every dependency, by the dependent host's name and then the other's."""
    d = dependencies.c
    on = sources.alias("on_source")
    rows = await conn.execute(
        select(
            d.id,
            d.source_id,
            sources.c.name.label("source"),
            d.on_source_id,
            on.c.name.label("on_source"),
            d.origin,
            d.created_ms,
        )
        .join(sources, sources.c.id == d.source_id)
        .join(on, on.c.id == d.on_source_id)
        .order_by(sources.c.name, on.c.name, d.id)
    )
    return [Dependency(*row) for row in rows]


async def add(
    conn: AsyncConnection,
    source_id: int,
    on_source_id: int,
    now_ms: int,
    *,
    origin: str = "owner",
    suggestion_id: int | None = None,
) -> int:
    """Keep that `source_id` depends on `on_source_id`, refusing what cannot be one."""
    # The unique index covers one direction only, so the reverse one and the cap are checked
    # against what no other request can then add to.
    await lock_settings(conn)
    if source_id == on_source_id:
        raise Refused("A host cannot depend on itself.")
    known = set(
        (
            await conn.execute(
                select(sources.c.id).where(sources.c.id.in_([source_id, on_source_id]))
            )
        ).scalars()
    )
    if known != {source_id, on_source_id}:
        raise Refused("No such host.")
    current = await pairs(conn)
    if (source_id, on_source_id) in current:
        raise Refused("That dependency is already there.")
    if (on_source_id, source_id) in current:
        raise Refused("The other host already depends on this one.")
    if len(current) >= MAX_DEPENDENCIES:
        raise Refused(f"There are already {MAX_DEPENDENCIES} dependencies. Remove one first.")
    result = await conn.execute(
        insert(dependencies)
        .values(
            source_id=source_id,
            on_source_id=on_source_id,
            origin=origin,
            suggestion_id=suggestion_id,
            created_ms=now_ms,
        )
        .returning(dependencies.c.id)
    )
    return int(result.scalar_one())


async def remove(conn: AsyncConnection, dependency_id: int) -> bool:
    result = await conn.execute(delete(dependencies).where(dependencies.c.id == dependency_id))
    return bool(result.rowcount)


async def remove_pair(conn: AsyncConnection, source_id: int, on_source_id: int) -> bool:
    d = dependencies.c
    result = await conn.execute(
        delete(dependencies).where(d.source_id == source_id, d.on_source_id == on_source_id)
    )
    return bool(result.rowcount)
