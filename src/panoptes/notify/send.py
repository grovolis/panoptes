"""Sending one message to one channel. The only module that has Apprise send anything.

An address holds credentials, and Apprise and the HTTP library under it log addresses and the
answers they get, so their loggers are silenced, and every failure is reduced to one of a few
fixed sentences that never carry an exception's text.
"""

import asyncio
import logging
import warnings
from dataclasses import dataclass
from typing import Literal

import apprise
from apprise import NotifyFormat, OverflowMode
from urllib3.exceptions import InsecureRequestWarning

import panoptes.notify  # noqa: F401  (silences Apprise's logger before it is used)
from panoptes.notify.addresses import ASSET
from panoptes.notify.message import Format, Message, render

# urllib3 logs each connection with its host and port; in the hub only Apprise uses it.
_urllib3_log = logging.getLogger("urllib3")
_urllib3_log.addHandler(logging.NullHandler())
_urllib3_log.propagate = False
_urllib3_log.setLevel(logging.CRITICAL + 1)


def quiet_warnings() -> None:
    """Stop urllib3's warning about an unverified TLS connection, which names the host and goes
    to standard error through the warnings module rather than a logger."""
    warnings.filterwarnings("ignore", category=InsecureRequestWarning)


quiet_warnings()

type DeliveryError = Literal[
    "refused", "address", "timeout", "failed", "removed", "unreadable", "gone", "no_relay"
]

SENTENCES: dict[DeliveryError, str] = {
    "refused": "The channel did not accept the message.",
    "address": "The channel's address is not one Panoptes can use.",
    "timeout": "The channel did not answer in time.",
    "failed": "Sending to the channel failed.",
    "removed": "The channel was removed before the message was sent.",
    "unreadable": (
        "The channel's address cannot be opened with this hub's secret key. Enter it again."
    ),
    # A paired phone's (`push.py`).
    "gone": "The phone is no longer registered for notifications. Pair it again from the app.",
    "no_relay": "This hub has no push relay set, so it cannot reach a phone (PANOPTES_PUSH_RELAY).",
}
SEND_TIMEOUT_SECONDS = 30.0
_FORMATS: dict[NotifyFormat, Format] = {
    NotifyFormat.HTML: "html",
    NotifyFormat.MARKDOWN: "markdown",
    NotifyFormat.TEXT: "text",
}


@dataclass(frozen=True)
class SendResult:
    ok: bool
    # `removed` and `unreadable` are the courier's, for a delivery it could not send at all.
    error: DeliveryError | None = None


async def send(url: str, message: Message) -> SendResult:
    """Send the message to the channel at this address, once, in at most 30 s."""
    # Again here, since anything that resets the warning filters would otherwise undo it.
    quiet_warnings()
    try:
        async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
            # Apprise blocks; a send cut off by the time-out runs on in its thread until
            # Apprise's own socket time-outs end it.
            return await asyncio.to_thread(_send_now, url, message)
    except TimeoutError:
        return SendResult(False, "timeout")
    except Exception:
        # Its text may quote the address or the channel's answer.
        return SendResult(False, "failed")


def _send_now(url: str, message: Message) -> SendResult:
    try:
        plugin = apprise.Apprise.instantiate(url, asset=ASSET)
    except Exception:
        return SendResult(False, "address")
    if plugin is None:
        return SendResult(False, "address")
    # The format the channel takes, rendered here and named to Apprise, so that it converts
    # nothing; a channel without a place for a title gets it in the body, escaped.
    fmt = _FORMATS.get(plugin.resolve_format(None), "text")
    # Apprise would cut a longer body from the end, taking the link with it and leaving no mark.
    limit = plugin.body_maxlen if plugin.body_maxlen > 0 else None
    title, body = render(message, fmt, title_in_body=plugin.title_maxlen <= 0, max_body=limit)
    plugin.overflow_mode = OverflowMode.TRUNCATE
    sent = plugin.notify(title=title, body=body, body_format=NotifyFormat(fmt))
    return SendResult(True) if sent else SendResult(False, "refused")
