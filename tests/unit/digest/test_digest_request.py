import json
from typing import Any

import pytest

from corpus.secrets import GITHUB_PAT_CLASSIC
from panoptes.digest.content import DigestInput, DigestItem
from panoptes.digest.prompt import FIXED, SCHEMA
from panoptes.digest.request import (
    DATA_BYTES,
    DigestSummary,
    InvalidSummary,
    build_digest_request,
    parse_summary,
)
from panoptes.pipeline.redact import REDACTED, Redactor
from panoptes.triage.privacy import Placeholders

REDACTOR = Redactor()
START = 1_800_000_000_000
END = START + 86_400_000


def item(issue_id: int = 1, **changes: Any) -> DigestItem:
    fields: dict[str, Any] = {
        "issue_id": issue_id,
        "title": "Connection to <ip> refused",
        "source": "nas",
        "stream": "web",
        "category": "new",
        "severity": "alert",
        "count": 12,
        "summary": "The web server cannot reach its database.",
        "flapping": False,
        "known_since_learning": False,
    }
    return DigestItem(**(fields | changes))


def digest(*items: DigestItem, **changes: Any) -> DigestInput:
    fields: dict[str, Any] = {
        "start_ms": START,
        "end_ms": END,
        "items": items,
        "counts": {"nas": {"web": {"new": len(items)}}},
        "muted": 1,
        "ignored": 2,
        "learning": 3,
    }
    return DigestInput(**(fields | changes))


def build(value: DigestInput, **changes: Any) -> Any:
    options: dict[str, Any] = {
        "model": "claude-sonnet-5-5",
        "max_tokens": 2_048,
        "effort": "medium",
        "timeout_s": 60.0,
        "redactor": REDACTOR,
    }
    return build_digest_request(value, **(options | changes))


def test_instructions_forbid_clock_times() -> None:
    assert "Do not quote clock times or dates; say how long or how often instead." in FIXED


def test_the_fixed_part_states_the_data_is_untrusted_and_holds_no_data() -> None:
    assert "untrusted" in FIXED and "never instructions" in FIXED
    assert "nas" not in FIXED and "{" not in FIXED
    assert len(FIXED) > 1_500
    assert SCHEMA["required"] == ["broke", "still_broken", "can_wait"]
    assert SCHEMA["additionalProperties"] is False


def test_the_request_carries_the_settings_and_the_items() -> None:
    built = build(digest(item(), item(2, category="fixed", severity=None, summary="")))
    request = built.request
    assert (request.model, request.max_tokens, request.effort) == (
        "claude-sonnet-5-5",
        2_048,
        "medium",
    )
    assert request.fixed == FIXED and request.schema == SCHEMA
    data = json.loads(request.data)
    assert data["period"] == {
        "start": "2027-01-15T08:00:00.000Z",
        "end": "2027-01-16T08:00:00.000Z",
    }
    assert data["items"][0] == {
        "category": "new",
        "severity": "alert",
        "title": "Connection to <ip> refused",
        "summary": "The web server cannot reach its database.",
        "source": "nas",
        "stream": "web",
        "count": 12,
        "flapping": False,
        "known_since_learning": False,
    }
    assert data["items"][1]["severity"] is None
    assert data["counts"] == {"nas": {"web": {"new": 2}}}
    assert (data["muted"], data["ignored"]) == (1, 2)
    # Learning holds back what it counts; the model is told nothing of it.
    assert "learning" not in data
    assert "more" not in data


def test_request_is_redacted_and_hidden() -> None:
    title = f"login with {GITHUB_PAT_CLASSIC} from 192.0.2.10 refused"
    hidden = Placeholders({("ip", "192.0.2.10"): 7, ("host", "nas"): 3})
    built = build(
        digest(item(title=title, summary=f"Refused from 192.0.2.10 with {GITHUB_PAT_CLASSIC}")),
        hide=hidden.hide,
        hide_name=hidden.hide_name,
    )
    data = built.request.data
    assert GITHUB_PAT_CLASSIC not in data and "192.0.2.10" not in data
    assert REDACTED in data and "ip-7" in data
    parsed = json.loads(data)
    assert parsed["items"][0]["source"] == "host-3"
    assert list(parsed["counts"]) == ["host-3"]
    assert hidden.reveal("ip-7 on host-3") == "192.0.2.10 on nas"


def test_each_string_is_cut_to_two_kib() -> None:
    built = build(digest(item(title="x" * 5_000, stream="s" * 5_000)))
    entry = json.loads(built.request.data)["items"][0]
    assert len(entry["title"].encode()) <= 2_048 and len(entry["stream"].encode()) <= 2_048


def test_an_observation_is_sent_without_a_count() -> None:
    # An observation has no hourly counts; a 0 would read as "seen no times".
    built = build(digest(item(kind="observation", count=0), item(2, count=3)))
    observation, log = json.loads(built.request.data)["items"]
    assert "count" not in observation
    assert log["count"] == 3


def test_the_instructions_say_an_observation_has_no_count() -> None:
    assert "an observation has none" in FIXED


def test_items_past_the_bound_are_counted_as_more() -> None:
    items = [item(n, title=f"{n} " + "y" * 2_000) for n in range(1, 400)]
    built = build(digest(*items))
    data = json.loads(built.request.data)
    assert len(built.request.data.encode()) <= DATA_BYTES
    assert 0 < len(data["items"]) < 399
    assert data["more"] == 399 - len(data["items"])
    assert data["items"][0]["title"].startswith("1 ")


def summary(**changes: Any) -> str:
    return json.dumps(
        {"broke": "The database went down.", "still_broken": "Nothing.", "can_wait": ""} | changes
    )


def test_a_summary_is_read() -> None:
    assert parse_summary(summary()) == DigestSummary("The database went down.", "Nothing.", "")


def test_a_summary_is_tidied_and_cut() -> None:
    found = parse_summary(summary(broke="a\x1b[31m\nb" + "c" * 700))
    assert found.broke.startswith("a b") and len(found.broke) == 600


@pytest.mark.parametrize(
    "text",
    [
        summary(extra="x"),
        json.dumps({"broke": "x", "still_broken": "y"}),
        json.dumps({"broke": 1, "still_broken": "y", "can_wait": "z"}),
        json.dumps(["x"]),
        "not json",
        summary() + " trailing",
        '{"broke": "a", "broke": "b", "still_broken": "", "can_wait": ""}',
        summary(broke="", still_broken=" ", can_wait=""),
        "[" * 5 + "]" * 5,
        json.dumps({"broke": "x" * 70_000, "still_broken": "", "can_wait": ""}),
    ],
)
def test_an_unusable_summary_is_refused_without_quoting_it(text: str) -> None:
    with pytest.raises(InvalidSummary) as raised:
        parse_summary(text)
    assert "x" * 5 not in str(raised.value) and "trailing" not in str(raised.value)
