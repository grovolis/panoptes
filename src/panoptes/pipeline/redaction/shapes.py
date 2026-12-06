"""Secrets recognisable on their own: private key blocks, provider tokens, webhooks, URLs.

Each token shape is searched for separately over the whole text, so the body of one token can
never hide the start of the next. A find counts wherever it is if its prefix is unmistakable
(`AKIA`, `ghp_`, `AIza`), and otherwise where it starts at a boundary (not directly after a
letter or a digit) or inside or directly after a token that already counts, which is how
tokens that touch are all found in one pass. What counts is replaced together with the rest
of the unbroken run of word characters it sits in, and finds that overlap or touch become one
marker. No shape looks at the character that follows it to decide whether it is a token.
"""

import heapq
import re
from collections.abc import Iterator

from panoptes.pipeline.redaction.text import BLANK, BLANKS, REDACTED, end_of

# From the armour line to the matching end line, across joined lines. A block whose end the line
# limit cut off is redacted to the end of the text. The armour lines are kept: the kind of key is
# useful and secret-free.
_PRIVATE_KEY = re.compile(
    r"(-{5}BEGIN[ A-Z0-9]{0,40}PRIVATE KEY(?: BLOCK)?-{5})"
    r"(?:.*?(-{5}END[ A-Z0-9]{0,40}PRIVATE KEY(?: BLOCK)?-{5})|.*)",
    re.DOTALL | re.IGNORECASE | re.ASCII,
)


def _private_key(found: re.Match[str]) -> str:
    return f"{found.group(1)}{REDACTED}{found.group(2) or ''}"


def redact_private_keys(text: str) -> str:
    return _PRIVATE_KEY.sub(_private_key, text)


# --- tokens --------------------------------------------------------------------------------------

# A body whose alphabet holds the letters of its own prefix but not all of it (`ghp_` has an
# underscore that the body cannot) stops before the next prefix, or it would take those letters
# from a second token of its kind and leave the rest of that token behind. Every repetition is
# possessive or bounded, and none is guarded by what comes after it.
_ANYWHERE = (
    # AWS access key ids, long-lived and temporary, with the secret access key when it follows.
    rf"(?:AKIA|ASIA)[A-Z0-9]{{16}}(?:(?:[:,]{BLANK}?|{BLANK}+)"
    r"(?:(?!(?:AKIA|ASIA)[A-Z0-9]{16})[A-Za-z0-9/+]){40,}+=*+)?",
    # GitHub tokens: personal, OAuth, user-to-server, server-to-server, refresh, fine-grained.
    r"gh[pousr]_(?:(?!gh[pousr]_)[A-Za-z0-9]){20,}+",
    r"github_pat_\w{20,}+",
    # Slack tokens.
    r"xox[a-z]-[A-Za-z0-9-]{8,}+",
    # Google API keys, GitLab and Docker Hub tokens.
    r"AIza[\w-]{35}",
    r"glpat-[\w-]{20,}+",
    r"dckr_pat_[\w-]{20,}+",
    # Together AI, DigitalOcean (personal, OAuth and refresh), Shopify and age secret keys.
    r"tgp_v1_[\w-]{32,}+",
    r"do[opr]_v1_[a-f0-9]{64}",
    r"shp(?:at|ss|ca|pa)_[a-fA-F0-9]{32}",
    r"AGE-SECRET-KEY-1[0-9A-Z]{58}",
    # Panoptes's own owner, access and refresh tokens and authorisation codes, whose exact length
    # makes them unmistakable wherever they start.
    r"pn[oarc]_[\w-]{43}",
)
# These prefixes also end ordinary words (`task-`, `shelf_`, `pnpm_`), so a token of these
# shapes has to start at a boundary or touch another token.
_AT_A_BOUNDARY = (
    # Keys shaped `sk-…`, as several model providers issue them, and Stripe's secret keys.
    r"sk-[\w-]{20,}+",
    r"[rs]k_(?:live|test)_(?:(?![rs]k_(?:live|test)_)[A-Za-z0-9]){16,}+",
    # npm and Hugging Face tokens.
    r"npm_[A-Za-z0-9]{36}",
    r"hf_(?:(?!hf_)[A-Za-z0-9]){30,}+",
    # Groq, xAI and Fireworks keys, three of the model providers Panoptes offers, and SendGrid's.
    r"gsk_[A-Za-z0-9]{52}",
    r"xai-[A-Za-z0-9]{80}",
    # Fireworks keys are 24 letters and digits. A firmware file is named the same way
    # (`fw_8a1f….bin`), so this one shape, alone, declines a run that ends in a firmware file's
    # extension, `.bin`, `.fw` or `.ucode`, and nothing else.
    r"fw_[A-Za-z0-9]{24}(?!(?>[A-Za-z0-9]*)\.(?i:bin|fw|ucode)(?![A-Za-z0-9_-]))",
    r"SG\.[\w-]{22}\.[\w-]{43}",
)
_TOKENS = tuple(
    (re.compile(shape, re.ASCII), anywhere)
    for shapes, anywhere in ((_ANYWHERE, True), (_AT_A_BOUNDARY, False))
    for shape in shapes
)
# Telegram bot tokens, which also appear in the path of the Bot API's URLs (`/bot<token>/`), so
# letters may come directly before one; only a longer run of digits says it is something else.
_TELEGRAM = re.compile(r"[0-9]{8,10}:[\w-]{35}", re.ASCII)
# A JSON Web Token, which is also what a Home Assistant long-lived access token is: a segment
# that starts `eyJ`, then two more, joined by dots.
_JWT_SEGMENT = re.compile(r"[\w-]*+", re.ASCII)
_JWT_REST = re.compile(r"\.[\w-]++\.([\w-]*+)", re.ASCII)
_JWT_AT_BOUNDARY = re.compile(r"(?<![A-Za-z0-9])eyJ", re.ASCII)
_RUN = re.compile(r"[\w-]*+", re.ASCII)

