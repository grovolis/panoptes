import contextlib
import ipaddress
import logging
import os
import re
import secrets
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import ColumnElement, delete, func, select, true, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.auth.grants import (
    Audience,
    Privacy,
    Scope,
    new_access_token,
    new_owner_token,
    new_refresh_token,
)
from panoptes.auth.sessions import TOUCH_EVERY_MS, token_hash
from panoptes.db.schema import (
    channels,
    grant_tokens,
    grants,
    mcp_audit,
    oauth_codes,
    settings,
    suggestions,
)
from panoptes.pipeline.redact import Redactor

logger = logging.getLogger(__name__)

GrantKind = Literal["token", "oauth"]
MAX_NAME = 60
# A refresh token is only ever exchanged at the token endpoint, never presented to `/mcp`.
_BEARER_TYPES = ("owner", "access")
_DAY_MS = 86_400_000
# A grant made through OAuth lasts a year at most, and ends after 90 days without a refresh.
OAUTH_EXPIRY_MS = 365 * _DAY_MS
OAUTH_IDLE_MS = 90 * _DAY_MS
ACCESS_LIFETIME_MS = 3_600_000


@dataclass(frozen=True)
class Grant:
    id: int
    kind: GrantKind
    client_id: str | None
    name: str
    scopes: frozenset[Scope]
    privacy: Privacy
    audience: Audience
    created_ms: int
    last_used_ms: int | None
    last_address: str | None
    expires_ms: int
    idle_expires_ms: int | None
    revoked_ms: int | None


_COLUMNS = (
    grants.c.id,
    grants.c.kind,
    grants.c.client_id,
    grants.c.name,
    grants.c.scopes,
    grants.c.privacy,
    grants.c.audience,
    grants.c.created_ms,
    grants.c.last_used_ms,
    grants.c.last_address,
    grants.c.expires_ms,
    grants.c.idle_expires_ms,
    grants.c.revoked_ms,
)


def _grant(row: Any) -> Grant:
    return Grant(
        id=row.id,
        kind=row.kind,
        client_id=row.client_id,
        name=row.name,
        # A word this version does not know (only a hand edit can store one) raises rather than
        # being dropped, so that every use of the grant fails instead of being judged by a set of
        # scopes the row does not hold.
        scopes=frozenset(Scope(word) for word in row.scopes),
        privacy=row.privacy,
        audience=row.audience,
        created_ms=row.created_ms,
        last_used_ms=row.last_used_ms,
        last_address=row.last_address,
        expires_ms=row.expires_ms,
        idle_expires_ms=row.idle_expires_ms,
        revoked_ms=row.revoked_ms,
    )


async def create_token_grant(
    conn: AsyncConnection,
    *,
    name: str,
    scopes: frozenset[Scope],
    privacy: Privacy,
    audience: Audience,
    expires_ms: int,
    now_ms: int,
) -> tuple[Grant, str]:
    """A grant for an owner-made token, and the token, which is returned here and never again."""
    if Scope.OWNER in scopes:
        raise ValueError("A token the owner makes never holds the owner scope.")
    token = new_owner_token()
    row = (
        await conn.execute(
            grants.insert()
            .values(
                kind="token",
                name=name,
                scopes=sorted(scopes | {Scope.READ}),
                privacy=privacy,
                audience=audience,
                created_ms=now_ms,
                expires_ms=expires_ms,
            )
            .returning(*_COLUMNS)
        )
    ).one()
    await conn.execute(
        grant_tokens.insert().values(
            hash=token_hash(token), grant_id=row.id, type="owner", expires_ms=expires_ms
        )
    )
    return _grant(row), token


