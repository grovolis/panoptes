import json
import logging

import pytest

from panoptes.model.base import ModelRequest
from panoptes.triage.dryrun import DryRunLog, DryRunReport
from panoptes.triage.request import BuiltRequest, StreamRef

ESCAPE = "\x1b[31m"


def built(data: str = '{"groups": []}') -> BuiltRequest:
    request = ModelRequest(
        model="synthetic-model",
        fixed="First line of the instructions.\nSecond line.",
        data=data,
        schema={},
        max_tokens=700,
        timeout_s=60.0,
    )
    return BuiltRequest(request, {"g1": 1})


def test_a_report_with_no_request_says_so() -> None:
    report = DryRunReport()
    assert "No request would be sent" in report.text()
    assert report.as_json() == {"fixed": None, "requests": []}


def test_a_report_tells_the_instructions_once_and_each_request() -> None:
    report = DryRunReport()
    report(StreamRef("local", "app", None), built())
    report(StreamRef("local", None, None), built('{"groups": [1]}'))
    text = report.text()
    assert text.count("First line of the instructions.") == 1
    assert "Request 1, local / app, model synthetic-model" in text
    assert "Request 2, local, model synthetic-model" in text
    assert text.endswith("2 requests would have been sent.\n")
    found = report.as_json()
    assert [r["stream"] for r in found["requests"]] == ["app", None]
    assert found["fixed"].startswith("First line")


def test_what_a_report_prints_cannot_move_a_terminal() -> None:
    report = DryRunReport()
    report(StreamRef("local", f"app{ESCAPE}", None), built(f'{{"text": "{ESCAPE}"}}'))
    assert ESCAPE not in report.text() and "\\x1b" in report.text()


def test_the_log_tells_the_instructions_once(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="panoptes.triage.dryrun")
    sink = DryRunLog()
    sink(StreamRef("local", "app", None), built('{"one": 1}'))
    sink(StreamRef("local", "web", None), built('{"two": 2}'))
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 3
    assert sum("First line of the instructions." in m for m in messages) == 1
    assert "Request 2, local / web" in messages[2] and json.loads(messages[2].split("\n")[1]) == {
        "two": 2
    }
