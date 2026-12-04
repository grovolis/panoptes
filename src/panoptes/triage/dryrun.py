"""What a dry run says about the requests it would have sent, and, for `run-once`, the
notifications.

Every request here has been through the redactor and the privacy level already, so what is shown
is what would have left the machine; a key is never read for a dry run, so it cannot be shown.
The model's own instructions are the same bytes in every request of a job and are told once for
each job. A request without a stream is the digest's, the topic tidy-up's or a story's, told
apart by its instructions.
"""

import logging
from typing import Any

from panoptes.display import shown
from panoptes.triage.request import BuiltRequest, StreamRef
from panoptes.triage.story_request import FIXED as STORY_FIXED
from panoptes.triage.tidy import FIXED as TIDY_FIXED

logger = logging.getLogger(__name__)


def _job(stream: StreamRef | None, built: BuiltRequest) -> str:
    if stream is not None:
        return "triage"
    if built.request.fixed == STORY_FIXED:
        return "story"
    return "tidy-up" if built.request.fixed == TIDY_FIXED else "digest"


_PLACES = {"tidy-up": "the topic tidy-up", "story": "a story's words", "digest": "the digest"}


def _where(stream: StreamRef | None, built: BuiltRequest) -> str:
    if stream is None:
        return _PLACES[_job(stream, built)]
    return stream.source if stream.stream is None else f"{stream.source} / {stream.stream}"


def _lines(text: str) -> list[str]:
    # `shown` would turn a line break into its escape, so each line is made safe on its own.
    return [shown(line) for line in text.splitlines()]


def _heading(number: int, stream: StreamRef | None, built: BuiltRequest) -> str:
    request = built.request
    return (
        f"Request {number}, {shown(_where(stream, built))}, model {shown(request.model)}, "
        f"at most {request.max_tokens} tokens in the answer"
    )


class DryRunLog:
    """The hub's sink while the dry-run setting is on: each request goes to the log at INFO, the
    instructions only the first time."""

    def __init__(self) -> None:
        self._told: set[str] = set()
        self._number = 0

    def __call__(self, stream: StreamRef | None, built: BuiltRequest) -> None:
        fixed = built.request.fixed
        if fixed not in self._told:
            self._told.add(fixed)
            logger.info(
                "Dry run: every %s request begins with this, which is the same each time.\n%s",
                _job(stream, built),
                "\n".join(_lines(fixed)),
            )
        self._number += 1
        logger.info(
            "Dry run: %s was not sent.\n%s",
            _heading(self._number, stream, built),
            "\n".join(_lines(built.request.data)),
        )


class DryRunReport:
    """The command's sink: keeps the requests of one pass, and the notifications that were due
    after it, to print once it ends."""

    def __init__(self) -> None:
        self.requests: list[tuple[StreamRef | None, BuiltRequest]] = []
        # The channel's name and the message as plain text.
        self.notifications: list[tuple[str, str]] = []

    def __call__(self, stream: StreamRef | None, built: BuiltRequest) -> None:
        self.requests.append((stream, built))

    def notification(self, channel: str, text: str) -> None:
        self.notifications.append((channel, text))

    def text(self) -> str:
        lines = [
            "Dry run. Nothing was sent to the model or to a notification channel, "
            "and no key was used."
        ]
        if not self.requests:
            lines.append(
                "No request would be sent: nothing is waiting for the model, "
                "or no model provider is chosen."
            )
        else:
            told: set[str] = set()
            for number, (stream, built) in enumerate(self.requests, start=1):
                fixed = built.request.fixed
                if fixed not in told:
                    told.add(fixed)
                    job = _job(stream, built)
                    lines += [
                        "",
                        f"Every {job} request begins with this, which is the same each time.",
                        "",
                        *_lines(fixed),
                    ]
                lines += ["", _heading(number, stream, built), *_lines(built.request.data)]
            count = len(self.requests)
            lines += ["", f"{count} request{'' if count == 1 else 's'} would have been sent."]
        lines.append("")
        if not self.notifications:
            lines.append("No notification would be sent.")
        for channel, text in self.notifications:
            lines += [f"Notification to {shown(channel)}, not sent:", *_lines(text), ""]
        if self.notifications:
            count = len(self.notifications)
            lines.append(f"{count} notification{'' if count == 1 else 's'} would have been sent.")
        return "\n".join(lines) + "\n"

    def as_json(self) -> dict[str, Any]:
        triage = [built for stream, built in self.requests if stream is not None]
        return {
            # Triage's instructions; the digest's go with its request.
            "fixed": triage[0].request.fixed if triage else None,
            "requests": [_request_json(stream, built) for stream, built in self.requests],
            "notifications": [
                {"channel": channel, "text": text} for channel, text in self.notifications
            ],
        }


def _request_json(stream: StreamRef | None, built: BuiltRequest) -> dict[str, Any]:
    request = built.request
    found: dict[str, Any] = {
        "source": None if stream is None else stream.source,
        "stream": None if stream is None else stream.stream,
        "model": request.model,
        "max_tokens": request.max_tokens,
        "data": request.data,
    }
    if stream is None:
        found |= {"job": _job(stream, built), "fixed": request.fixed}
    return found
