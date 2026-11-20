import json
from typing import Any

import pytest

from panoptes.triage.actions import Action
from panoptes.triage.response import GroupVerdict, InvalidVerdicts, parse_verdicts
from panoptes.triage.severity import Severity

IDS = {"g1": 11, "g2": 12}


def entry(group: Any = "g1", **changes: Any) -> dict[str, Any]:
    return {
        "group": group,
        "severity": "digest",
        "summary": "A short summary.",
        "cause": "A likely cause.",
        "next_step": "Look at the logs.",
        "action": "none",
        "action_reason": "Nothing to do in Panoptes.",
        "topic": "Disk filling up",
    } | changes


def reply(*entries: dict[str, Any]) -> str:
    return json.dumps({"verdicts": list(entries)})


def test_parse_accepts_a_valid_reply() -> None:
    verdicts = parse_verdicts(reply(entry("g2", severity="alert"), entry("g1")), IDS)
    assert verdicts == {
        11: GroupVerdict(
            Severity.DIGEST,
            "A short summary.",
            "A likely cause.",
            "Look at the logs.",
            Action.NONE,
            "Nothing to do in Panoptes.",
            "Disk filling up",
        ),
        12: GroupVerdict(
            Severity.ALERT,
            "A short summary.",
            "A likely cause.",
            "Look at the logs.",
            Action.NONE,
            "Nothing to do in Panoptes.",
            "Disk filling up",
        ),
    }


def test_parse_accepts_surrounding_whitespace_only() -> None:
    assert parse_verdicts("\n " + reply(entry(), entry("g2")) + "\n", IDS).keys() == {11, 12}


def nested(depth: int) -> str:
    return "[" * depth + "]" * depth


BAD = {
    "not json": "not json",
    "empty": "",
    "empty object": "{}",
    "no verdicts": '{"verdicts": []}',
    "verdicts not a list": '{"verdicts": "x"}',
    "top level list": "[]",
    "missing group": reply(entry()),
    "duplicate group": reply(entry(), entry(), entry("g2")),
    "unknown group": reply(entry(), entry("g2"), entry("g3")),
    "unknown group only": reply(entry("g9"), entry("g2"), entry()),
    "extra key": reply(entry(extra="x"), entry("g2")),
    "extra top key": json.dumps({"verdicts": [entry(), entry("g2")], "note": "x"}),
    "missing key": reply({k: v for k, v in entry().items() if k != "cause"}, entry("g2")),
    "bad severity": reply(entry(severity="critical"), entry("g2")),
    "severity cased": reply(entry(severity="Alert"), entry("g2")),
    "severity not a string": reply(entry(severity=1), entry("g2")),
    "summary not a string": reply(entry(summary=["x"]), entry("g2")),
    "cause null": reply(entry(cause=None), entry("g2")),
    "group not a string": reply(entry(group=1), entry("g2")),
    "entry not an object": json.dumps({"verdicts": ["x", entry("g2")]}),
    "empty summary": reply(entry(summary=" \n\t "), entry("g2")),
    "deeply nested": '{"verdicts": ' + nested(100_000) + "}",
    "nested inside an entry": json.dumps({"verdicts": [entry(summary=0), entry("g2")]}).replace(
        "0", nested(500), 1
    ),
    "very large": '{"verdicts": [' + ",".join([json.dumps(entry())] * 20_000) + "]}",
    "duplicate keys": '{"verdicts": [], "verdicts": []}',
    "not a number": '{"verdicts": NaN}',
    "trailing text": reply(entry(), entry("g2")) + " thanks",
    "huge number": '{"verdicts": ' + "9" * 10_000 + "}",
}


@pytest.mark.parametrize("text", BAD.values(), ids=BAD.keys())
def test_parse_refuses(text: str) -> None:
    with pytest.raises(InvalidVerdicts) as caught:
        parse_verdicts(text, IDS)
    message = str(caught.value)
    assert message
    assert text[:20] not in message or len(text) < 3
    assert "critical" not in message and "g9" not in message and "extra" not in message


def test_a_refusal_never_quotes_the_reply() -> None:
    secret = "sk-secret-in-a-reply"  # noqa: S105
    with pytest.raises(InvalidVerdicts) as caught:
        parse_verdicts(reply(entry(severity=secret), entry("g2")), IDS)
    assert secret not in str(caught.value)
    with pytest.raises(InvalidVerdicts) as caught:
        parse_verdicts(reply(entry(group=secret), entry("g2")), IDS)
    assert secret not in str(caught.value)
    with pytest.raises(InvalidVerdicts) as caught:
        parse_verdicts(secret, IDS)
    assert secret not in str(caught.value)


def test_a_deeply_nested_reply_is_refused_without_recursing() -> None:
    with pytest.raises(InvalidVerdicts):
        parse_verdicts(nested(200_000), IDS)


