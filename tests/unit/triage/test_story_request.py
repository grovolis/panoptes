"""The request for a story's words, under each privacy level, and the parser of its answer."""

import dataclasses
import json

import pytest

from panoptes.model.base import THINKING_TOKENS
from panoptes.pipeline.redact import Redactor
from panoptes.triage.privacy import Gathered, Placeholders, find_private
from panoptes.triage.response import InvalidVerdicts
from panoptes.triage.story_request import (
    FIXED,
    MAX_MEMBERS,
    SAMPLE_BYTES,
    StoryFacts,
    StoryIssue,
    build_story_request,
    parse_story,
)

MIN = 60_000
T = 1_796_325_000_000
REDACTOR = Redactor()


def issue(n: int, **changes: object) -> StoryIssue:
    values: dict[str, object] = {
        "host": "db-1",
        "stream": "postgres",
        "image": "postgres:16",
        "kind": "log",
        "level": "warning",
        "title": f"problem {n}",
        "onset_ms": T + n * MIN,
        "last_seen_ms": T + 100 * MIN,
        "going": True,
        "summary": None,
        "cause": None,
        "sample": f"line {n}",
        "joined_by": "together",
    }
    values.update(changes)
    return StoryIssue(**values)  # type: ignore[arg-type]


FACTS = StoryFacts(
    members=(
        issue(0, title="disk usage on /var/lib/postgresql at <n>", sample="disk at 94% on db-1"),
        issue(0, stream="backup", title="writing base backup", summary="The backup runs long."),
        issue(
            55,
            stream="replica",
            title="replication lag",
            sample="lag from 10.0.0.7 is 34 s",
            joined_by="late",
        ),
    ),
    named="web-1",
)


def data_of(facts: StoryFacts = FACTS, **options: object) -> dict[str, object]:
    built = build_story_request(
        facts,
        model="m",
        timeout_s=30.0,
        redactor=REDACTOR,
        **options,  # type: ignore[arg-type]
    )
    return json.loads(built.request.data)  # type: ignore[no-any-return]


def test_the_request_carries_the_rules_facts_and_each_member_by_label() -> None:
    built = build_story_request(FACTS, model="m", timeout_s=30.0, redactor=REDACTOR)
    assert built.request.max_tokens == 400 + THINKING_TOKENS
    assert built.request.effort == "low"
    assert built.labels == ("m1", "m2", "m3")
    data = json.loads(built.request.data)
    assert data["rule"] == {
        "began_together": ["m1", "m2"],
        "within_minutes": 0,
        "began": "2026-12-03T19:10:00.000Z",
        "hosts": ["db-1"],
        "all_name": "web-1",
        "late": [{"id": "m3", "minutes_after": 55}],
        "evidence": None,
    }
    first = data["members"][0]
    assert first == {
        "id": "m1",
        "host": "db-1",
        "stream": "postgres",
        "image": "postgres:16",
        "kind": "log",
        "level": "warning",
        "title": "disk usage on /var/lib/postgresql at <n>",
        "onset": "2026-12-03T19:10:00.000Z",
        "last_seen": "2026-12-03T20:50:00.000Z",
        "still_going": True,
        "summary": None,
        "cause": None,
        "latest_line": "disk at 94% on db-1",
    }
    assert data["left_out"] == 0
    # Neither the owner's notes nor facts go, and every string was redacted.
    assert "notes" not in data and "facts" not in data


def test_at_most_twelve_members_go_and_the_rest_are_counted() -> None:
    many = StoryFacts(members=tuple(issue(n) for n in range(15)), named=None)
    data = data_of(many)
    assert len(data["members"]) == MAX_MEMBERS  # type: ignore[arg-type]
    assert data["left_out"] == 3


def test_a_latest_line_is_cut_to_its_bytes() -> None:
    long = StoryFacts(members=(issue(0, sample="x" * 2000), issue(1)), named=None)
    line = data_of(long)["members"][0]["latest_line"]  # type: ignore[index]
    assert len(line.encode()) <= SAMPLE_BYTES


def test_under_strict_no_source_name_and_no_address_is_sent() -> None:
    seen = Gathered()
    build_story_request(
        FACTS,
        model="m",
        timeout_s=30.0,
        redactor=REDACTOR,
        hide=seen,
        hide_name=seen.name,
        hide_names=["db-1", "web-1"],
    )
    wanted = {("host", name.lower()) for name in seen.names}
    wanted |= {(kind, value) for text in seen.texts for kind, value, _, _ in find_private(text)}
    placeholders = Placeholders({key: n for n, key in enumerate(sorted(wanted), start=1)})
    built = build_story_request(
        FACTS,
        model="m",
        timeout_s=30.0,
        redactor=REDACTOR,
        hide=placeholders.hide,
        hide_name=placeholders.hide_name,
        hide_names=["db-1", "web-1"],
    )
    body = built.request.data
    assert "db-1" not in body and "web-1" not in body and "10.0.0.7" not in body
    data = json.loads(body)
    assert data["rule"]["hosts"] == [placeholders.hide_name("db-1")]
    assert data["rule"]["all_name"] == placeholders.hide_name("web-1")
    # Put back in the words before they are kept.
    words = parse_story(
        json.dumps(
            {
                "title": f"The backup fills the disk on {placeholders.hide_name('db-1')}",
                "cause": "A second copy is written.",
                "related": True,
            }
        ),
        built.labels,
        caused=True,
        reveal=placeholders.reveal_in_words,
    )
    assert words.title == "The backup fills the disk on db-1"


