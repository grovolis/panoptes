"""The OAuth clients the owner makes for connectors, and removing one with all it let in."""

import re
import secrets
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import delete, literal_column, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import oauth_clients, oauth_codes
from panoptes.store.grants import Rotation, revoke_client

ClientKind = Literal["connector", "document", "registered"]

# Public, as a client id is: it is pasted into a connector's settings and shown on the consent
# page. Its own shape, so that it can be told from a document's address without a lookup.
CONNECTOR_ID = re.compile(r"connector-[0-9a-f]{32}")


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


async def remove_connector(
    conn: AsyncConnection, client_id: str, now_ms: int, *, rotation: Rotation
) -> bool:
    """Forget a connector client, ending every grant made through it and every code it has not
    exchanged yet, in the one transaction; False if there was no such client."""
    if await find_connector(conn, client_id) is None:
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
