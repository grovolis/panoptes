"""What a dry run says about the requests it would have sent, and, for `run-once`, the
notifications.

Every request here has been through the redactor and the privacy level already, so what is shown
is what would have left the machine; a key is never read for a dry run, so it cannot be shown.
The model's own instructions are the same bytes in every request and are told once.
"""

import logging
from typing import Any

from panoptes.display import shown
from panoptes.triage.request import BuiltRequest, StreamRef

logger = logging.getLogger(__name__)


def _where(stream: StreamRef) -> str:
    return stream.source if stream.stream is None else f"{stream.source} / {stream.stream}"


def _lines(text: str) -> list[str]:
    # `shown` would turn a line break into its escape, so each line is made safe on its own.
    return [shown(line) for line in text.splitlines()]


def _heading(number: int, stream: StreamRef, built: BuiltRequest) -> str:
    request = built.request
    return (
        f"Request {number}, {shown(_where(stream))}, model {shown(request.model)}, "
        f"at most {request.max_tokens} tokens in the answer"
    )


class DryRunLog:
    """The hub's sink while the dry-run setting is on: each request goes to the log at INFO, the
    instructions only the first time."""

    def __init__(self) -> None:
        self._told = False
        self._number = 0

    def __call__(self, stream: StreamRef, built: BuiltRequest) -> None:
        if not self._told:
            self._told = True
            logger.info(
                "Dry run: every request begins with this, which is the same each time.\n%s",
                "\n".join(_lines(built.request.fixed)),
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
        self.requests: list[tuple[StreamRef, BuiltRequest]] = []
        # The channel's name and the message as plain text.
        self.notifications: list[tuple[str, str]] = []

    def __call__(self, stream: StreamRef, built: BuiltRequest) -> None:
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
                "or no provider is chosen."
            )
        else:
            lines += ["", "Every request begins with this, which is the same each time.", ""]
            lines += _lines(self.requests[0][1].request.fixed)
            for number, (stream, built) in enumerate(self.requests, start=1):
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
        return {
            "fixed": self.requests[0][1].request.fixed if self.requests else None,
            "requests": [
                {
                    "source": stream.source,
                    "stream": stream.stream,
                    "model": built.request.model,
                    "max_tokens": built.request.max_tokens,
                    "data": built.request.data,
                }
                for stream, built in self.requests
            ],
            "notifications": [
                {"channel": channel, "text": text} for channel, text in self.notifications
            ],
        }