def test_parse_strips_control_characters_and_cuts_lengths() -> None:
    long = entry(
        "g1",
        summary="\x1b[31mred\x1b[0m " + "s" * 50_000,
        cause="c" * 50_000,
        next_step="n" * 50_000,
    )
    verdict = parse_verdicts(reply(long, entry("g2")), IDS)[11]
    assert "\x1b" not in verdict.summary
    assert "[31m" not in verdict.summary
    assert verdict.summary.startswith("red s")
    assert (len(verdict.summary), len(verdict.cause), len(verdict.next_step)) == (200, 400, 400)


def test_control_characters_of_every_class_are_gone_and_newlines_become_spaces() -> None:
    raw = "a\nb\tc\rd\x00e\x07f\x7fg\x85h\x9fi" + chr(0x202E) + "j" + chr(0x2028) + "k"
    verdict = parse_verdicts(reply(entry(summary=raw, cause=raw, next_step=raw), entry("g2")), IDS)[
        11
    ]
    assert verdict.summary == "a b cdefghij k"
    assert verdict.cause == verdict.next_step == verdict.summary


def test_the_cut_is_made_after_the_removal() -> None:
    padded = "\x00" * 300 + "x" * 200
    verdict = parse_verdicts(reply(entry(summary=padded), entry("g2")), IDS)[11]
    assert verdict.summary == "x" * 200


def test_a_lone_surrogate_in_a_reply_cannot_reach_storage() -> None:
    text = '{"verdicts": [' + json.dumps(entry(summary="a\ud800b"), ensure_ascii=True) + "]}"
    only = parse_verdicts(text, {"g1": 5})
    only[5].summary.encode("utf-8")


def test_markup_is_kept_as_text() -> None:
    verdict = parse_verdicts(
        reply(entry(summary="<script>alert(1)</script>", cause="<b>x</b> & y"), entry("g2")), IDS
    )[11]
    assert verdict.summary == "<script>alert(1)</script>"
    assert verdict.cause == "<b>x</b> & y"


def test_an_empty_cause_and_next_step_are_allowed() -> None:
    verdict = parse_verdicts(reply(entry(cause="", next_step=""), entry("g2")), IDS)[11]
    assert (verdict.cause, verdict.next_step) == ("", "")


def test_a_reply_is_read_against_the_groups_of_its_own_request() -> None:
    assert parse_verdicts(reply(entry()), {"g1": 3}) == {
        3: GroupVerdict(
            Severity.DIGEST,
            "A short summary.",
            "A likely cause.",
            "Look at the logs.",
            Action.NONE,
            "Nothing to do in Panoptes.",
            "Disk filling up",
        )
    }


def test_parse_reads_the_suggested_action() -> None:
    found = parse_verdicts(
        reply(entry(action="mute_day", action_reason="A known nightly retry."), entry("g2")), IDS
    )
    assert found[11].action is Action.MUTE_DAY
    assert found[11].action_reason == "A known nightly retry."


@pytest.mark.parametrize(
    "changes",
    [{"action": "restart"}, {"action": 3}, {"action": ""}],
)
def test_parse_refuses_an_action_outside_the_list(changes: dict[str, Any]) -> None:
    with pytest.raises(InvalidVerdicts):
        parse_verdicts(reply(entry(**changes), entry("g2")), IDS)


def test_parse_refuses_a_verdict_without_its_action_or_reason() -> None:
    without_action = {k: v for k, v in entry().items() if k != "action"}
    without_reason = {k: v for k, v in entry().items() if k != "action_reason"}
    for broken in (without_action, without_reason):
        with pytest.raises(InvalidVerdicts):
            parse_verdicts(reply(broken, entry("g2")), IDS)


def test_the_actions_reason_is_tidied_and_cut() -> None:
    found = parse_verdicts(reply(entry(action_reason="x\n" + "y" * 300), entry("g2")), IDS)
    assert len(found[11].action_reason) == 200
    assert "\n" not in found[11].action_reason


def test_a_topic_is_tidied_to_one_short_line() -> None:
    found = parse_verdicts(
        reply(entry(topic="Apple TV\nconnection " + "x" * 100), entry("g2", topic="")), IDS
    )
    assert "\n" not in found[11].topic
    assert len(found[11].topic) <= 60
    assert found[11].topic.startswith("Apple TV connection")
    # An empty topic is an answer: the issue is related to nothing.
    assert found[12].topic == ""


def test_a_verdict_without_a_topic_is_refused() -> None:
    without = {k: v for k, v in entry().items() if k != "topic"}
    with pytest.raises(InvalidVerdicts):
        parse_verdicts(reply(without, entry("g2")), IDS)


def test_a_revealed_topic_is_cut_between_words_never_inside_a_value() -> None:
    from panoptes.triage.response import revealed_topic

    long = "Certificate renewal failing for the reverse proxy storage-node-1.lan"
    kept = revealed_topic(long)
    assert len(kept) <= 60
    assert kept == "Certificate renewal failing for the reverse proxy"
    assert revealed_topic("Disk filling up") == "Disk filling up"
