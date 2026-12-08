import asyncio
import logging
import threading
import warnings
from dataclasses import replace

import pytest
from apprise.plugins.custom_json import NotifyJSON
from urllib3.exceptions import InsecureRequestWarning

from fakes.notify import FakeSmtp, FakeWebhook
from panoptes.notify import send as send_module
from panoptes.notify.addresses import EmailForm, email_url
from panoptes.notify.email_html import DARK
from panoptes.notify.message import Item, Message, Section
from panoptes.notify.send import SENTENCES, SendResult, send

PASSWORD = "not-a-real-password"  # noqa: S105  (made up for the tests)
HOSTILE = "<img src=x onerror=alert(1)> **now** @everyone"


def message() -> Message:
    return Message(
        "Disk full on web",
        (Section("Summary", HOSTILE, True), Section(None, "Sent by Panoptes.", False)),
        None,
    )


async def test_sends_to_json_webhook(fake_webhook: FakeWebhook) -> None:
    result = await send(fake_webhook.url(), message())
    assert result == SendResult(True, None)
    [posted] = fake_webhook.posts
    assert posted.path == "/hook"
    assert posted.body["title"] == "Disk full on web"
    # Plain text: unchanged except the broken mention.
    assert "<img src=x" in posted.body["message"]
    assert "@\u200beveryone" in posted.body["message"]


async def test_sends_to_form_webhook(fake_webhook: FakeWebhook) -> None:
    assert await send(fake_webhook.url("form"), message()) == SendResult(True, None)
    [posted] = fake_webhook.posts
    assert posted.body["title"] == "Disk full on web"


async def test_a_message_is_never_split(fake_webhook: FakeWebhook) -> None:
    long = Message("T", (Section(None, "x" * 7_000, True),), None)
    # Cut rather than sent in pieces, whatever the address asks for.
    assert await send(fake_webhook.url() + "?overflow=split", long) == SendResult(True, None)
    assert len(fake_webhook.posts) == 1