def answer(**changes: object) -> str:
    values: dict[str, object] = {
        "title": "Tonight's backup is filling the disk on db-1",
        "cause": "The backup is writing a second full copy, which is what is filling the disk.",
        "related": True,
    }
    values.update(changes)
    return json.dumps(values)


def test_the_answer_is_read() -> None:
    words = parse_story(answer(), ("m1", "m2"), caused=True)
    assert (words.title, words.cause, words.related) == (
        "Tonight's backup is filling the disk on db-1",
        "The backup is writing a second full copy, which is what is filling the disk.",
        True,
    )


@pytest.mark.parametrize(
    "reply",
    [
        answer(extra="no"),
        answer(title="two\nlines"),
        answer(cause="two\r\nlines"),
        answer(related="yes"),
        answer(title=7),
        json.dumps({"title": "t", "cause": "c"}),
        "[" * 50 + "]" * 50,
        "not json",
        json.dumps([1]),
    ],
    ids=[
        "another key",
        "a line break in the title",
        "a line break in the cause",
        "related not a boolean",
        "a title not a string",
        "a key missing",
        "too deep",
        "not JSON",
        "not an object",
    ],
)
def test_an_answer_that_cannot_be_read_is_refused(reply: str) -> None:
    with pytest.raises(InvalidVerdicts):
        parse_story(reply, ("m1", "m2"), caused=True)


def test_a_string_that_names_a_label_is_dropped() -> None:
    words = parse_story(
        answer(title="m1 fills the disk", cause="See M2."), ("m1", "m2"), caused=True
    )
    assert (words.title, words.cause) == (None, None)


def test_too_long_is_cut_on_a_word_and_control_characters_go() -> None:
    words = parse_story(
        answer(title="word " * 30, cause="\x1b[31mred\x1b[0m " + "long " * 80),
        ("m1",),
        caused=True,
    )
    assert words.title is not None and len(words.title) <= 70
    assert not words.title.endswith(" ") and words.title.endswith("word")
    assert words.cause is not None and len(words.cause) <= 240
    assert words.cause.startswith("red long")


def test_related_false_is_kept_with_the_words() -> None:
    words = parse_story(answer(related=False), ("m1",), caused=True)
    assert words.related is False


def test_with_one_shown_that_began_it_the_late_are_counted_from_it() -> None:
    one = StoryFacts(members=(issue(2), issue(57, joined_by="late")), named=None, began_ms=T)
    assert data_of(one)["rule"] == {
        "began_together": ["m1"],
        "within_minutes": 0,
        "began": "2026-12-03T19:12:00.000Z",
        "hosts": ["db-1"],
        "all_name": None,
        "late": [{"id": "m2", "minutes_after": 55}],
        "evidence": None,
    }


def test_with_none_shown_that_began_it_the_late_are_counted_from_the_storys_beginning() -> None:
    none = StoryFacts(
        members=(issue(55, joined_by="late"), issue(60, joined_by="late")),
        named=None,
        began_ms=T,
    )
    assert data_of(none)["rule"] == {
        "began_together": [],
        "within_minutes": 0,
        "began": "2026-12-03T19:10:00.000Z",
        "hosts": [],
        "all_name": None,
        "late": [{"id": "m1", "minutes_after": 55}, {"id": "m2", "minutes_after": 60}],
        "evidence": None,
    }


def test_the_member_to_look_at_first_goes_with_why() -> None:
    facts = dataclasses.replace(FACTS, cause_index=1, cause_by="depended_on")

    rule = data_of(facts)["rule"]

    assert rule["look_first"] == {"id": "m2", "why": "depended_on"}  # type: ignore[index]
    assert "look_first" in FIXED and '"depended_on"' in FIXED


def test_no_cause_found_sends_no_look_first() -> None:
    assert "look_first" not in data_of()["rule"]  # type: ignore[operator]


def test_the_evidence_for_a_cause_goes_with_the_rules_facts() -> None:
    facts = dataclasses.replace(FACTS, cause_index=0, cause_by="named", evidence="names")

    rule = data_of(facts)["rule"]

    assert rule["evidence"] == "names"  # type: ignore[index]
    for kind in ("restart", "depends", "names", "chain", "entity"):
        assert f'"{kind}"' in FIXED


def test_the_instructions_forbid_a_cause_without_evidence() -> None:
    assert '"evidence" is null' in FIXED
    assert "do not say or imply that one caused another" in FIXED


def test_without_evidence_the_cause_is_dropped() -> None:
    words = parse_story(answer(title="Backup and disk trouble on db-1"), ("m1", "m2"), caused=False)
    assert (words.title, words.cause, words.related) == (
        "Backup and disk trouble on db-1",
        None,
        True,
    )


def test_without_evidence_a_title_that_states_a_cause_is_dropped() -> None:
    words = parse_story(
        answer(title="Disk filling because of the backup on db-1"), ("m1", "m2"), caused=False
    )
    assert words.title is None
