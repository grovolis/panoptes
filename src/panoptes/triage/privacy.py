"""The Strict privacy level: addresses and hostnames hidden behind placeholders before a request
is sent, and mapped back in the answer here and nowhere else.

What is found is what looks like an address or a hostname: an email address, an IPv4 or IPv6
address, a MAC address, a hostname that is the host of a URL, and a dotted name that ends in a
public suffix from a short list (or in one of the suffixes of a home or office network, such as
`local`, `lan` or `box`). Anything else, such as a container's name, a user name, a path or a
hostname of a single word outside a URL, is not found and is sent as it is; `docs/privacy.md`
says so. The one exception is the name of the source a request is about, usually the Docker
host's own single-word name, which is hidden whole as a hostname whatever its shape.

The text given to `find_private` is already redacted, and the marker and the masks of the
fingerprint (`[redacted]`, `<ip>`) hold no character that any pattern here reads, so they pass
through untouched."""

import ipaddress
import re
from bisect import bisect_left
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.store.placeholders import (
    TooManyPlaceholders,
    assign_placeholders,
    load_placeholders,
    touch_placeholders,
)

__all__ = [
    "Gathered",
    "Placeholders",
    "TooManyPlaceholders",
    "UnpreparedValue",
    "build_hidden",
    "find_private",
    "prepare_placeholders",
]

# A short list, of the suffixes that self-hosted setups are likely to use. A suffix that is also
# a file extension or an attribute of an object (`.py`, `.sh`, `.md`, `.name`, `.id`, `.to`,
# `.at`) is left out, since a log is full of those and a hostname hidden by mistake costs the
# model its reading of the line, while one left alone is the less likely mistake.
_PUBLIC_SUFFIXES = frozenset(
    {
        *("com", "org", "net", "edu", "gov", "mil", "int", "io", "dev", "app", "co", "uk"),
        *("de", "fr", "nl", "eu", "us", "ca", "au", "nz", "jp", "cn", "kr", "br", "mx", "es"),
        *("ie", "be", "ch", "se", "fi", "dk", "pt", "cz", "hu", "ro", "ua", "ru", "tw", "hk"),
        *("sg", "za", "gr", "it", "ai", "tv", "xyz", "info", "biz", "cloud", "tech", "site"),
        "online",
    }
)
_PRIVATE_SUFFIXES = frozenset(
    {
        *("local", "lan", "home", "internal", "arpa", "localdomain"),
        # A FRITZ!Box names its network `fritz.box`; the rest are common in offices and labs.
        *("box", "corp", "intranet", "test"),
    }
)
_SUFFIXES = _PUBLIC_SUFFIXES | _PRIVATE_SUFFIXES

# Up to three digits, so that a zero-padded octet (`010`) is one too; the value is unpadded.
_OCTET = r"(?:25[0-5]|2[0-4]\d|[01]?\d?\d)"
_IPV4_ADDRESS = rf"{_OCTET}(?:\.{_OCTET}){{3}}"
# Glued to letters or an underscore is still an address (`conn_192.0.2.10:5432`, `192.0.2.10ms`),
# and so is one followed by more dotted numbers (`192.0.2.10.443`, `192.0.2.10.80`, as tcpdump and
# netstat write a port): the four numbers are hidden and the rest is left. A version of four
# numbers or more is hidden too, which costs the model less than an address sent in clear.
_IPV4 = re.compile(rf"(?<!\d)({_IPV4_ADDRESS})(?!\d)")

# What can be an IPv6 address; `ipaddress` decides whether it is one, so that a time such as
# `12:30:45` is not. A trailing colon is allowed, since `fe80::1: refused` is common. Only a
# hexadecimal digit, a colon or a dot guards it, so that `ip_2001:db8::1` is found; `_ipv6`
# then asks more of one that touches a letter.
_IPV6 = re.compile(
    rf"(?<![0-9a-f:.])((?:[0-9a-f]{{0,4}}:){{2,7}}(?:{_IPV4_ADDRESS}|[0-9a-f]{{1,4}})?)(?![0-9a-f:]|\.\d)",
    re.IGNORECASE,
)

