"""The heartbeat: one plain `GET` to an outside monitor after each recorded pass, so that a hub
that stops, hangs or loses its network is noticed by something that is not the hub.

The address usually holds the monitor's token in its path or query, so it is a secret: it is
never logged, returned or put in a notification. The request is made on a bare transport rather
than an `httpx.AsyncClient`, whose logger records every request's URL at INFO, and httpcore's
trace records, which name the host, are dropped while it is sent.
"""

import asyncio
import logging
import string
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from urllib.parse import urlsplit

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.errors import log_unexpected
from panoptes.pipeline.runner import RunSummary
from panoptes.store.heartbeat import SECRET, record_ping
from panoptes.store.secrets import get_secret
from panoptes.store.settings import lock_settings

logger = logging.getLogger(__name__)

# The whole request, connecting included; a test shrinks it.
TIMEOUT_SECONDS = 10.0
MAX_URL = 2_000
ADDRESS = (
    "The address must be an http or https address with no user name or password, at most "
    f"{MAX_URL} characters."
)
SENTENCES: Mapping[str, str] = {
    "unreachable": "The monitor could not be reached.",
    "timeout": "The monitor did not answer within 10 seconds.",
    "redirect": (
        "The monitor answered with a redirect; give Panoptes the address it redirects to."
    ),
    "status": "The monitor answered with an error status.",
}
# Printable ASCII without the space: anything else would have to be quoted, and a monitor's
# address never needs it.
_ALLOWED = frozenset(string.ascii_letters + string.digits + string.punctuation)

type Send = Callable[[str], Awaitable[str | None]]

# Set only inside `ping`'s own task context, so that httpcore's records for the model providers
# and Home Assistant are left as they are.
_pinging: ContextVar[bool] = ContextVar("heartbeat_pinging", default=False)


class _WhileNotPinging(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _pinging.get()


# A logger's filter sees only the records logged to it, so each of httpcore's is given one.
for _name in ("connection", "http11", "http2", "proxy", "socks"):
    logging.getLogger(f"httpcore.{_name}").addFilter(_WhileNotPinging())


def check_heartbeat_url(value: object) -> str:
    """The address as it will be stored, or `ValueError` with the one sentence and no part of
    the value."""
    if not isinstance(value, str):
        raise ValueError(ADDRESS)
    # What a paste leaves around it.
    url = value.strip()
    if not url or len(url) > MAX_URL or not set(url) <= _ALLOWED or "#" in url:
        raise ValueError(ADDRESS)
    try:
        parts = urlsplit(url)
        port_ok = parts.port is None or parts.port > 0
        httpx.URL(url)
    except ValueError, httpx.InvalidURL:
        raise ValueError(ADDRESS) from None
    if (
        parts.scheme.lower() not in {"http", "https"}
        or not parts.hostname
        or "@" in parts.netloc
        or not port_ok
    ):
        raise ValueError(ADDRESS)
    return url


async def ping(url: str) -> str | None:
    """Send the heartbeat: None when the monitor answered with a 2xx status, else the key of
    the sentence for what went wrong. Never raises, and never follows a redirect."""
    token = _pinging.set(True)
    transport = httpx.AsyncHTTPTransport()
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            response = await transport.handle_async_request(
                httpx.Request("GET", url, headers={"User-Agent": "Panoptes"})
            )
            await response.aclose()
    except TimeoutError:
        return "timeout"
    except Exception:
        # The exception is dropped: httpx's own words can quote the address.
        return "unreachable"
    finally:
        await transport.aclose()
        _pinging.reset(token)
    if 200 <= response.status_code < 300:
        return None
    if 300 <= response.status_code < 400:
        return "redirect"
    return "status"


async def ping_stored(
    engine: AsyncEngine,
    box: SecretBox,
    clock: Callable[[], int],
    send: Send,
    *,
    test: bool = False,
) -> tuple[bool, str | None] | None:
    """Ping the stored address and record how it went (as a test ping, which counts towards no
    notice, when `test`): None when no address is stored, else whether it was answered and the
    failure's key. Nothing is recorded if the address was changed or removed while it was being
    pinged. The key opening the address is the caller's to handle."""
    async with engine.connect() as conn:
        url = await get_secret(conn, box, SECRET)
    if url is None:
        return None
    problem = await send(url)
    async with engine.begin() as conn:
        # Locked first, so that an address being saved just now is seen and not the one before.
        await lock_settings(conn)
        if await get_secret(conn, box, SECRET) == url:
            await record_ping(conn, clock(), problem, test=test)
    return problem is None, problem


class Heartbeat:
    def __init__(
        self,
        engine: AsyncEngine,
        box: SecretBox,
        *,
        clock: Callable[[], int],
        healthy: Callable[[int], bool],
        send: Send = ping,
    ) -> None:
        self._engine = engine
        self._box = box
        self._clock = clock
        self._healthy = healthy
        self._send = send

    async def after_pass(self, summary: RunSummary) -> None:
        """The scheduler's hook. A pass that was not recorded or did not run to its end holding
        the run lease, or a hub whose notifier or digest is stuck, sends nothing, so that the
        monitor sees the hub as down. Never raises."""
        if summary.run_id is None or not summary.completed:
            return
        try:
            if not self._healthy(self._clock()):
                return
            pinged = await ping_stored(self._engine, self._box, self._clock, self._send)
        except Exception as exc:
            log_unexpected(logger, "the heartbeat", exc, level=logging.WARNING)
            return
        if pinged is not None and pinged[1] is not None:
            logger.warning("The heartbeat to the outside monitor failed: %s.", pinged[1])
