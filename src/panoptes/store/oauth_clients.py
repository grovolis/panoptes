"""The OAuth clients the hub keeps: connectors the owner makes, and clients that registered
themselves while the owner allowed it; and removing either with all it let in."""

import json
import re
import secrets
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import (
    ColumnElement,
    delete,
    exists,
    func,
    insert,
    literal,
    literal_column,
    select,
    true,
    update,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import grants, oauth_clients, oauth_codes, settings
from panoptes.store.grants import Rotation, revoke_client

ClientKind = Literal["connector", "document", "registered"]

# Public, as a client id is: it is pasted into a connector's settings and shown on the consent
# page. Its own shape, so that it can be told from a document's address without a lookup.
CONNECTOR_ID = re.compile(r"connector-[0-9a-f]{32}")
# A registered client's, so that one can never pass for a connector the owner made.
REGISTERED_ID = re.compile(r"registered-[0-9a-f]{32}")
# Enough for the few assistants an owner connects at once; past it a stranger registering in a
# loop is refused rather than filling the table.
MAX_REGISTERED = 20
# A registration nothing was ever granted to goes after a day: long enough to finish signing in,
# short enough that strangers' registrations do not keep the cap filled.
UNUSED_MS = 86_400_000
REGISTRATION_KEY = "oauth.registration"


@dataclass(frozen=True)
class StoredClient:
    client_id: str
    kind: ClientKind
    name: str
    redirect_uris: tuple[str, ...]
    created_ms: int
    last_used_ms: int | None


_COLUMNS = (
    oauth_clients.c.client_id,
    oauth_clients.c.kind,
    oauth_clients.c.name,
    oauth_clients.c.redirect_uris,
    oauth_clients.c.created_ms,
    oauth_clients.c.last_used_ms,
)


def _client(row: Any) -> StoredClient:
    return StoredClient(
        client_id=row.client_id,
        kind=row.kind,
        name=row.name,
        redirect_uris=tuple(row.redirect_uris),
        created_ms=row.created_ms,
        last_used_ms=row.last_used_ms,
    )


def is_connector_id(client_id: str) -> bool:
    return CONNECTOR_ID.fullmatch(client_id) is not None


def is_registered_id(client_id: str) -> bool:
    return REGISTERED_ID.fullmatch(client_id) is not None


async def registration_open(conn: AsyncConnection) -> bool:
    """Whether the owner lets clients register themselves; off unless turned on."""
    found = (
        await conn.execute(select(settings.c.value).where(settings.c.key == REGISTRATION_KEY))
    ).scalar()
    return found is True


async def set_registration(conn: AsyncConnection, *, on: bool) -> None:
    statement = sqlite_insert(settings).values(key=REGISTRATION_KEY, value=on)
    await conn.execute(
        statement.on_conflict_do_update(
            index_elements=[settings.c.key], set_={"value": statement.excluded.value}
        )
    )


def _unused(now_ms: int) -> ColumnElement[bool]:
    """A registered client past its day with no grant ever made through it, and no code the
    owner allowed it still waiting to be exchanged."""
    made = exists().where(grants.c.client_id == oauth_clients.c.client_id)
    waiting = exists().where(
        (oauth_codes.c.client_id == oauth_clients.c.client_id) & (oauth_codes.c.expires_ms > now_ms)
    )
    return (
        (oauth_clients.c.kind == "registered")
        & (oauth_clients.c.created_ms <= now_ms - UNUSED_MS)
        & ~made
        & ~waiting
    )


async def forget_unused(conn: AsyncConnection, now_ms: int) -> int:
    """Delete the registrations past their day that nothing was granted to."""
    return (await conn.execute(delete(oauth_clients).where(_unused(now_ms)))).rowcount


type NotRegistered = Literal["off", "full", "taken"]


async def register_client(
    conn: AsyncConnection,
    *,
    name: str,
    redirect_uris: tuple[str, ...],
    now_ms: int,
    reserved: frozenset[str] = frozenset(),
) -> StoredClient | NotRegistered:
    """A registered client, under a new id; or why not: registration is off, as many are
    registered as allowed, or a callback is `reserved` or a connector's, which a stranger's client
    could otherwise use to pass for it. The name and the callbacks' shapes are checked already."""
    # The delete takes the write lock first, so that the switch and the connectors read below
    # cannot change before the insert commits.
    await forget_unused(conn, now_ms)
    if not await registration_open(conn):
        return "off"
    taken = reserved | {uri for c in await list_connectors(conn) for uri in c.redirect_uris}
    if taken & set(redirect_uris):
        return "taken"
    held = (
        select(func.count())
        .select_from(oauth_clients)
        .where(oauth_clients.c.kind == "registered")
        .scalar_subquery()
    )
    values = {
        "client_id": f"registered-{secrets.token_hex(16)}",
        "kind": "registered",
        "name": name,
        "redirect_uris": json.dumps(list(redirect_uris)),
        "created_ms": now_ms,
    }
    # Counted and added in the one statement, so that registrations at once cannot pass the cap.
    chosen = select(*(literal(v).label(k) for k, v in values.items())).where(held < MAX_REGISTERED)
    added = await conn.execute(
        insert(oauth_clients).from_select(list(values), chosen).returning(*_COLUMNS)
    )
    row = added.first()
    return "full" if row is None else _client(row)


async def find_registered(
    conn: AsyncConnection, client_id: str, *, now_ms: int | None = None
) -> StoredClient | None:
    """A registered client by its id; with `now_ms`, not one whose unused day is up."""
    if not is_registered_id(client_id):
        return None
    usable = true() if now_ms is None else ~_unused(now_ms)
    row = (
        await conn.execute(
            select(*_COLUMNS).where(
                oauth_clients.c.client_id == client_id,
                oauth_clients.c.kind == "registered",
                usable,
            )
        )
    ).first()
    return None if row is None else _client(row)


async def list_registered(conn: AsyncConnection) -> list[StoredClient]:
    rows = await conn.execute(
        select(*_COLUMNS)
        .where(oauth_clients.c.kind == "registered")
        .order_by(oauth_clients.c.created_ms, literal_column("oauth_clients.rowid"))
    )
    return [_client(row) for row in rows]


async def create_connector(
    conn: AsyncConnection, *, name: str, redirect_uris: tuple[str, ...], now_ms: int
) -> StoredClient:
    """A connector client, under a new id; the name and the callbacks are checked already."""
    row = (
        await conn.execute(
            oauth_clients.insert()
            .values(
                client_id=f"connector-{secrets.token_hex(16)}",
                kind="connector",
                name=name,
                redirect_uris=list(redirect_uris),
                created_ms=now_ms,
            )
            .returning(*_COLUMNS)
        )
    ).one()
    return _client(row)


async def find_connector(conn: AsyncConnection, client_id: str) -> StoredClient | None:
    if not is_connector_id(client_id):
        return None
    row = (
        await conn.execute(
            select(*_COLUMNS).where(
                oauth_clients.c.client_id == client_id, oauth_clients.c.kind == "connector"
            )
        )
    ).first()
    return None if row is None else _client(row)


async def list_connectors(conn: AsyncConnection) -> list[StoredClient]:
    rows = await conn.execute(
        select(*_COLUMNS)
        .where(oauth_clients.c.kind == "connector")
        # In the order made, which a random id would not keep within one millisecond.
        .order_by(oauth_clients.c.created_ms, literal_column("oauth_clients.rowid"))
    )
    return [_client(row) for row in rows]


async def remove_client(
    conn: AsyncConnection, client_id: str, now_ms: int, *, rotation: Rotation
) -> bool:
    """Forget a connector or a registered client, ending every grant made through it and every
    code it has not exchanged yet, in the one transaction; False if there was no such client."""
    found = await find_connector(conn, client_id) or await find_registered(conn, client_id)
    if found is None:
        return False
    await revoke_client(conn, client_id, now_ms, rotation=rotation)
    await conn.execute(delete(oauth_codes).where(oauth_codes.c.client_id == client_id))
    await conn.execute(delete(oauth_clients).where(oauth_clients.c.client_id == client_id))
    return True


async def touch_client(conn: AsyncConnection, client_id: str, now_ms: int) -> None:
    """Note a connector client's use, for the Access page; a client known by its document has no
    row to note it in."""
    await conn.execute(
        update(oauth_clients)
        .where(oauth_clients.c.client_id == client_id)
        .values(last_used_ms=now_ms)
    )