# Six pairs, written with one separator throughout, and not part of a longer run of pairs (an
# EUI-64, or a string of eight two-digit groups that is no IPv6 address either).
_MAC = re.compile(
    r"(?<![0-9A-Fa-f])(?<![0-9A-Fa-f][:-])"
    r"[0-9A-Fa-f]{2}([:-])(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}"
    r"(?![0-9A-Fa-f]|[:-][0-9A-Fa-f])"
)

# Possessive runs, so that a long line without a dot or an `@` costs one pass and not one for
# every start.
_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]++@([A-Za-z0-9-]++(?:\.[A-Za-z0-9-]++)+)"
)
# Whole labels, letters of any script included, so that no part of a name is left behind.
_DOTTED = re.compile(r"(?<![\w-])[\w-]++(?:\.[\w-]++)+")
# The host of a URL, after its scheme and any credentials (the password is redacted by now,
# but the name before it is not). A host that is an address is left to the address patterns.
_URL_HOST = re.compile(
    r"(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]*+://(?:[^\s/?#@]*+@)?([\w~-]++(?:\.[\w~-]++)*+)(?!@)"
)

_TOKEN = re.compile(r"(?<![\w-])(host|ip|email|mac)-(\d+)(?!\w)", re.IGNORECASE)

Found = tuple[str, str, int, int]


def _email(match: re.Match[str]) -> Found | None:
    domain = match.group(1)
    # `package@1.2.3` and `image@sha256:...` are not addresses.
    if not domain.rpartition(".")[2].isalpha() or len(domain.rpartition(".")[2]) < 2:
        return None
    return "email", match.group(0).lower(), match.start(), match.end()


def _dotted(match: re.Match[str]) -> Found | None:
    name = match.group(0)
    labels = name.split(".")
    if labels[-1].lower() not in _SUFFIXES:
        return None
    if any(label.startswith("-") or label.endswith("-") for label in labels):
        return None
    return "host", name.lower(), match.start(), match.end()


def _url_host(match: re.Match[str]) -> Found | None:
    host = match.group(1)
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        return "host", host.lower(), match.start(1), match.end(1)
    return None


def _ipv4(match: re.Match[str]) -> Found | None:
    value = ".".join(str(int(octet)) for octet in match.group(1).split("."))
    return "ip", value, match.start(1), match.end(1)


def _ipv6(match: re.Match[str]) -> Found | None:
    candidate = match.group(1)
    end = match.end(1)
    if candidate.endswith(":") and not candidate.endswith("::"):
        candidate = candidate[:-1]
        end -= 1
    groups = candidate.split(":")
    # A bare `::` is punctuation, and eight groups of two digits are an EUI-64 or a coincidence.
    if candidate.strip(":") == "" or (
        len(groups) == 8 and all(len(group) == 2 for group in groups)
    ):
        return None
    try:
        address = ipaddress.IPv6Address(candidate)
    except ValueError:
        return None
    text = match.string
    touches_letter = (match.start(1) > 0 and text[match.start(1) - 1].isalpha()) or (
        end < len(text) and text[end].isalpha()
    )
    # `std::string` and `Foo::bar` read as `d::` and `::ba` once letters may touch the match,
    # and no real address is made of letters alone.
    if touches_letter and not any(char.isdigit() for char in candidate):
        return None
    return "ip", str(address), match.start(1), end


def _mac(match: re.Match[str]) -> Found | None:
    return "mac", match.group(0).lower().replace("-", ":"), match.start(), match.end()


# In the order that settles a tie of two matches of one length.
_FINDERS = (
    (_EMAIL, _email),
    (_URL_HOST, _url_host),
    (_IPV6, _ipv6),
    (_IPV4, _ipv4),
    (_MAC, _mac),
    (_DOTTED, _dotted),
)


