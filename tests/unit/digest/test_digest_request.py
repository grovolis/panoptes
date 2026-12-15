import json
from typing import Any

import pytest

from corpus.secrets import GITHUB_PAT_CLASSIC
from panoptes.digest.content import DigestInput, DigestItem, DigestWindow
from panoptes.digest.prompt import FIXED, SCHEMA
from panoptes.digest.request import (
    DATA_BYTES,
    DigestSummary,
    InvalidSummary,
    build_digest_request,
    parse_summary,
)
from panoptes.model.base import THINKING_TOKENS
from panoptes.pipeline.redact import REDACTED, Redactor
from panoptes.store.maintenance import EventRef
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
        "already_there": False,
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
        2_048 + THINKING_TOKENS,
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
        "already_there": False,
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


def test_an_observation_is_sent_with_its_episodes_instead_of_a_count() -> None:
    # An observation has no hourly counts: what it has is how often it began and how long it held.
    observation = item(kind="observation", count=9, longest_ms=40 * 60_000, held_ms=130 * 60_000)
    built = build(digest(observation, item(2, count=3)))
    sent, log = json.loads(built.request.data)["items"]
    assert "count" not in sent
    assert (sent["episodes"], sent["longest_minutes"], sent["held_minutes"]) == (9, 40, 130)
    assert log["count"] == 3 and "episodes" not in log


def test_the_instructions_say_what_an_observation_has_instead_of_a_count() -> None:
    assert "an observation has none" in FIXED
    assert '"episodes"' in FIXED and '"held_minutes"' in FIXED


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


def window(*events: EventRef, began: int = 41, stopped: int = 38) -> DigestWindow:
    return DigestWindow(
        id=1,
        events=events,
        began=began,
        stopped=stopped,
        still=began - stopped,
        hosts=2,
    )


def upgrade(host: str = "nas", **detail: str) -> EventRef:
    detail = {"from": "1.0.0", "to": "1.1.0"} | detail
    return EventRef("docker_upgraded", START + 1_000, 1, host, detail)


def test_the_instructions_ask_for_maintenance_first() -> None:
    assert (
        "List maintenance first, as one line each, with how many issues followed and how many "
        "stopped." in FIXED
    )


def test_request_puts_maintenance_first_hidden_under_strict() -> None:
    hidden = Placeholders({("host", "nas"): 3, ("host", "pi"): 4})
    leaking = upgrade(to=GITHUB_PAT_CLASSIC)
    built = build(
        digest(
            item(),
            maintenance=(window(upgrade(), leaking), window(upgrade("pi"), began=1, stopped=1)),
            source_names=("nas", "pi"),
        ),
        hide=hidden.hide,
        hide_name=hidden.hide_name,
    )
    data = built.request.data
    parsed = json.loads(data)
    assert list(parsed)[:3] == ["period", "maintenance", "items"]
    assert GITHUB_PAT_CLASSIC not in data and REDACTED in data
    first, second = parsed["maintenance"]
    assert first["events"][0] == "Docker upgraded 1.0.0 → 1.1.0 on host-3"
    assert (first["began"], first["stopped"], first["still"]) == (41, 38, 3)
    assert second["events"] == ["Docker upgraded 1.0.0 → 1.1.0 on host-4"]
    assert '"nas"' not in data.replace('"source": "host-3"', "") and "on nas" not in data
    assert hidden.reveal(first["events"][0]).endswith("on nas")


def test_request_bounds_maintenance() -> None:
    many = tuple(upgrade(f"h{n}") for n in range(8))
    built = build(digest(item(), maintenance=tuple(window(*many) for _ in range(14))))
    parsed = json.loads(built.request.data)
    assert len(parsed["maintenance"]) == 10 and parsed["more_maintenance"] == 4
    assert len(parsed["maintenance"][0]["events"]) == 5
    assert parsed["maintenance"][0]["more_events"] == 3


def test_a_request_without_maintenance_has_no_key_for_it() -> None:
    assert "maintenance" not in json.loads(build(digest(item())).request.data)


def test_a_line_of_several_issues_is_sent_with_its_counts() -> None:
    grouped = item(1, issues=13, hosts=2, streams=3, issue_ids=tuple(range(1, 14)), topic="Drops")
    built = build(digest(grouped, item(20)))
    first, second = json.loads(built.request.data)["items"]
    assert (first["issues"], first["hosts"], first["streams"]) == (13, 2, 3)
    assert first["topic"] == "Drops"
    assert "issue_ids" not in first
    # A line of one issue says nothing more than it did.
    assert not {"issues", "hosts", "streams", "topic"} & set(second)


def test_the_instructions_explain_a_line_of_several_issues() -> None:
    assert '"issues"' in FIXED and '"hosts"' in FIXED and '"streams"' in FIXED