async def test_the_cut_is_at_the_services_own_limit(
    fake_webhook: FakeWebhook, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As Pushover's 1 024 characters: cut by Panoptes, so that the link survives, rather than
    # by Apprise from the end.
    monkeypatch.setattr(NotifyJSON, "body_maxlen", 1_024)
    long = Message("T", (Section(None, "y" * 3_000, True),), "https://example.org/issues/7")
    assert await send(fake_webhook.url(), long) == SendResult(True, None)
    [posted] = fake_webhook.posts
    sent = posted.body["message"]
    assert len(sent) <= 1_024 and "…" in sent
    assert sent.endswith("https://example.org/issues/7")


async def test_sends_email(fake_smtp: FakeSmtp) -> None:
    result = await send(fake_smtp.url(), message())
    assert result == SendResult(True, None)
    [mail] = fake_smtp.messages
    assert mail["Subject"] == "Disk full on web"
    html_part = mail.get_body(("html",))
    assert html_part is not None
    content = html_part.get_content()
    assert "<img" not in content and "&lt;img src=x" in content
    assert "max-width:600px" in content and ">Summary</h2>" in content


async def test_email_is_the_layout_with_a_readable_plain_part(fake_smtp: FakeSmtp) -> None:
    m = Message(
        "3 problems on worker",
        (Section("Summary", HOSTILE, True), Section("Next step", "Restart it.", True)),
        None,
        items=(
            (
                "Problems",
                (Item(HOSTILE, "worker on nas", "", "https://panoptes.example.org/issues/7"),),
            ),
        ),
        footer="Sent because this channel takes alerts. Change it in Settings, Notifications.",
    )
    assert await send(fake_smtp.url(), m) == SendResult(True, None)
    [mail] = fake_smtp.messages
    # Apprise sends the HTML with a plain-text part it writes from it.
    assert mail.get_content_type() == "multipart/alternative"
    html_part, text_part = mail.get_body(("html",)), mail.get_body(("plain",))
    assert html_part is not None and text_part is not None
    page = html_part.get_content()
    assert page.startswith("<!DOCTYPE html>") and "max-width:600px" in page
    assert f"<style>{DARK}</style>" in page
    assert '<a href="https://panoptes.example.org/issues/7"' in page
    assert "<img" not in page and "@\u200beveryone" in page
    plain = text_part.get_content().splitlines()
    escaped_back = HOSTILE.replace("@", "@\u200b")
    assert plain == [
        "Panoptes",
        "3 problems on worker",
        "Summary",
        escaped_back,
        "Next step",
        "Restart it.",
        "Problems",
        escaped_back,
        "worker on nas",
        "Sent because this channel takes alerts. Change it in Settings, Notifications.",
    ]


async def test_email_from_the_form_carries_the_sender_name(fake_smtp: FakeSmtp) -> None:
    form = EmailForm(
        "127.0.0.1", fake_smtp.port, "none", "", "", "hub@example.org", "owner@example.org"
    )
    named = email_url(replace(form, sender_name="Smith, Panoptes"))
    assert await send(named, message()) == SendResult(True, None)
    assert await send(email_url(form), message()) == SendResult(True, None)
    with_name, bare = fake_smtp.messages
    assert with_name["From"].addresses[0].display_name == "Smith, Panoptes"
    assert str(with_name["From"]) == '"Smith, Panoptes" <hub@example.org>'
    assert with_name["From"].addresses[0].addr_spec == "hub@example.org"
    assert str(bare["From"]) == "hub@example.org"
    assert with_name["To"].addresses[0].addr_spec == "owner@example.org"


async def test_email_from_the_literal_default_name(fake_smtp: FakeSmtp) -> None:
    form = EmailForm(
        "127.0.0.1",
        fake_smtp.port,
        "none",
        "",
        "",
        "hub@example.org",
        "owner@example.org",
        "Panoptes",
    )
    assert await send(email_url(form), message()) == SendResult(True, None)
    [mail] = fake_smtp.messages
    assert str(mail["From"]) == "Panoptes <hub@example.org>"


async def test_failed_send_never_shows_the_address(
    fake_webhook: FakeWebhook, caplog: pytest.LogCaptureFixture
) -> None:
    fake_webhook.answer(500)
    url = fake_webhook.url(login=f"owner:{PASSWORD}@")
    caplog.set_level(logging.DEBUG)
    result = await send(url, message())
    assert result == SendResult(False, "refused")
    assert len(fake_webhook.posts) == 1
    assert PASSWORD not in caplog.text and "127.0.0.1" not in caplog.text


async def test_refused_email_never_shows_the_address(
    fake_smtp: FakeSmtp, caplog: pytest.LogCaptureFixture
) -> None:
    fake_smtp.refuse = True
    caplog.set_level(logging.DEBUG)
    result = await send(fake_smtp.url(), message())
    assert result == SendResult(False, "refused")
    assert "127.0.0.1" not in caplog.text and "example.org" not in caplog.text


async def test_an_email_login_the_server_refuses_never_shows_the_address(
    fake_smtp: FakeSmtp, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    # The server offers no login over plain text, so Apprise's login fails.
    result = await send(fake_smtp.url(login=f"owner:{PASSWORD}@"), message())
    assert not result.ok and result.error in ("refused", "failed")
    assert fake_smtp.messages == []
    captured = capsys.readouterr()
    for text in (caplog.text, captured.out, captured.err):
        assert PASSWORD not in text and "127.0.0.1" not in text


async def test_an_address_apprise_cannot_use(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    assert await send(f"nope://owner:{PASSWORD}@example.org", message()) == SendResult(
        False, "address"
    )
    assert PASSWORD not in caplog.text


async def test_an_exception_is_a_fixed_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(url: str, message: Message) -> SendResult:
        raise RuntimeError(f"failed for {url}")

    monkeypatch.setattr(send_module, "_send_now", explode)
    assert await send(f"json://owner:{PASSWORD}@example.org", message()) == SendResult(
        False, "failed"
    )


async def test_a_send_that_hangs_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def hang(url: str, message: Message) -> SendResult:
        release.wait(5)
        return SendResult(True, None)

    monkeypatch.setattr(send_module, "_send_now", hang)
    monkeypatch.setattr(send_module, "SEND_TIMEOUT_SECONDS", 0.05)
    try:
        assert await send("json://example.org", message()) == SendResult(False, "timeout")
    finally:
        release.set()
        # Lets the worker thread end before the loop closes.
        await asyncio.sleep(0.01)


def test_every_error_has_a_sentence() -> None:
    assert SENTENCES == {
        "refused": "The channel did not accept the message.",
        "address": "The channel's address is not one Panoptes can use.",
        "timeout": "The channel did not answer in time.",
        "failed": "Sending to the channel failed.",
        "removed": "The channel was removed before the message was sent.",
        "unreadable": (
            "The channel's address cannot be opened with this hub's secret key. Enter it again."
        ),
        "gone": "The phone is no longer registered for notifications. Pair it again from the app.",
        "no_relay": (
            "This hub has no push relay set, so it cannot reach a phone (PANOPTES_PUSH_RELAY)."
        ),
    }


async def test_the_unverified_tls_warning_is_silenced(fake_webhook: FakeWebhook) -> None:
    # urllib3 names the host in it, through the warnings module rather than a logger.
    await send(fake_webhook.url(), message())
    with warnings.catch_warnings(record=True) as caught:
        warnings.warn("Unverified HTTPS request to host 192.0.2.7", InsecureRequestWarning, 1)
    assert caught == []
