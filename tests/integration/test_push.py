"""A paired phone, end to end on the hub: the owner's app pairs it through `device`, which keeps it
as a channel of kind `iphone` bound to the app's grant; alerts reach it sealed, through the relay;
a phone Apple no longer knows, or a grant revoked, takes the channel with it; and Settings can
switch it but never change its address."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from fakes.mcp_client import connect
from panoptes.auth.grants import Scope
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.notify import push
from panoptes.notify.courier import deliver_due
from panoptes.notify.message import Message, Section
from panoptes.oauth.clients import IOS_CLIENT
from panoptes.store.grants import Rotation, create_oauth_grant, revoke
from panoptes.store.notify import IPHONE, create_notification, list_channels

RELAY = "https://relay.example.test"
TOKEN = "ab" * 32
MESSAGE = Message("Disk full on db-1", (Section("Summary", "No space left", True),), None)


async def owner_token(engine: AsyncEngine, clock: Clock) -> str:
    async with engine.begin() as conn:
        issued = await create_oauth_grant(
            conn,
            client_id=IOS_CLIENT,
            name="Panoptes for iOS",
            scopes=frozenset(Scope),
            privacy="standard",
            audience="lan",
            now_ms=clock.now_ms,
        )
    return issued.access_token


def opened(private: ec.EllipticCurvePrivateKey, blob: str) -> dict[str, object]:
    raw = push.unb64(blob)
    ephemeral, nonce, sealed = raw[1:66], raw[66:78], raw[78:]
    shared = private.exchange(
        ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ephemeral)
    )
    key = HKDF(algorithm=SHA256(), length=32, salt=ephemeral, info=push.INFO).derive(shared)
    found: dict[str, object] = json.loads(AESGCM(key).decrypt(nonce, sealed, None))
    return found


def phone() -> tuple[ec.EllipticCurvePrivateKey, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    raw = key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return key, push._b64(raw)


class FakeRelay:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.seen: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == f"{RELAY}/v1/push"
        self.seen.append(json.loads(request.content))
        return httpx.Response(self.status, json={})


@pytest.fixture
def relay(monkeypatch: pytest.MonkeyPatch) -> FakeRelay:
    fake = FakeRelay()
    monkeypatch.setattr(push, "TRANSPORT", httpx.MockTransport(fake))
    return fake


async def pair(app: FastAPI, grant: str, **changes: Any) -> Any:
    _, key = phone()
    arguments = {
        "action": "pair",
        "token": TOKEN,
        "key": key,
        "environment": "sandbox",
        "name": "My iPhone",
    } | changes
    async with connect(app, grant) as client:
        return await client.call_tool("device", arguments)


async def iphones(engine: AsyncEngine) -> list[Any]:
    async with engine.connect() as conn:
        return [c for c in await list_channels(conn) if c.kind == IPHONE]


async def test_pairing_keeps_one_phone_per_grant_as_an_iphone_channel(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    owner = await owner_token(engine, clock)
    result = await pair(mcp_app, owner)
    assert not result.is_error, result
    (channel,) = await iphones(engine)
    assert (channel.name, channel.alerts, channel.notices, channel.digest) == (
        "My iPhone",
        True,
        True,
        False,
    )
    # Pairing again, as after a new token, replaces the phone rather than adding one.
    assert not (await pair(mcp_app, owner, name="New iPhone")).is_error
    (again,) = await iphones(engine)
    assert again.name == "New iPhone"
    async with connect(mcp_app, owner) as client:
        assert not (await client.call_tool("device", {"action": "unpair"})).is_error
    assert await iphones(engine) == []


@pytest.mark.parametrize(
    "change",
    [
        {"token": "not-hex"},
        {"token": "AB" * 32},
        {"key": push._b64(b"\x04" + b"\x00" * 64)},
        {"key": "short"},
        {"environment": "staging"},
        {"name": "https://user:pass@example.org"},
        {"name": ""},
    ],
)
async def test_a_pairing_the_hub_cannot_use_is_refused(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, change: dict[str, str]
) -> None:
    result = await pair(mcp_app, await owner_token(engine, clock), **change)
    assert result.is_error
    assert await iphones(engine) == []


async def test_revoking_the_apps_grant_takes_its_phone(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, tmp_path: Path
) -> None:
    owner = await owner_token(engine, clock)
    await pair(mcp_app, owner)
    async with engine.begin() as conn:
        grant_id = await conn.scalar(sa.select(schema.grants.c.id))
        assert grant_id is not None
        assert await revoke(conn, grant_id, clock.now_ms, rotation=Rotation(tmp_path))
    assert await iphones(engine) == []


async def alert(engine: AsyncEngine, now_ms: int) -> None:
    async with engine.begin() as conn:
        ids = [c.id for c in await list_channels(conn) if c.kind == IPHONE]
        await create_notification(conn, "alert", MESSAGE, now_ms=now_ms, channels=ids)


async def test_an_alert_reaches_the_phone_sealed_through_the_relay(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, relay: FakeRelay
) -> None:
    owner = await owner_token(engine, clock)
    private, key = phone()
    async with connect(mcp_app, owner) as client:
        await client.call_tool(
            "device",
            {"action": "pair", "token": TOKEN, "key": key, "environment": "sandbox", "name": "P"},
        )
    await alert(engine, clock.now_ms)
    assert await deliver_due(engine, box, clock.now_ms, relay=RELAY, dry_run=False) == 1
    (sent,) = relay.seen
    assert (sent["token"], sent["environment"]) == (TOKEN, "sandbox")
    # The relay sees no word of the alert.
    assert "Disk" not in json.dumps(sent)
    words = opened(private, sent["blob"])
    assert words["title"] == "Disk full on db-1" and "No space left" in str(words["body"])


async def test_a_phone_apple_no_longer_knows_is_unpaired(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, relay: FakeRelay
) -> None:
    await pair(mcp_app, await owner_token(engine, clock))
    relay.status = 410
    await alert(engine, clock.now_ms)
    await deliver_due(engine, box, clock.now_ms, relay=RELAY, dry_run=False)
    assert await iphones(engine) == []


async def test_without_a_relay_the_delivery_fails_saying_so(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, relay: FakeRelay
) -> None:
    await pair(mcp_app, await owner_token(engine, clock))
    await alert(engine, clock.now_ms)
    await deliver_due(engine, box, clock.now_ms, relay=None, dry_run=False)
    assert relay.seen == []
    async with engine.connect() as conn:
        row = (await conn.execute(sa.select(schema.deliveries))).one()
    assert row.status == "failed" and "PANOPTES_PUSH_RELAY" in row.error


async def test_settings_switch_a_phone_but_never_change_its_address(
    mcp_app: FastAPI, client: AsyncClient, account: Owner, engine: AsyncEngine, clock: Clock
) -> None:
    await pair(mcp_app, await owner_token(engine, clock))
    (channel,) = await iphones(engine)
    assert (await sign_in(client, account)).status_code == 200
    headers = await csrf_headers(client)
    path = f"/api/settings/notifications/channels/{channel.id}"
    changed = await client.patch(path, json={"digest": True}, headers=headers)
    assert changed.status_code == 200, changed.text
    moved = await client.put(f"{path}/address", json={"url": "json://example.org"}, headers=headers)
    assert moved.status_code == 409
    made = await client.post(
        "/api/settings/notifications/channels",
        json={"name": "x", "kind": IPHONE, "alerts": True, "digest": False, "notices": False},
        headers=headers,
    )
    assert made.status_code == 422


async def test_the_doctor_says_a_phone_hears_nothing_without_a_relay(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    from panoptes.doctor import _channels

    await pair(mcp_app, await owner_token(engine, clock))
    async with engine.connect() as conn:
        (without,) = await _channels(conn, box, None)
        (with_relay,) = await _channels(conn, box, RELAY)
    assert without.status == "warn" and "relay" in without.summary
    assert with_relay.status == "ok"


async def test_an_exported_file_never_holds_a_phone(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    from panoptes.rebuild.export import export_document

    await pair(mcp_app, await owner_token(engine, clock))
    async with engine.connect() as conn:
        document, summary = await export_document(conn)
    assert summary.channels == 0 and document.channels == ()