async def grant_for_bearer(
    conn: AsyncConnection,
    token: str,
    audience: Audience,
    now_ms: int,
    *,
    address: str | None = None,
) -> Grant | None:
    """The live grant a bearer token belongs to, if it was made for this listener.

    The address the call came from is kept with its last use, and written only when that is; text
    that is not an address is kept as none.
    """
    row = (
        await conn.execute(
            select(*_COLUMNS)
            .join(grant_tokens, grant_tokens.c.grant_id == grants.c.id)
            .where(
                grant_tokens.c.hash == token_hash(token),
                grant_tokens.c.type.in_(_BEARER_TYPES),
                grant_tokens.c.spent_ms.is_(None),
                grant_tokens.c.expires_ms > now_ms,
                grants.c.audience == audience,
                _live(now_ms),
            )
        )
    ).first()
    if row is None:
        return None
    found = _grant(row)
    # As with sessions, so that a busy program does not make every call a database write.
    if found.last_used_ms is not None and now_ms - found.last_used_ms < TOUCH_EVERY_MS:
        return found
    last_address = found.last_address if address is None else _address(address)
    await conn.execute(
        update(grants)
        .where(grants.c.id == found.id)
        .values(last_used_ms=now_ms, last_address=last_address)
    )
    return replace(found, last_used_ms=now_ms, last_address=last_address)


def _address(given: str) -> str | None:
    # The Access page shows it, so only an address is kept, never whatever a client or a proxy
    # wrote in its place.
    try:
        return str(ipaddress.ip_address(given))
    except ValueError:
        return None


def grant_name(value: str) -> str | None:
    """The name as it is stored, or None for one that is refused."""
    name = re.sub(" {2,}", " ", value.strip())
    if not (0 < len(name) <= MAX_NAME and name.isprintable()):
        return None
    # Shown as plain text on the Access page and in an issue's history, so a token or a password
    # pasted into it is refused. An address is the owner's own label for where a program runs.
    if Redactor().redact(name) != name:
        return None
    return name


def live(now_ms: int) -> ColumnElement[bool]:
    """Whether a grant still lets a program in at `now_ms`."""
    return _live(now_ms)


def _live(now_ms: int) -> ColumnElement[bool]:
    return (
        grants.c.revoked_ms.is_(None)
        & (grants.c.expires_ms > now_ms)
        & (grants.c.idle_expires_ms.is_(None) | (grants.c.idle_expires_ms > now_ms))
    )


async def list_grants(conn: AsyncConnection) -> list[Grant]:
    """Every grant, revoked and expired ones among them, in the order they were made."""
    rows = await conn.execute(select(*_COLUMNS).order_by(grants.c.created_ms, grants.c.id))
    return [_grant(row) for row in rows]


async def live_grants(conn: AsyncConnection, now_ms: int) -> list[Grant]:
    """The grants that still let a program in, in the order they were made."""
    rows = await conn.execute(
        select(*_COLUMNS).where(_live(now_ms)).order_by(grants.c.created_ms, grants.c.id)
    )
    return [_grant(row) for row in rows]


async def ended_grants(conn: AsyncConnection, now_ms: int) -> list[Grant]:
    """The grants revoked or expired that programs' calls are still on record for, so that the
    owner can read what each did; the record's own retention decides how long."""
    called = select(mcp_audit.c.grant_id).where(mcp_audit.c.grant_id == grants.c.id).exists()
    rows = await conn.execute(select(*_COLUMNS).where(~_live(now_ms), called))
    return [_grant(row) for row in rows]


async def lock_live(conn: AsyncConnection, grant_id: int, now_ms: int) -> bool:
    """Take the write lock on a grant's row with a write that changes nothing, so that what the
    transaction then reads and writes for the grant is serialised with its revocation; whether the
    grant is still live."""
    locked = await conn.execute(
        update(grants).where(grants.c.id == grant_id, _live(now_ms)).values(id=grants.c.id)
    )
    return locked.rowcount > 0


async def grant_exists(conn: AsyncConnection, grant_id: int) -> bool:
    """Whether a grant was ever made under this id, live or not."""
    found = await conn.execute(select(grants.c.id).where(grants.c.id == grant_id))
    return found.first() is not None


# The epoch is kept twice, in the database and in a file beside it, and every revocation that ends a
# grant turns both. A database put back by hand, or a hub cut off between its commit and the rename,
# leaves the two apart, and the hub's start then ends every grant: a copy can bring back no grant
# that was revoked after it was made.
EPOCH_KEY = "grants.epoch"
EPOCH_FILE = "grants.epoch"


def new_epoch() -> str:
    return secrets.token_hex(16)


