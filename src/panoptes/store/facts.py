from collections.abc import AsyncIterator, Collection, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.db.schema import facts, sources, streams
from panoptes.pipeline.redact import Redactor
from panoptes.triage.response import tidy

MAX_TEXT = 300
MAX_FACTS = 100
# What one request may carry of them, measured on the stored text, so that the build that gathers
# a request's facts and the one that sends them choose the same ones.
FACTS_BYTES = 2048

EMPTY = "Write the fact first."
TOO_LONG = "A fact can be at most 300 characters."
HOLDS_SECRET = (
    "This fact holds what looks like a key or a secret, so it was not saved. Remove it first."  # noqa: S105  (a sentence)
)
FULL = "There are already 100 facts. Remove one first."

OWNER = "owner"
SUGGESTION = "suggestion"


@dataclass(frozen=True)
class Fact:
    id: int
    # Both None for a fact about the whole hub. A stream's fact keeps its source as well.
    source_id: int | None
    stream_id: int | None
    text: str
    created_ms: int
    # `owner` or `suggestion`.
    origin: str
    suggestion_id: int | None
    last_used_ms: int | None
    counted_from_ms: int


@dataclass(frozen=True)
class NamedFact:
    fact: Fact
    scope: Literal["hub", "source", "stream"]
    # The stream's name, the source's for a source's fact, and None for the hub's.
    name: str | None
    # The source's name, None for the hub's.
    host: str | None


def normalised(text: str) -> str:
    return " ".join(text.lower().split())


def cleaned(text: str) -> str:
    # Not cut: a text that is too long once cleaned is refused, never kept in part.
    return tidy(text, len(text) + 1)


def owner_problem(text: str) -> str | None:
    """What is wrong with a fact's text short of the stored keys, which only the database can be
    searched for: a sentence, never the text."""
    tidied = cleaned(text)
    if not tidied:
        return EMPTY
    if len(tidied) > MAX_TEXT:
        return TOO_LONG
    if Redactor().redact(tidied) != tidied:
        return HOLDS_SECRET
    return None


def _checked(text: str) -> str:
    problem = owner_problem(text)
    if problem is not None:
        raise ValueError(problem)
    return cleaned(text)


async def count(conn: AsyncConnection) -> int:
    return int(await conn.scalar(select(func.count()).select_from(facts)) or 0)


async def text_problem(conn: AsyncConnection, box: SecretBox, text: str) -> str | None:
    """What refuses the owner's text for a fact, as a sentence that never repeats it: its own
    problem, or a key stored for a preset, searched as the text would be stored, so that a key
    split by what cleaning removes is still found."""
    # Imported here, since the model's store reads facts.
    from panoptes.store.model import holds_stored_key

    problem = owner_problem(text)
    if problem is None and await holds_stored_key(conn, box, cleaned(text)):
        problem = HOLDS_SECRET
    return problem


