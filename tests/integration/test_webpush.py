"""A browser's notifications, end to end on the hub: the web app subscribes it as a channel of kind
`webpush`; alerts reach its push service encrypted for the browser and signed with the hub's
key; a browser its push service no longer knows takes the channel with it; Settings can switch
it but never give it an address; and its endpoint, a secret, is never shown or exported."""

from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from fakes.push_service import ENDPOINT, Browser, PushService
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.notify import webpush
from panoptes.notify.courier import deliver_due
from panoptes.notify.message import Message, Section
from panoptes.store.notify import SERVER_KEY, WEBPUSH, create_notification, list_channels
from panoptes.store.secrets import delete_secret

PUSH = "/api/settings/notifications/push"
MESSAGE = Message(
    "Disk full on db-1",
    (Section("Summary", "No space left", True),),
    "https://hub.example.test/issues/7",
)


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> PushService:
    fake = PushService()
    monkeypatch.setattr(webpush, "TRANSPORT", fake.transport)
    return fake


async def signed_in(client: AsyncClient, account: Owner) -> dict[str, str]:
    assert (await sign_in(client, account)).status_code == 200
    return await csrf_headers(client) | {"Origin": "http://test"}


async def browsers(engine: AsyncEngine) -> list[Any]:
    async with engine.connect() as conn:
        return [c for c in await list_channels(conn) if c.kind == WEBPUSH]