async def read_epoch(conn: AsyncConnection) -> str | None:
    found = (
        await conn.execute(select(settings.c.value).where(settings.c.key == EPOCH_KEY))
    ).scalar()
    return found if isinstance(found, str) and found else None


def read_epoch_file(data_dir: Path) -> str | None:
    try:
        found = (data_dir / EPOCH_FILE).read_text(encoding="ascii").strip()
    except OSError, UnicodeDecodeError:
        return None
    return found or None


async def _write_epoch(conn: AsyncConnection, epoch: str) -> None:
    statement = insert(settings).values(key=EPOCH_KEY, value=epoch)
    await conn.execute(
        statement.on_conflict_do_update(
            index_elements=[settings.c.key], set_={"value": statement.excluded.value}
        )
    )


class Rotation:
    """A new epoch, written in a transaction and put under the file's name once it commits.

    Trouble with the file never stops a revocation: the file keeps the old epoch, and the next
    start ends every grant, which is the safe way for it to fail.
    """

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        self._staged: Path | None = None
        self.epoch: str | None = None

    async def rotate(self, conn: AsyncConnection) -> None:
        # Once a transaction, however many grants it ends.
        if self.epoch is not None:
            return
        epoch = new_epoch()
        await _write_epoch(conn, epoch)
        self.stage(epoch)

    def stage(self, epoch: str) -> None:
        """Write the epoch to a file of its own beside the database, for settle() to rename."""
        self.epoch = epoch
        name: str | None = None
        try:
            # A name of its own, so that two revocations side by side never write the same file.
            handle, name = tempfile.mkstemp(dir=self._data_dir, prefix=f"{EPOCH_FILE}.")
            with os.fdopen(handle, "w", encoding="ascii") as file:
                file.write(f"{epoch}\n")
        except OSError as error:
            if name is not None:
                _remove(Path(name))
            logger.warning(
                "The new grants epoch could not be written beside the database (%s); the hub "
                "will end every grant when it next starts.",
                _reason(error),
            )
            return
        self._staged = Path(name)

    def settle(self) -> None:
        # Two processes revoking at once, such as a reset in the container while the hub revokes,
        # can rename in the other order from their commits, leaving the file behind the row: the
        # next start then ends every grant, which fails closed.
        staged, self._staged = self._staged, None
        if staged is None:
            return
        try:
            os.replace(staged, self._data_dir / EPOCH_FILE)
        except OSError as error:
            _remove(staged)
            logger.warning(
                "The new grants epoch could not be put in place (%s); the hub will end every "
                "grant when it next starts.",
                _reason(error),
            )

    def discard(self) -> None:
        staged, self._staged = self._staged, None
        if staged is not None:
            _remove(staged)


def _reason(error: OSError) -> str:
    return (error.strerror or type(error).__name__).lower()


def _sweep_staged(data_dir: Path) -> None:
    # Left by a hub that ended between writing a new epoch and renaming it.
    for leftover in data_dir.glob(f"{EPOCH_FILE}.*"):
        _remove(leftover)