def find_private(text: str) -> list[Found]:
    """What in `text` is an email, IP or MAC address or hostname, as (kind, value, start, end) in
    order and without overlap. Where matches overlap the longest is kept, so that a URL's host
    wins over the address in it and an email over its domain. A value is normalised: lower case
    for hosts, emails and MACs (with `:`), and the compressed form of an IPv6 address."""
    candidates: list[Found] = []
    for pattern, read in _FINDERS:
        for match in pattern.finditer(text):
            found = read(match)
            if found is not None:
                candidates.append(found)
    # Longest first; sorted() is stable, so a tie keeps the order of the finders.
    candidates.sort(key=lambda found: found[2] - found[3])
    kept: list[Found] = []
    starts: list[int] = []
    for found in candidates:
        index = bisect_left(starts, found[2])
        if index > 0 and kept[index - 1][3] > found[2]:
            continue
        if index < len(kept) and kept[index][2] < found[3]:
            continue
        kept.insert(index, found)
        starts.insert(index, found[2])
    return kept


class UnpreparedValue(Exception):
    """`hide` met a value that `prepare_placeholders` was not given, which would otherwise be
    sent as it is. The value is not in the message."""

    def __init__(self) -> None:
        super().__init__("A private value was not prepared for hiding.")


class Placeholders:
    """The placeholders of one request. The numbers come from the store, so a value has the same
    one in every request, and `hide` and `reveal` only read and keep what this request used."""

    def __init__(self, numbers: Mapping[tuple[str, str], int]) -> None:
        self._numbers = dict(numbers)
        self._used: dict[str, tuple[str, str]] = {}

    @classmethod
    def revealing(cls, used: Mapping[str, tuple[str, str]]) -> Placeholders:
        """Placeholders that only reveal, for tokens handed out by earlier requests: a
        conversation's data was hidden when the thread began."""
        made = cls({})
        made._used.update(used)
        return made

    def hide(self, text: str) -> str:
        """`text` with each address and hostname in it replaced by its placeholder. A value that
        was not prepared is refused, never sent."""
        parts: list[str] = []
        position = 0
        for kind, value, start, end in find_private(text):
            number = self._numbers.get((kind, value))
            if number is None:
                raise UnpreparedValue
            token = f"{kind}-{number}"
            self._used[token] = (kind, value)
            parts.append(text[position:start])
            parts.append(token)
            position = end
        parts.append(text[position:])
        return "".join(parts)

    def hide_name(self, name: str) -> str:
        """The placeholder of a name hidden whole as a hostname, whatever it looks like."""
        if not name:
            return name
        value = name.lower()
        number = self._numbers.get(("host", value))
        if number is None:
            raise UnpreparedValue
        token = f"host-{number}"
        self._used[token] = ("host", value)
        return token

    def reveal(self, text: str) -> str:
        """`text` with each placeholder this request handed out replaced by its value. Whole
        tokens only (`host-1` is not read in `host-10`), and the value is not read again."""

        def value(match: re.Match[str]) -> str:
            known = self._used.get(match.group(0).lower())
            return match.group(0) if known is None else known[1]

        return _TOKEN.sub(value, text)

    def reveal_in_words(self, text: str) -> str:
        """`reveal`, but a token this request handed out is restored even inside a word: a
        source name is hidden wherever it runs into other words ("spins" goes as `shost-1ns`), and
        text that is kept must read as it was written. Not for triage's verdicts, where a token
        the model made up beside other letters stays as it is."""
        if not self._used or not text:
            return text
        # Longest first, and never followed by a digit, so that `host-1` is not read in `host-10`.
        ordered = sorted(self._used, key=len, reverse=True)
        # One group for each token, so that what matched is known by its group and not by its
        # case, which IGNORECASE folds further than `lower` does (the long s matches `s`).
        pattern = re.compile(
            "(?:" + "|".join(f"({re.escape(token)})" for token in ordered) + r")(?!\d)",
            re.IGNORECASE,
        )
        return pattern.sub(lambda match: self._used[ordered[(match.lastindex or 1) - 1]][1], text)

    @property
    def used(self) -> Mapping[str, tuple[str, str]]:
        """Token to (kind, value), for those handed out so far."""
        return dict(self._used)