async def test_subscribing_keeps_the_browser_once_as_a_channel(
    client: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    headers = await signed_in(client, account)
    key = (await client.get(PUSH)).json()["key"]
    assert len(webpush.unb64(key)) == 65
    # Made once and kept.
    assert (await client.get(PUSH)).json()["key"] == key
    browser = Browser()
    made = await client.post(PUSH, json=browser.subscription(), headers=headers)
    assert made.status_code == 201, made.text
    assert made.json() | {"id": 0} == {
        "id": 0,
        "name": "Firefox",
        "kind": WEBPUSH,
        "alerts": True,
        "digest": False,
        "notices": True,
        "enabled": True,
        "address_set": True,
    }
    # The same browser again, with new keys after its push service renewed them, is the same
    # channel; another with the same name is told apart.
    again = await client.post(
        PUSH, json=Browser(auth=b"fedcba9876543210").subscription(), headers=headers
    )
    assert again.status_code == 200 and again.json()["id"] == made.json()["id"]
    other = await client.post(
        PUSH, json=Browser(endpoint=ENDPOINT + "-2").subscription(), headers=headers
    )
    assert other.status_code == 201 and other.json()["name"] == "Firefox (2)"
    assert len(await browsers(engine)) == 2
    found = await client.post(f"{PUSH}/find", json={"endpoint": ENDPOINT}, headers=headers)
    assert found.json()["channel"]["id"] == made.json()["id"]
    missing = await client.post(f"{PUSH}/find", json={"endpoint": ENDPOINT + "-3"}, headers=headers)
    assert missing.json() == {"channel": None}
    # The endpoint is a secret: never shown again.
    listed = await client.get("/api/settings/notifications")
    assert "fake-browser" not in listed.text


@pytest.mark.parametrize(
    "change",
    [
        {"endpoint": "https://example.test/fake-browser-secret"},
        {"endpoint": "http://fcm.googleapis.com/fcm/send/fake-browser-secret"},
        {"key": webpush.b64(b"\x04" + b"\x00" * 64)},
        {"key": "fake-browser-secret!"},
        {"auth": webpush.b64(b"short")},
        {"name": "x" * 61},
        {"name": "line\nbreak"},
        {"extra": "fake-browser-secret"},
    ],
)
async def test_a_subscription_the_hub_cannot_use_is_refused_without_repeating_it(
    client: AsyncClient, account: Owner, engine: AsyncEngine, change: dict[str, str]
) -> None:
    headers = await signed_in(client, account)
    refused = await client.post(PUSH, json=Browser().subscription(**change), headers=headers)
    assert refused.status_code == 422
    assert "fake-browser-secret" not in refused.text
    assert await browsers(engine) == []


async def test_only_the_signed_in_owner_may_subscribe(client: AsyncClient) -> None:
    assert (await client.get(PUSH)).status_code == 401
    assert (await client.post(PUSH, json=Browser().subscription())).status_code in (401, 403)


async def alert(engine: AsyncEngine, now_ms: int) -> None:
    async with engine.begin() as conn:
        ids = [c.id for c in await list_channels(conn) if c.kind == WEBPUSH]
        await create_notification(conn, "alert", MESSAGE, now_ms=now_ms, channels=ids)


async def test_an_alert_reaches_the_browser_encrypted_and_signed(
    client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    service: PushService,
) -> None:
    headers = await signed_in(client, account)
    key = (await client.get(PUSH)).json()["key"]
    browser = Browser()
    await client.post(PUSH, json=browser.subscription(), headers=headers)
    await alert(engine, clock.now_ms)
    assert await deliver_due(engine, box, clock.now_ms, dry_run=False) == 1
    (sent,) = service.seen
    assert str(sent.url) == ENDPOINT
    assert sent.headers["content-encoding"] == "aes128gcm"
    assert sent.headers["urgency"] == "high"
    assert int(sent.headers["ttl"]) > 0
    assert sent.headers["authorization"].endswith(f", k={key}")
    # The push service carries no word of the alert.
    assert b"Disk" not in sent.content
    words = browser.open(sent.content)
    assert words["title"] == "Disk full on db-1"
    assert "No space left" in words["body"]
    assert words["path"] == "/issues/7"
    async with engine.connect() as conn:
        status = (await conn.execute(sa.select(schema.deliveries.c.status))).scalar_one()
    assert status == "sent"


async def test_a_browser_its_push_service_forgot_is_removed(
    client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    service: PushService,
) -> None:
    headers = await signed_in(client, account)
    await client.post(PUSH, json=Browser().subscription(), headers=headers)
    service.status = 410
    await alert(engine, clock.now_ms)
    await deliver_due(engine, box, clock.now_ms, dry_run=False)
    assert await browsers(engine) == []
    async with engine.connect() as conn:
        row = (await conn.execute(sa.select(schema.deliveries))).one()
    # Final at once: it would not take the message later either.
    assert row.status == "failed" and "no longer takes notifications" in row.error


async def test_settings_switch_a_browser_but_never_change_its_address(
    client: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    headers = await signed_in(client, account)
    made = (await client.post(PUSH, json=Browser().subscription(), headers=headers)).json()
    path = f"/api/settings/notifications/channels/{made['id']}"
    changed = await client.patch(path, json={"digest": True}, headers=headers)
    assert changed.status_code == 200, changed.text
    moved = await client.put(f"{path}/address", json={"url": "json://example.org"}, headers=headers)
    assert moved.status_code == 409
    direct = await client.post(
        "/api/settings/notifications/channels",
        json={"name": "x", "kind": WEBPUSH, "alerts": True, "digest": False, "notices": False},
        headers=headers,
    )
    assert direct.status_code == 422
    assert (await client.delete(path, headers=headers)).status_code == 204
    assert await browsers(engine) == []


async def test_the_doctor_checks_a_browser_without_sending(
    client: AsyncClient, account: Owner, engine: AsyncEngine, box: SecretBox
) -> None:
    from panoptes.doctor import _channels

    headers = await signed_in(client, account)
    await client.post(PUSH, json=Browser().subscription(), headers=headers)
    async with engine.connect() as conn:
        (check,) = await _channels(conn, box)
    assert check.status == "ok"
    async with engine.begin() as conn:
        await delete_secret(conn, SERVER_KEY)
    async with engine.connect() as conn:
        (gone,) = await _channels(conn, box)
    assert gone.status == "fail" and "Settings, Notifications" in (gone.fix or "")


async def test_an_exported_file_never_holds_a_browser(
    client: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    from panoptes.rebuild.export import export_document

    headers = await signed_in(client, account)
    await client.post(PUSH, json=Browser().subscription(), headers=headers)
    async with engine.connect() as conn:
        document, summary = await export_document(conn)
    assert summary.channels == 0 and document.channels == ()