Find = tuple[int, int, bool]  # start, end, whether it starts at a boundary


def _after_alphanumeric(text: str, start: int) -> bool:
    before = text[start - 1] if start else ""
    return before.isascii() and before.isalnum()


def _after_digit(text: str, start: int) -> bool:
    before = text[start - 1] if start else ""
    return before.isascii() and before.isdigit()


def _prefixed(pattern: re.Pattern[str], anywhere: bool, text: str) -> Iterator[Find]:
    for found in pattern.finditer(text):
        yield found.start(), found.end(), anywhere or not _after_alphanumeric(text, found.start())


def _telegram(text: str) -> Iterator[Find]:
    for found in _TELEGRAM.finditer(text):
        yield found.start(), found.end(), not _after_digit(text, found.start())


def _json_web_tokens(text: str) -> Iterator[Find]:
    """Every `eyJ` with two more dotted segments after its own, a segment at a time.

    The last segment, the signature, may be empty only after a payload that is itself JSON
    (`eyJ….eyJ….`): otherwise the payload and signature of a token would be taken for the
    start of another, and the full stop after a token for part of it. Only the first `eyJ` of
    a segment is tried, with the first one at a boundary if that is a different one, since any
    other in the same segment would end in the same place. A segment is read by its own search
    and by those of the two segments before it, so the scan stays linear.
    """
    position = text.find("eyJ")
    while position >= 0:
        segment_end = end_of(_JWT_SEGMENT, text, position)
        rest = _JWT_REST.match(text, segment_end) if segment_end > position + 3 else None
        if rest is not None and (rest.group(1) or text.startswith("eyJ", segment_end + 1)):
            # Inside a word the letters are usually a name (`monkeyJob.run.now`), unless both
            # segments are as long as a real header and payload (`Bearer%20eyJ…`).
            long_enough = min(segment_end - position, rest.start(1) - segment_end - 2) >= 20
            at_boundary = long_enough or not _after_alphanumeric(text, position)
            yield position, rest.end(), at_boundary
            if not at_boundary:
                later = _JWT_AT_BOUNDARY.search(text, position + 1, segment_end)
                if later is not None:
                    yield later.start(), rest.end(), True
        position = text.find("eyJ", segment_end)


def redact_tokens(text: str) -> str:
    finds = heapq.merge(
        *(_prefixed(pattern, anywhere, text) for pattern, anywhere in _TOKENS),
        _telegram(text),
        _json_web_tokens(text),
    )
    pieces: list[str] = []
    copied = 0
    start = end = -1  # the stretch being redacted, which later finds may extend
    for found_start, found_end, at_boundary in finds:
        if start >= 0 and found_start <= end:
            if found_end > end:
                end = end_of(_RUN, text, found_end)
        elif at_boundary:
            if start >= 0:
                pieces += (text[copied:start], REDACTED)
                copied = end
            start, end = found_start, end_of(_RUN, text, found_end)
    if start < 0:
        return text
    pieces += (text[copied:start], REDACTED, text[end:])
    return "".join(pieces)


# --- webhooks ------------------------------------------------------------------------------------