async def prepare_placeholders(
    conn: AsyncConnection, texts: Iterable[str], names: Iterable[str] = (), *, now_ms: int
) -> Placeholders:
    """Give a number to every private value in `texts`, which are the strings of the request as
    they will be hidden (already redacted), and to each of `names`, which are hidden whole, and
    return the `Placeholders` that hide them. The numbers, and `now_ms` as when each value was
    last used, are written in the caller's transaction, so they are kept only if it commits;
    past the limit on how many there are, `TooManyPlaceholders` is raised and the request must
    not be sent."""
    wanted = _wanted(texts, names)
    if not wanted:
        return Placeholders({})
    # The stamp first: a write, so that the transaction holds the lock before it reads and
    # housekeeping cannot forget a value between the read and the stamp.
    await touch_placeholders(conn, wanted, now_ms)
    numbers = await load_placeholders(conn, wanted)
    missing = [pair for pair in wanted if pair not in numbers]
    if missing:
        numbers.update(await assign_placeholders(conn, missing, now_ms=now_ms))
    return Placeholders(numbers)


async def known_placeholders(
    conn: AsyncConnection, texts: Iterable[str], names: Iterable[str] = (), *, now_ms: int
) -> Placeholders:
    """`prepare_placeholders` for a request that must write nothing, as an assessment's preview:
    the numbers the store holds already, neither stamped as used nor added to. Raises
    `UnpreparedValue` when a value has none, and the request must not be sent."""
    wanted = _wanted(texts, names)
    numbers = await load_placeholders(conn, wanted) if wanted else {}
    if any(pair not in numbers for pair in wanted):
        raise UnpreparedValue
    return Placeholders(numbers)


def _wanted(texts: Iterable[str], names: Iterable[str]) -> dict[tuple[str, str], None]:
    # The names first, as the source comes first in a request.
    wanted: dict[tuple[str, str], None] = {("host", name.lower()): None for name in names if name}
    for text in texts:
        for kind, value, _, _ in find_private(text):
            wanted[(kind, value)] = None
    return wanted


class Gathered:
    """A `hide` that hides nothing and keeps what it was given, so that a first build of a
    request tells what is to be numbered."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.names: list[str] = []

    def __call__(self, text: str) -> str:
        self.texts.append(text)
        return text

    def name(self, text: str) -> str:
        self.names.append(text)
        return text


class Prepare(Protocol):
    def __call__(
        self, conn: AsyncConnection, texts: Iterable[str], names: Iterable[str], *, now_ms: int
    ) -> Awaitable[Placeholders]: ...


async def build_hidden[T](
    engine: AsyncEngine,
    build: Callable[..., T],
    prepare: Prepare | None = None,
    *,
    now_ms: int,
) -> tuple[T, Placeholders]:
    """A request built under Strict. `build` takes `hide` and `hide_name`; a first build only
    gathers what is to be hidden and is never sent, the numbers are committed in a transaction of
    their own, stamped as used at `now_ms`, and the request is then built again with them. Raises
    `TooManyPlaceholders` past the limit, when the request must not be sent. `prepare` numbers
    the values, by default `prepare_placeholders`."""
    seen = Gathered()
    build(hide=seen, hide_name=seen.name)
    async with engine.begin() as conn:
        placeholders = await (prepare or prepare_placeholders)(
            conn, seen.texts, seen.names, now_ms=now_ms
        )
    return build(hide=placeholders.hide, hide_name=placeholders.hide_name), placeholders