@asynccontextmanager
async def write_locked(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """A transaction that holds SQLite's writer lock from its start, so that the count an add
    checks is still the count when it inserts."""
    async with engine.connect() as conn, conn.begin():
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        yield conn


async def add(
    conn: AsyncConnection,
    *,
    text: str,
    source_id: int | None = None,
    stream_id: int | None = None,
    now_ms: int,
    origin: str = OWNER,
    suggestion_id: int | None = None,
) -> int:
    """The id of the new fact.

    The count against MAX_FACTS is read and then inserted, so it is exact only when the caller
    holds the write lock (BEGIN IMMEDIATE); without it two adds could both pass at 99.
    """
    if origin not in (OWNER, SUGGESTION):
        raise ValueError("A fact's origin is the owner or a suggestion.")
    tidied = _checked(text)
    if stream_id is not None:
        found = await conn.scalar(select(streams.c.source_id).where(streams.c.id == stream_id))
        if found is None:
            raise ValueError("That stream is not there.")
        if source_id is not None and source_id != found:
            raise ValueError("That stream belongs to another source.")
        source_id = int(found)
    elif (
        source_id is not None
        and await conn.scalar(select(sources.c.id).where(sources.c.id == source_id)) is None
    ):
        raise ValueError("That source is not there.")
    if await count(conn) >= MAX_FACTS:
        raise ValueError(FULL)
    created = await conn.execute(
        insert(facts)
        .values(
            source_id=source_id,
            stream_id=stream_id,
            text=tidied,
            created_ms=now_ms,
            origin=origin,
            suggestion_id=suggestion_id,
            counted_from_ms=now_ms,
        )
        .returning(facts.c.id)
    )
    return int(created.scalar_one())


async def edit(conn: AsyncConnection, fact_id: int, text: str) -> bool:
    tidied = _checked(text)
    # The owner's words now, whoever first wrote it, as a pin set by hand is.
    result = await conn.execute(
        update(facts).where(facts.c.id == fact_id).values(text=tidied, origin=OWNER)
    )
    return result.rowcount > 0


async def remove(conn: AsyncConnection, fact_id: int) -> bool:
    result = await conn.execute(delete(facts).where(facts.c.id == fact_id))
    return result.rowcount > 0


async def remove_suggested(
    conn: AsyncConnection, fact_id: int, suggestion_id: int, text: object
) -> bool:
    """Remove a fact an accepted suggestion added, only while it is as that suggestion added it:
    one the owner has edited is theirs (`edit` makes it so) and stays."""
    result = await conn.execute(
        delete(facts).where(
            facts.c.id == fact_id,
            facts.c.origin == SUGGESTION,
            facts.c.suggestion_id == suggestion_id,
            facts.c.text == text,
        )
    )
    return result.rowcount > 0


async def all_facts(conn: AsyncConnection) -> list[Fact]:
    rows = await conn.execute(select(facts).order_by(facts.c.id))
    return [Fact(**row._mapping) for row in rows]


async def listing(conn: AsyncConnection) -> list[NamedFact]:
    """Every fact with what it is about, for showing to the owner: the hub's first, then each
    source's, then each stream's, by id."""
    rows = await conn.execute(
        select(
            facts,
            streams.c.name.label("stream_name"),
            sources.c.name.label("host"),
        )
        .select_from(
            facts.outerjoin(streams, streams.c.id == facts.c.stream_id).outerjoin(
                sources, sources.c.id == facts.c.source_id
            )
        )
        .order_by(facts.c.id)
    )
    found: list[NamedFact] = []
    for row in rows:
        values = dict(row._mapping)
        stream_name, host = values.pop("stream_name"), values.pop("host")
        fact = Fact(**values)
        if fact.stream_id is not None:
            found.append(NamedFact(fact, "stream", stream_name, host))
        elif fact.source_id is not None:
            found.append(NamedFact(fact, "source", host, host))
        else:
            found.append(NamedFact(fact, "hub", None, None))
    order = {"hub": 0, "source": 1, "stream": 2}
    return sorted(found, key=lambda named: order[named.scope])


async def exists_same(
    conn: AsyncConnection, text: str, source_id: int | None, stream_id: int | None
) -> bool:
    """Whether the scope holds a fact that reads the same, ignoring case and spacing. Compared in
    Python, since SQLite folds the case of ASCII only."""
    scope = (
        facts.c.source_id.is_(None) if source_id is None else facts.c.source_id == source_id,
        facts.c.stream_id.is_(None) if stream_id is None else facts.c.stream_id == stream_id,
    )
    wanted = normalised(text)
    rows = await conn.execute(select(facts.c.text).where(*scope))
    return any(normalised(row.text) == wanted for row in rows)


async def mark_used(conn: AsyncConnection, fact_ids: Collection[int], now_ms: int) -> None:
    if not fact_ids:
        return
    await conn.execute(update(facts).where(facts.c.id.in_(fact_ids)).values(last_used_ms=now_ms))


def chosen(
    facts: Sequence[Fact], source_id: int, stream_id: int | None, limit: int = FACTS_BYTES
) -> list[Fact]:
    """The facts one request carries: the stream's, then the source's, then the hub's. Within a
    scope the owner's come first, then the oldest. A fact goes in whole or not at all, and one that
    does not fit is skipped so that a smaller one after it may still go in."""

    def scope(fact: Fact) -> int | None:
        if fact.stream_id is not None:
            return 0 if fact.stream_id == stream_id else None
        if fact.source_id is not None:
            return 1 if fact.source_id == source_id else None
        return 2

    ranked = sorted(
        (
            (rank, fact.origin != OWNER, fact.created_ms, fact.id, fact)
            for fact in facts
            if (rank := scope(fact)) is not None
        ),
        key=lambda item: item[:4],
    )
    left = limit
    found: list[Fact] = []
    for *_, fact in ranked:
        size = len(fact.text.encode())
        if size <= left:
            found.append(fact)
            left -= size
    return found