# The secret part of a webhook URL is its path.
_WEBHOOK = re.compile(
    r"((?:hooks\.slack\.com/(?:services|workflows|triggers)|discord(?:app)?\.com/api/webhooks)/)"
    r"([\w/-]++)",
    re.IGNORECASE | re.ASCII,
)


def _webhook(found: re.Match[str]) -> str:
    return found.group(1) + REDACTED


def redact_webhooks(text: str) -> str:
    return _WEBHOOK.sub(_webhook, text)


# --- credentials in URLs -------------------------------------------------------------------------

# The start of a URL, for finding its user information. JSON escapes the slashes as `\/`.
_URL_START = re.compile(r"(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]{0,31}:(?://|\\/\\/)", re.ASCII)
# How far a URL can reach: to white space or a quote, or, inside quotes, to the closing quote.
_URL_EXTENT = re.compile(rf"[^{BLANKS}\n\"'<>]*+")
_URL_IN_QUOTES = {
    '"': re.compile(r'(?:[^"\\\n]|\\.)*+'),
    "'": re.compile(r"(?:[^'\\\n]|\\.)*+"),
}
_URL_STOP = re.compile(rf"[/?#{BLANKS}]")
_PORT = re.compile(r"[0-9]+", re.ASCII)
# Credentials before a host with no scheme in front: `rsync user:password@host:/data`. The user
# stays. Neither part may hold a bracket, so a marker is never read as a password.
_BARE_USERINFO = re.compile(
    rf"(?<![\w.%+:/@\[\]-])([A-Za-z0-9._%+-]{{1,64}}):([^{BLANKS}\n:@/\"'<>\[\]]{{1,128}})@",
    re.ASCII,
)
# A UNC-style address with no scheme (`//user:password@nas/share`), as `mount` and Samba log it.
_SLASHED_USERINFO = re.compile(
    rf"(?<![\w:/])//([A-Za-z0-9._%+-]{{1,64}}):([^{BLANKS}\n:@/\"'<>\[\]]{{1,128}})@",
    re.ASCII,
)
# An image reference with a digest (`nginx:1.25@sha256:…`) has the same outline.
_DIGESTS = ("sha256:", "sha512:")


def _is_host(name: str) -> bool:
    """Whether what stands before `:<digits>` in a URL can only be a host, not a user name."""
    return "." in name or name.startswith("[") or name.lower() == "localhost"


def _userinfo_end(url: str) -> int:
    """Where the user information of a URL (without its scheme) ends, or -1 if it has none.

    The usual case is an `@` before the first `/`, `?`, `#` or blank, and the last such `@`
    ends it. A password can hold those characters unencoded, so when no `@` comes before them,
    a colon before them means credentials up to the last `@` (`u:pa/ss@host`). The colon is
    read as a port, and the `@` as part of the path, only where the name before it has a dot or
    is `localhost`: `host.example:8443/users/bob@x` is left alone, where `guest:2024/x@rabbit`
    is a password that starts with digits. Without a colon, `host/path/user@example` is a path.
    """
    last = url.rfind("@")
    if last <= 0:
        return -1
    stop = _URL_STOP.search(url, 0, last)
    if stop is None:
        return last
    early = url.rfind("@", 0, stop.start())
    if early >= 0:
        return early
    colon = url.rfind(":", 0, stop.start())
    if colon < 0:
        return -1
    if _PORT.fullmatch(url, colon + 1, stop.start()) is not None and _is_host(url[:colon]):
        return -1
    return last


def redact_url_userinfo(text: str) -> str:
    """Replace the user information of every URL, keeping the scheme and the host.

    The user name goes too: it is often a token, and the host is what diagnoses a failure. The
    scan moves past each URL it reads, so a long run of URL-like text is read once.
    """
    pieces: list[str] = []
    copied = position = 0
    while (found := _URL_START.search(text, position)) is not None:
        start = found.end()
        opener = text[found.start() - 1] if found.start() else ""
        end = end_of(_URL_IN_QUOTES.get(opener, _URL_EXTENT), text, start)
        userinfo = _userinfo_end(text[start:end])
        if userinfo > 0:
            pieces += (text[copied:start], REDACTED)
            copied = start + userinfo
        position = max(end, start)
    pieces.append(text[copied:])
    return "".join(pieces)


def _bare_userinfo(found: re.Match[str]) -> str:
    if found.string.startswith(_DIGESTS, found.end()):
        return found.group(0)
    return f"{found.group(1)}:{REDACTED}@"


def redact_bare_userinfo(text: str) -> str:
    text = _SLASHED_USERINFO.sub(lambda found: f"//{found.group(1)}:{REDACTED}@", text)
    return _BARE_USERINFO.sub(_bare_userinfo, text)
