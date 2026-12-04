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
    assert "No notification would be sent." in report.text()
    assert report.as_json() == {"fixed": None, "requests": [], "notifications": []}


def test_a_report_tells_the_instructions_once_and_each_request() -> None:
    report = DryRunReport()
    report(StreamRef("local", "app", None), built())
    report(StreamRef("local", None, None), built('{"groups": [1]}'))
    text = report.text()
    assert text.count("First line of the instructions.") == 1
    assert "Request 1, local / app, model synthetic-model" in text
    assert "Request 2, local, model synthetic-model" in text
    assert "2 requests would have been sent.\n" in text
    found = report.as_json()
    assert [r["stream"] for r in found["requests"]] == ["app", None]
    assert found["fixed"].startswith("First line")


def test_a_report_tells_each_notification() -> None:
    report = DryRunReport()
    report.notification("Phone", "Disk full\nSummary")
    report.notification("Mail", "Digest")
    text = report.text()
    assert "Notification to Phone, not sent:\nDisk full\nSummary\n" in text
    assert text.endswith("2 notifications would have been sent.\n")
    assert report.as_json()["notifications"] == [
        {"channel": "Phone", "text": "Disk full\nSummary"},
        {"channel": "Mail", "text": "Digest"},
    ]


def test_what_a_report_prints_cannot_move_a_terminal() -> None:
    report = DryRunReport()
    report(StreamRef("local", f"app{ESCAPE}", None), built(f'{{"text": "{ESCAPE}"}}'))
    report.notification(f"Phone{ESCAPE}", f"text{ESCAPE}")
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


def digest_built() -> BuiltRequest:
    request = ModelRequest(
        model="synthetic-digest-model",
        fixed="You write the digest.",
        data='{"items": []}',
        schema={},
        max_tokens=2_048,
        timeout_s=60.0,
        effort="medium",
    )
    return BuiltRequest(request, {})


def test_a_digest_request_is_headed_the_digest_with_its_own_instructions() -> None:
    report = DryRunReport()
    report(StreamRef("local", "app", None), built())
    report(None, digest_built())
    text = report.text()
    assert "Every triage request begins with this" in text
    assert "Every digest request begins with this" in text
    assert text.count("You write the digest.") == 1
    assert "Request 2, the digest, model synthetic-digest-model" in text
    found = report.as_json()
    assert found["fixed"].startswith("First line")
    assert found["requests"][1] == {
        "source": None,
        "stream": None,
        "model": "synthetic-digest-model",
        "max_tokens": 2_048,
        "data": '{"items": []}',
        "job": "digest",
        "fixed": "You write the digest.",
    }


def test_the_log_tells_the_digests_instructions_too(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="panoptes.triage.dryrun")
    sink = DryRunLog()
    sink(StreamRef("local", "app", None), built())
    sink(None, digest_built())
    sink(None, digest_built())
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 5
    assert sum("You write the digest." in m for m in messages) == 1
    assert "Request 3, the digest" in messages[4]


def test_an_empty_report_names_the_model_provider() -> None:
    from panoptes.triage.dryrun import DryRunReport

    assert "or no model provider is chosen." in DryRunReport().text()


def test_a_storys_request_is_headed_a_story() -> None:
    from panoptes.triage.story_request import FIXED as STORY_FIXED

    report = DryRunReport()
    story = ModelRequest(
        model="synthetic-model",
        fixed=STORY_FIXED,
        data='{"members": []}',
        schema={},
        max_tokens=400,
        timeout_s=60.0,
    )
    report(None, BuiltRequest(story, {}))
    text = report.text()
    assert "Every story request begins with this" in text
    assert "Request 1, a story's words, model synthetic-model" in text
    assert report.as_json()["requests"][0]["job"] == "story"
