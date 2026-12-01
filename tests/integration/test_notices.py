"""System notices: each made once for its occurrence, to the channels meant for it."""

import asyncio
import logging
from datetime import date
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from fakes.notify import FakeSmtp, FakeWebhook
from panoptes.api.app import create_app
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.model.spend import Budget, triage_gate
from panoptes.notify.courier import deliver_due
from panoptes.notify.message import Message, Section, render
from panoptes.notify.notices import (
    FOOTER,
    NEAR_PLACEHOLDERS,
    backup_failed,
    delivery_failed,
    digest_failed,
    raise_notices,
    report_failures,
)
from panoptes.store.heartbeat import SECRET as HEARTBEAT_SECRET
from panoptes.store.heartbeat import record_ping
from panoptes.store.model import key_name, record_spend_event, set_model_settings
from panoptes.store.notify import (
    Assignment,
    NotificationKind,
    add_channel,
    create_notification,
    set_notification_settings,
)
from panoptes.store.placeholders import MAX_PLACEHOLDERS
from panoptes.store.secrets import put_secret
from panoptes.store.settings import set_pipeline_settings
from seed import MIN, Seed

T = 1_800_000_000_000
NOTICES = Assignment(False, False, True)
ALERTS_AND_NOTICES = Assignment(True, False, True)
ALERTS = Assignment(True, False, False)
PASSWORD = "not-a-real-password"  # noqa: S105  (made up for the tests)


async def channel(
    engine: AsyncEngine,
    box: SecretBox,
    url: str,
    name: str = "Phone",
    assignment: Assignment = NOTICES,
) -> int:
    async with engine.begin() as conn:
        added = await add_channel(
            conn, box, name=name, kind="apprise", assignment=assignment, url=url, now_ms=T
        )
    return added.id


async def spend_event(engine: AsyncEngine, kind: str, cap: int, at_ms: int = T) -> None:
    async with engine.begin() as conn:
        await record_spend_event(
            conn, month="2027-01", kind=kind, cap=cap, at_ms=at_ms, spent=cap * 4 // 5
        )


async def notices(engine: AsyncEngine) -> list[Any]:
    n = schema.notifications.c
    async with engine.connect() as conn:
        return list(
            await conn.execute(
                sa.select(schema.notifications).where(n.kind == "notice").order_by(n.id)
            )
        )


async def recipients(engine: AsyncEngine, notification_id: int) -> list[int]:
    d = schema.deliveries.c
    async with engine.connect() as conn:
        rows = await conn.execute(
            sa.select(d.channel_id).where(d.notification_id == notification_id).order_by(d.id)
        )
        return list(rows.scalars())


def text_of(row: Any) -> tuple[str, str]:
    return render(Message.from_json(row.message), "text")


async def test_spend_warning_once(engine: AsyncEngine, box: SecretBox) -> None:
    phone = await channel(engine, box, "json://example.org/hook")
    await spend_event(engine, "warning", 1_000_000)
    assert await raise_notices(engine, T) == 1
    assert await raise_notices(engine, T + MIN) == 0
    [notice] = await notices(engine)
    title, body = text_of(notice)
    assert title == "Spending at 80 % of the cap"
    assert body == "This month's model spending has reached 80 % of the $1.00 cap."
    assert await recipients(engine, notice.id) == [phone]


async def test_cap_notice(engine: AsyncEngine, box: SecretBox) -> None:
    await channel(engine, box, "json://example.org/hook")
    await spend_event(engine, "cap", 25_000_000)
    assert await raise_notices(engine, T) == 1
    [notice] = await notices(engine)
    title, body = text_of(notice)
    assert title == "Spending cap reached"
    assert body == (
        "This month's $25.00 cap is reached. Panoptes goes on without the model until the "
        "month ends or the cap is raised."
    )