def _remove(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


@asynccontextmanager
async def revoking(
    engine: AsyncEngine, data_dir: Path
) -> AsyncIterator[tuple[AsyncConnection, Rotation]]:
    """A transaction for ending grants in, with the rotation each revocation in it turns.

    The file is renamed only after the commit, so that a revocation rolled back leaves the epoch
    as it was, and one committed but cut off before the rename fails closed.
    """
    rotation = Rotation(data_dir)
    try:
        async with engine.begin() as conn:
            yield conn, rotation
    except BaseException:
        rotation.discard()
        raise
    rotation.settle()


async def check_epoch(engine: AsyncEngine, data_dir: Path, now_ms: int) -> int | None:
    """None when the database and the file beside it hold the same epoch; otherwise every grant
    is ended, a fresh pair is written, and the number ended is returned.

    A new hub, or one upgraded from before grants, has neither and no grant to end, and is
    given its first pair here.
    """
    _sweep_staged(data_dir)
    async with revoking(engine, data_dir) as (conn, rotation):
        stored = await read_epoch(conn)
        if stored is not None and stored == read_epoch_file(data_dir):
            return None
        ended = await revoke_all(conn, now_ms, rotation=rotation)
        await rotation.rotate(conn)
    return ended


async def _end(
    conn: AsyncConnection, which: ColumnElement[bool], now_ms: int, rotation: Rotation
) -> list[int]:
    # Every revocation comes here, so that what must change with one changes in its transaction.
    ended = (
        (
            await conn.execute(
                update(grants)
                .where(which, grants.c.revoked_ms.is_(None))
                .values(revoked_ms=now_ms)
                .returning(grants.c.id)
            )
        )
        .scalars()
        .all()
    )
    if ended:
        await conn.execute(delete(grant_tokens).where(grant_tokens.c.grant_id.in_(ended)))
        # A proposal stands only while the grant that made it does. Statuses as
        # `store/suggestions.py` names them, which imports this module.
        await conn.execute(
            update(suggestions)
            .where(suggestions.c.grant_id.in_(ended), suggestions.c.status == "open")
            .values(status="expired", decided_ms=now_ms, revision=suggestions.c.revision + 1)
        )
        # A phone the owner's app paired stops hearing from the hub with the app's grant.
        # Imported here, since the notifications' store reaches far beyond grants.
        from panoptes.store.notify import remove_channel

        phones = await conn.execute(select(channels.c.id).where(channels.c.grant_id.in_(ended)))
        for (channel_id,) in phones.all():
            await remove_channel(conn, channel_id)
        # One that ends nothing leaves the epoch alone: there is nothing a copy could bring back.
        await rotation.rotate(conn)
    return list(ended)


async def revoke(conn: AsyncConnection, grant_id: int, now_ms: int, *, rotation: Rotation) -> bool:
    """End one grant and its tokens; False if it names no grant that was still live."""
    return bool(await _end(conn, grants.c.id == grant_id, now_ms, rotation))


async def revoke_client(
    conn: AsyncConnection, client_id: str, now_ms: int, *, rotation: Rotation
) -> int:
    """End every grant made through one OAuth client, and say how many it ended."""
    return len(await _end(conn, grants.c.client_id == client_id, now_ms, rotation))


async def revoke_all(conn: AsyncConnection, now_ms: int, *, rotation: Rotation) -> int:
    """End every grant and its tokens, and every authorisation code not yet exchanged, and say how
    many grants were still live: one already expired is ended too, for its tokens to go, but let
    no program in before."""
    live = (await conn.execute(select(func.count()).where(_live(now_ms)))).scalar_one()
    await _end(conn, true(), now_ms, rotation)
    # A code would otherwise make a grant after everything was ended, as after a reset.
    await conn.execute(delete(oauth_codes))
    return int(live)


@dataclass(frozen=True)
class Issued:
    """What the token endpoint answers: the grant, and its new tokens, given here and never
    again."""

    grant: Grant
    access_token: str
    refresh_token: str
    expires_in_s: int


async def create_oauth_grant(
    conn: AsyncConnection,
    *,
    client_id: str,
    name: str,
    scopes: frozenset[Scope],
    privacy: Privacy,
    audience: Audience,
    now_ms: int,
) -> Issued:
    """A grant for an OAuth client the owner allowed, with the first tokens of its one family."""
    row = (
        await conn.execute(
            grants.insert()
            .values(
                kind="oauth",
                client_id=client_id,
                name=name,
                scopes=sorted(scopes | {Scope.READ}),
                privacy=privacy,
                audience=audience,
                created_ms=now_ms,
                expires_ms=now_ms + OAUTH_EXPIRY_MS,
                idle_expires_ms=now_ms + OAUTH_IDLE_MS,
            )
            .returning(*_COLUMNS)
        )
    ).one()
    grant = _grant(row)
    return await _issue(conn, grant, secrets.token_hex(16), now_ms)


async def _issue(conn: AsyncConnection, grant: Grant, family: str, now_ms: int) -> Issued:
    # Neither outlives the grant, so that a token never says more than the grant allows.
    idle = grant.idle_expires_ms if grant.idle_expires_ms is not None else grant.expires_ms
    access_expires_ms = min(now_ms + ACCESS_LIFETIME_MS, grant.expires_ms, idle)
    access, refresh = new_access_token(), new_refresh_token()
    await conn.execute(
        grant_tokens.insert(),
        [
            {
                "hash": token_hash(access),
                "grant_id": grant.id,
                "type": "access",
                "family": family,
                "expires_ms": access_expires_ms,
            },
            {
                "hash": token_hash(refresh),
                "grant_id": grant.id,
                "type": "refresh",
                "family": family,
                "expires_ms": min(grant.expires_ms, idle),
            },
        ],
    )
    return Issued(grant, access, refresh, max(0, (access_expires_ms - now_ms) // 1000))


class RefreshRefused(StrEnum):
    # Answered `invalid_grant`, as a reuse is, so that a client learns nothing it could use.
    UNKNOWN = "unknown"
    # A scope wider than the grant's is `invalid_scope`, and spends nothing.
    WIDER = "wider"


@dataclass(frozen=True)
class Reused:
    """A spent refresh token presented again: its family, and so this grant, has just been
    ended."""

    grant_id: int


async def refresh_grant(
    conn: AsyncConnection,
    token: str,
    *,
    client_id: str,
    audience: Audience,
    scopes: frozenset[Scope] | None,
    now_ms: int,
    rotation: Rotation,
) -> Issued | Reused | RefreshRefused:
    """Spend a refresh token for the next pair of its family, sliding the grant's idle expiry.

    A spent token is kept until its family ends, so that presenting it again, by a thief or by a
    client racing itself, ends the family; one presented by another client or on another listener
    is unknown, and neither spent nor taken for a reuse.
    """
    found = token_hash(token)
    # A write that changes nothing, first, so that what is read next is serialised with every
    # other use and revocation of the token: two refreshes at once cannot both find it unspent.
    await conn.execute(
        update(grant_tokens)
        .where(grant_tokens.c.hash == found, grant_tokens.c.type == "refresh")
        .values(hash=grant_tokens.c.hash)
    )
    row = (
        await conn.execute(
            select(
                *_COLUMNS,
                grant_tokens.c.family,
                grant_tokens.c.spent_ms,
                grant_tokens.c.expires_ms.label("token_expires_ms"),
            )
            .join(grant_tokens, grant_tokens.c.grant_id == grants.c.id)
            .where(grant_tokens.c.hash == found, grant_tokens.c.type == "refresh")
        )
    ).first()
    if row is None:
        return RefreshRefused.UNKNOWN
    grant = _grant(row)
    if grant.kind != "oauth" or grant.client_id != client_id or grant.audience != audience:
        return RefreshRefused.UNKNOWN
    # Past its expiry a token is unknown, spent or not, as it is once housekeeping deletes it.
    if row.token_expires_ms <= now_ms:
        return RefreshRefused.UNKNOWN
    if row.spent_ms is not None:
        await _end(conn, grants.c.id == grant.id, now_ms, rotation)
        return Reused(grant.id)
    live = grant.revoked_ms is None and grant.expires_ms > now_ms
    idle_ok = grant.idle_expires_ms is None or grant.idle_expires_ms > now_ms
    if not (live and idle_ok):
        return RefreshRefused.UNKNOWN
    if scopes is not None and not scopes <= grant.scopes:
        return RefreshRefused.WIDER
    await conn.execute(
        update(grant_tokens).where(grant_tokens.c.hash == found).values(spent_ms=now_ms)
    )
    idle_expires_ms = min(now_ms + OAUTH_IDLE_MS, grant.expires_ms)
    await conn.execute(
        update(grants).where(grants.c.id == grant.id).values(idle_expires_ms=idle_expires_ms)
    )
    grant = replace(grant, idle_expires_ms=idle_expires_ms)
    return await _issue(conn, grant, row.family, now_ms)


async def oauth_grant_of(conn: AsyncConnection, token: str) -> Grant | None:
    """The OAuth grant an access or refresh token belongs to, spent or not, live or not."""
    row = (
        await conn.execute(
            select(*_COLUMNS)
            .join(grant_tokens, grant_tokens.c.grant_id == grants.c.id)
            .where(
                grant_tokens.c.hash == token_hash(token),
                grant_tokens.c.type.in_(("access", "refresh")),
                grants.c.kind == "oauth",
            )
        )
    ).first()
    return None if row is None else _grant(row)