async def test_a_cap_reached_by_refusals_sends_its_notice_once(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await channel(engine, box, "json://example.org/hook")
    async with engine.begin() as conn:
        await set_model_settings(
            conn, {"triage": {"preset": "anthropic"}, "monthly_token_cap": 10_000}, box=box
        )
        await put_secret(conn, box, key_name("anthropic"), "test-key-not-real", T)
    async with engine.connect() as conn:
        gate = await triage_gate(conn, box, T)
    budget = Budget()

    async def reserve(max_tokens: int) -> int | None:
        async with engine.connect() as conn:
            return await budget.reserve(
                conn,
                job="triage",
                gate=gate,
                request_bytes=0,
                max_tokens=max_tokens,
                stream_id=None,
                run_id=None,
                now_ms=T,
            )

    assert await reserve(9_000) is not None
    assert await reserve(2_000) is None
    assert await raise_notices(engine, T) == 2
    assert await reserve(2_000) is None
    assert await raise_notices(engine, T + MIN) == 0
    assert [text_of(row)[0] for row in await notices(engine)] == [
        "Spending at 80 % of the cap",
        "Spending cap reached",
    ]


async def test_token_cap_notice_names_tokens(engine: AsyncEngine, box: SecretBox) -> None:
    await channel(engine, box, "json://example.org/hook")
    await spend_event(engine, "token_warning", 1_000)
    await spend_event(engine, "token_cap", 1_000)
    assert await raise_notices(engine, T) == 2
    warning, cap = await notices(engine)
    assert text_of(warning) == (
        "Spending at 80 % of the cap",
        "This month's model spending has reached 80 % of the 1,000 token cap.",
    )
    assert "This month's 1,000 token cap is reached." in text_of(cap)[1]
    assert text_of(cap)[0] == "Spending cap reached"


async def test_spend_events_of_this_and_last_month_only(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await channel(engine, box, "json://example.org/hook")
    # T is in January 2027: December is read, October is not.
    await spend_event(engine, "cap", 1_000_000, at_ms=T - 30 * 24 * 60 * MIN)
    await spend_event(engine, "warning", 2_000_000, at_ms=T - 90 * 24 * 60 * MIN)
    assert await raise_notices(engine, T) == 1


async def test_a_spend_notice_with_no_channel_is_recorded_for_nobody(engine: AsyncEngine) -> None:
    await spend_event(engine, "cap", 1_000_000)
    assert await raise_notices(engine, T) == 1
    [notice] = await notices(engine)
    assert await recipients(engine, notice.id) == []


async def source_out(seed: Seed, since_ms: int, name: str = "nas", **values: Any) -> int:
    return await seed.source(name, unreachable_since_ms=since_ms, **values)


async def test_unreachable_after_threshold_once(engine: AsyncEngine, box: SecretBox) -> None:
    await channel(engine, box, "json://example.org/hook")
    source = await source_out(Seed(engine, T), T)
    assert await raise_notices(engine, T + 9 * MIN) == 0
    assert await raise_notices(engine, T + 10 * MIN) == 1
    for extra in (11, 12, 13):
        assert await raise_notices(engine, T + extra * MIN) == 0
    [notice] = await notices(engine)
    assert notice.dedupe_key == f"unreachable:{source}:{T}"
    assert notice.source_id == source
    assert text_of(notice) == (
        "Source unreachable",
        "nas has not been reachable for 10 minutes or more.",
    )


async def test_unreachable_follows_the_setting(engine: AsyncEngine, box: SecretBox) -> None:
    await channel(engine, box, "json://example.org/hook")
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"unreachable_after_minutes": 30})
    await source_out(Seed(engine, T), T)
    assert await raise_notices(engine, T + 29 * MIN) == 0
    assert await raise_notices(engine, T + 30 * MIN) == 1
    assert "30 minutes" in text_of((await notices(engine))[0])[1]


async def test_unreachable_again_is_a_new_notice(engine: AsyncEngine, box: SecretBox) -> None:
    await channel(engine, box, "json://example.org/hook")
    seed = Seed(engine, T)
    source = await source_out(seed, T)
    assert await raise_notices(engine, T + 10 * MIN) == 1
    await seed.update(schema.sources, source, unreachable_since_ms=None)
    assert await raise_notices(engine, T + 20 * MIN) == 0
    await seed.update(schema.sources, source, unreachable_since_ms=T + 30 * MIN)
    assert await raise_notices(engine, T + 40 * MIN) == 1
    assert len(await notices(engine)) == 2


async def test_unreachable_skips_alert_channels(engine: AsyncEngine, box: SecretBox) -> None:
    await channel(engine, box, "json://example.org/a", "Both", ALERTS_AND_NOTICES)
    only_notices = await channel(engine, box, "json://example.org/b", "Notices")
    await source_out(Seed(engine, T), T)
    assert await raise_notices(engine, T + 10 * MIN) == 1
    [notice] = await notices(engine)
    assert await recipients(engine, notice.id) == [only_notices]


async def test_unreachable_waits_for_a_channel_that_is_not_told_by_alerts(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await channel(engine, box, "json://example.org/a", "Both", ALERTS_AND_NOTICES)
    await source_out(Seed(engine, T), T)
    assert await raise_notices(engine, T + 10 * MIN) == 0
    assert await notices(engine) == []
    # A notice channel added later still hears of a source that is out of reach.
    await channel(engine, box, "json://example.org/b", "Notices")
    assert await raise_notices(engine, T + 11 * MIN) == 1


async def test_a_source_turned_off_raises_no_notice(engine: AsyncEngine, box: SecretBox) -> None:
    await channel(engine, box, "json://example.org/hook")
    await source_out(Seed(engine, T), T, enabled=False)
    assert await raise_notices(engine, T + 60 * MIN) == 0


async def test_source_name_escaped(
    engine: AsyncEngine, box: SecretBox, fake_smtp: FakeSmtp
) -> None:
    await channel(engine, box, fake_smtp.url())
    await source_out(Seed(engine, T), T, name="<b>x</b> @here")
    assert await raise_notices(engine, T + 10 * MIN) == 1
    await due(engine, box, T + 10 * MIN)
    [mail] = fake_smtp.messages
    html_part = mail.get_body(("html",))
    assert html_part is not None
    content = html_part.get_content()
    assert "<b>x</b>" not in content
    assert "&lt;b&gt;x&lt;/b&gt; @​here" in content
    # A notice has the layout's footer and nothing listed.
    assert ">Source unreachable</h1>" in content and FOOTER in content
    assert "takes system notices" in FOOTER and "Open in Panoptes" not in content


async def due(engine: AsyncEngine, box: SecretBox, at: int, **options: Any) -> int:
    """`deliver_due` at `at`, with a clock that stays there."""
    return await deliver_due(engine, box, at, clock=lambda: at, **options)


async def failing_alert(
    engine: AsyncEngine,
    box: SecretBox,
    now_ms: int,
    delivery_kind: NotificationKind = "alert",
) -> None:
    """Send one notification to the first channel until its delivery has failed for good."""
    async with engine.begin() as conn:
        first = (await conn.execute(sa.select(sa.func.min(schema.channels.c.id)))).scalar_one()
        await create_notification(
            conn,
            delivery_kind,
            Message("Disk full", (Section(None, "No space left.", False),), None),
            now_ms=now_ms,
            channels=[first],
        )
    hook = report_failures(engine, lambda: now_ms)
    for minutes in (0, 1, 6, 21, 81, 321):
        await due(engine, box, now_ms + minutes * MIN, on_failed=hook)


async def test_delivery_failed_notice_goes_elsewhere(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    fake_webhook.answer(*[500] * 6)
    await channel(engine, box, fake_webhook.url(), "Phone", ALERTS_AND_NOTICES)
    other = await channel(engine, box, fake_webhook.url(scheme="form"), "Backup")
    await failing_alert(engine, box, T)
    [notice] = await notices(engine)
    assert notice.dedupe_key.startswith("delivery_failed:")
    assert await recipients(engine, notice.id) == [other]
    assert text_of(notice) == (
        "A notification was not delivered",
        "An alert could not be delivered to Phone after 6 attempts. See Settings, Notifications.",
    )
    # It goes out to the other channel on the next send.
    await due(engine, box, T + 322 * MIN)
    assert fake_webhook.posts[-1].headers["content-type"].startswith("application/x-www-form")
    assert fake_webhook.posts[-1].body["title"] == "A notification was not delivered"


async def test_delivery_failed_names_the_digest(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    fake_webhook.answer(*[500] * 6)
    await channel(engine, box, fake_webhook.url(), "Phone", Assignment(False, True, False))
    await channel(engine, box, fake_webhook.url(scheme="form"), "Backup")
    await failing_alert(engine, box, T, "digest")
    [notice] = await notices(engine)
    assert text_of(notice)[1].startswith("The digest could not be delivered to Phone")


async def test_failed_notice_raises_nothing(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    fake_webhook.answer(*[500] * 6)
    await channel(engine, box, fake_webhook.url(), "Phone", ALERTS_AND_NOTICES)
    await channel(engine, box, fake_webhook.url(scheme="form"), "Backup")
    await failing_alert(engine, box, T, "notice")
    # The one notice there is was sent to the first channel, failed for good, and made no other.
    assert len(await notices(engine)) == 1
    d = schema.deliveries.c
    async with engine.connect() as conn:
        statuses = list(await conn.execute(sa.select(d.status).order_by(d.id)))
    assert [s.status for s in statuses] == ["failed"]


async def test_a_failed_test_raises_nothing(engine: AsyncEngine, box: SecretBox) -> None:
    phone = await channel(engine, box, "json://example.org/hook")
    await channel(engine, box, "json://example.org/other", "Backup")
    async with engine.begin() as conn:
        found = await create_notification(
            conn,
            "test",
            Message("Test", (Section(None, "Test.", False),), None),
            now_ms=T,
            channels=[phone],
        )
        delivery_id = (
            await conn.execute(
                sa.select(schema.deliveries.c.id).where(
                    schema.deliveries.c.notification_id == found
                )
            )
        ).scalar_one()
        await delivery_failed(conn, delivery_id, T)
    assert await notices(engine) == []


async def test_delivery_failed_once_for_one_delivery(engine: AsyncEngine, box: SecretBox) -> None:
    phone = await channel(engine, box, "json://example.org/hook", "Phone", ALERTS)
    await channel(engine, box, "json://example.org/other", "Backup")
    async with engine.begin() as conn:
        found = await create_notification(
            conn,
            "alert",
            Message("Disk full", (Section(None, "No space left.", False),), None),
            now_ms=T,
            channels=[phone],
        )
        delivery_id = (
            await conn.execute(
                sa.select(schema.deliveries.c.id).where(
                    schema.deliveries.c.notification_id == found
                )
            )
        ).scalar_one()
        await delivery_failed(conn, delivery_id, T)
        await delivery_failed(conn, delivery_id, T + MIN)
    assert len(await notices(engine)) == 1


async def test_a_failing_hook_does_not_stop_the_other_deliveries(
    engine: AsyncEngine,
    box: SecretBox,
    fake_webhook: FakeWebhook,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_webhook.answer(*[500] * 6)
    failing = await channel(
        engine, box, fake_webhook.url(login=f"owner:{PASSWORD}@"), "Phone", ALERTS
    )
    async with engine.begin() as conn:
        await create_notification(
            conn,
            "alert",
            Message("Disk full", (Section(None, "No space left.", False),), None),
            now_ms=T,
            channels=[failing],
        )

    async def hook(delivery_id: int, kind: NotificationKind) -> None:
        raise RuntimeError(f"secret {PASSWORD}")

    caplog.set_level(logging.DEBUG)
    for minutes in (0, 1, 6, 21, 81, 321):
        await due(engine, box, T + minutes * MIN, on_failed=hook)
    d = schema.deliveries.c
    async with engine.connect() as conn:
        assert (await conn.execute(sa.select(d.status))).scalar_one() == "failed"
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert errors == ["The follow-up to a failed delivery failed with RuntimeError."]
    assert PASSWORD not in caplog.text


async def fill_placeholders(engine: AsyncEngine, count: int) -> None:
    async with engine.begin() as conn:
        have = (
            await conn.execute(sa.select(sa.func.count()).select_from(schema.placeholders))
        ).scalar_one()
        await conn.execute(
            sa.insert(schema.placeholders),
            [
                {"kind": "host", "value": f"host{n}.example.org", "number": n, "last_used_ms": T}
                for n in range(have + 1, count + 1)
            ],
        )


async def test_placeholders_near_limit(engine: AsyncEngine, box: SecretBox) -> None:
    await channel(engine, box, "json://example.org/hook")
    await fill_placeholders(engine, NEAR_PLACEHOLDERS - 1)
    assert await raise_notices(engine, T) == 0
    await fill_placeholders(engine, NEAR_PLACEHOLDERS)
    assert await raise_notices(engine, T) == 1
    assert await raise_notices(engine, T + MIN) == 0
    await fill_placeholders(engine, MAX_PLACEHOLDERS)
    assert await raise_notices(engine, T + 2 * MIN) == 1
    assert await raise_notices(engine, T + 3 * MIN) == 0
    near, full = await notices(engine)
    assert (near.dedupe_key, full.dedupe_key) == ("placeholders:90", "placeholders:100")
    assert text_of(near) == (
        "Strict privacy is near its limit",
        "90 000 of 100 000 placeholders are in use. At the limit, problems with new addresses "
        "or hostnames are not sent to the model.",
    )
    assert text_of(full) == (
        "Strict privacy is at its limit",
        "All 100 000 placeholders are in use, so problems with new addresses or hostnames are "
        "not sent to the model.",
    )


async def test_digest_failed_once_for_a_period(engine: AsyncEngine, box: SecretBox) -> None:
    phone = await channel(engine, box, "json://example.org/hook")
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"digest_timezone": "Europe/London"})
    # 08:00 on 15 January 2027, in London as in UTC.
    end = T
    async with engine.begin() as conn:
        await digest_failed(conn, end, "The model could not be reached.", T)
        await digest_failed(conn, end, "The model could not be reached.", T + MIN)
        await digest_failed(conn, end + 24 * 60 * MIN, "The model refused the request.", T)
    first, second = await notices(engine)
    assert text_of(first) == (
        "Digest not sent",
        "The digest for 15 January 2027 could not be made. The model could not be reached.",
    )
    assert second.dedupe_key == f"digest_failed:{end + 24 * 60 * MIN}"
    assert await recipients(engine, first.id) == [phone]


async def test_notices_never_raise(
    engine: AsyncEngine,
    box: SecretBox,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from panoptes.notify import notices as module

    async def broken(*args: Any) -> int:
        raise RuntimeError(f"secret {PASSWORD}")

    await channel(engine, box, "json://example.org/hook")
    await spend_event(engine, "cap", 1_000_000)
    steps = module._STEPS
    monkeypatch.setattr(module, "_STEPS", (steps[0], ("second", broken), *steps[2:]))
    caplog.set_level(logging.DEBUG)
    assert await raise_notices(engine, T) == 1
    assert "Raising the second notices failed with RuntimeError." in caplog.text
    assert PASSWORD not in caplog.text


async def test_the_hub_raises_and_sends_notices(
    settings: Settings, engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    await channel(engine, box, fake_webhook.url())
    await spend_event(engine, "cap", 1_000_000, at_ms=T)
    app = create_app(settings, engine, box=box, clock=lambda: T)
    async with app.router.lifespan_context(app):
        for _ in range(500):
            if fake_webhook.posts:
                break
            await asyncio.sleep(0.01)
    [posted] = fake_webhook.posts
    assert posted.body["title"] == "Spending cap reached"


async def test_backup_notice_is_recorded_once_without_a_channel(engine: AsyncEngine) -> None:
    day = date(2027, 1, 15)
    await backup_failed(engine, T, day)
    await backup_failed(engine, T + 60_000, day)
    [notice] = await notices(engine)
    assert notice.dedupe_key == "backup:2027-01-15"
    title, body = text_of(notice)
    assert title == "Nightly backup failed"
    assert body == (
        "Panoptes could not write last night's copy of its database to /data/backups. "
        "Run `panoptes doctor` to see why."
    )
    assert await recipients(engine, notice.id) == []


async def test_backup_notice_goes_to_the_notice_channels(
    engine: AsyncEngine, box: SecretBox
) -> None:
    phone = await channel(engine, box, "json://example.org/hook")
    await backup_failed(engine, T, date(2027, 1, 15))
    [notice] = await notices(engine)
    assert await recipients(engine, notice.id) == [phone]


async def heartbeat_fails(engine: AsyncEngine, times: int, at_ms: int) -> None:
    for i in range(times):
        async with engine.begin() as conn:
            await record_ping(conn, at_ms + i * MIN, "timeout")


async def heartbeat_url(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        await put_secret(
            conn, box, HEARTBEAT_SECRET, "http://127.0.0.1:9/ping/test-heartbeat-not-real", T
        )


async def test_heartbeat_notice_after_three_failures_once_per_streak(
    engine: AsyncEngine, box: SecretBox
) -> None:
    phone = await channel(engine, box, "json://example.org/hook")
    await heartbeat_url(engine, box)
    await heartbeat_fails(engine, 2, T)
    assert await raise_notices(engine, T + 2 * MIN) == 0
    await heartbeat_fails(engine, 1, T + 2 * MIN)
    assert await raise_notices(engine, T + 3 * MIN) == 1
    await heartbeat_fails(engine, 3, T + 3 * MIN)
    assert await raise_notices(engine, T + 6 * MIN) == 0
    [first] = await notices(engine)
    assert first.dedupe_key == f"heartbeat:{T}"
    assert await recipients(engine, first.id) == [phone]
    title, body = text_of(first)
    assert title == "Heartbeat failing"
    assert body.startswith("Panoptes has not been able to reach your outside monitor since ")
    assert body.endswith(". The monitor will report the hub as down until it can.")
    assert "test-heartbeat" not in body
    async with engine.begin() as conn:
        await record_ping(conn, T + 10 * MIN, None)
    await heartbeat_fails(engine, 3, T + 20 * MIN)
    assert await raise_notices(engine, T + 30 * MIN) == 1
    second = (await notices(engine))[-1]
    assert second.dedupe_key == f"heartbeat:{T + 20 * MIN}"


async def test_heartbeat_notice_names_the_time_in_the_digest_zone(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await channel(engine, box, "json://example.org/hook")
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"digest_timezone": "Europe/London"})
    await heartbeat_url(engine, box)
    # T is 2027-01-15 08:00:00 UTC, which London keeps as its own time in January.
    since = T
    await heartbeat_fails(engine, 3, since)
    assert await raise_notices(engine, since + 3 * MIN) == 1
    [notice] = await notices(engine)
    assert "since 08:00 on 15 January 2027." in text_of(notice)[1]


async def test_heartbeat_notice_waits_for_a_channel(engine: AsyncEngine, box: SecretBox) -> None:
    await heartbeat_url(engine, box)
    await heartbeat_fails(engine, 3, T)
    assert await raise_notices(engine, T + 3 * MIN) == 0
    assert await notices(engine) == []
    await channel(engine, box, "json://example.org/hook")
    assert await raise_notices(engine, T + 4 * MIN) == 1


async def test_no_heartbeat_notice_once_the_address_is_removed(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await channel(engine, box, "json://example.org/hook")
    await heartbeat_fails(engine, 3, T)
    assert await raise_notices(engine, T + 3 * MIN) == 0
