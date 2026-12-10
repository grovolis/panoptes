"""The rule that tells which issues began together, as a table: each row an issue that begins, what
began around it, the stories already told, and what the rule decides."""

from dataclasses import dataclass, field

import pytest

from panoptes.pipeline.stories import (
    Began,
    Cause,
    CauseFacts,
    Join,
    Member,
    Story,
    begins_again,
    cause,
    host_names,
    judge,
    names_in,
    story_title,
)

MIN = 60_000
H = 60 * MIN
T = 1_800_000_000_000
WEB, DB, FILES, BUILD = 1, 2, 3, 4
HOSTS = {
    WEB: "web-1",
    DB: "db-1",
    FILES: "files-1",
    BUILD: "build-1",
    5: "db-10",
    6: "nas",
    7: "42",
}


def began(
    issue_id: int,
    source_id: int,
    at: int,
    names: frozenset[int] = frozenset(),
    story_id: int | None = None,
) -> Began:
    return Began(issue_id, source_id, T + at, names, story_id)


def story(story_id: int, at: int, *members: tuple[int, int, bool]) -> Story:
    return Story(story_id, T + at, tuple(Member(i, s, going) for i, s, going in members))


@dataclass(frozen=True)
class Case:
    name: str
    new: Began
    others: tuple[Began, ...] = ()
    stories: tuple[Story, ...] = field(default_factory=tuple)
    expected: Join | None = None


CASES = (
    Case(
        "five minutes apart on one host join",
        began(2, WEB, 5 * MIN),
        (began(1, WEB, 0),),
        expected=Join(None, 1, "together", None),
    ),
    Case(
        "five minutes and a second apart do not",
        began(2, WEB, 5 * MIN + 1_000),
        (began(1, WEB, 0),),
    ),
    Case(
        "an issue read late joins one that began after it by event time",
        began(2, WEB, -3 * MIN),
        (began(1, WEB, 0),),
        expected=Join(None, 1, "together", None),
    ),
    Case(
        "two hosts that do not name each other do not join",
        began(2, DB, MIN),
        (began(1, WEB, 0),),
    ),
    Case(
        "one that names the other's host joins it",
        began(2, WEB, MIN, frozenset({DB})),
        (began(1, DB, 0),),
        expected=Join(None, 1, "names", DB),
    ),
    Case(
        "one named by the other joins it",
        began(2, DB, MIN),
        (began(1, WEB, 0, frozenset({DB})),),
        expected=Join(None, 1, "names", DB),
    ),
    Case(
        "two that name the same third host join",
        began(2, FILES, MIN, frozenset({DB})),
        (began(1, WEB, 0, frozenset({DB})),),
        expected=Join(None, 1, "names", DB),
    ),
    Case(
        "on one host, the host both name is kept for the words",
        began(2, WEB, MIN, frozenset({DB})),
        (began(1, WEB, 0, frozenset({DB})),),
        expected=Join(None, 1, "together", DB),
    ),
    Case(
        "joining chains: within five minutes of any member joins its story",
        began(3, WEB, 8 * MIN),
        (began(1, WEB, 0, story_id=10), began(2, WEB, 4 * MIN, story_id=10)),
        (story(10, 0, (1, WEB, True), (2, WEB, True)),),
        expected=Join(10, None, "together", None),
    ),
    Case(
        "a late member joins within 60 minutes while two members are going",
        began(3, DB, 60 * MIN),
        (),
        (story(10, 0, (1, DB, True), (2, DB, True)),),
        expected=Join(10, None, "late", None),
    ),
    Case(
        "and not after 60 minutes",
        began(3, DB, 60 * MIN + 1_000),
        (),
        (story(10, 0, (1, DB, True), (2, DB, True)),),
    ),
    Case(
        "and not with only one member going",
        began(3, DB, 30 * MIN),
        (),
        (story(10, 0, (1, DB, True), (2, DB, False)),),
    ),
    Case(
        "a late member may join a story on a host it names",
        began(3, WEB, 30 * MIN, frozenset({DB})),
        (),
        (story(10, 0, (1, DB, True), (2, DB, True)),),
        expected=Join(10, None, "late", DB),
    ),
    Case(
        "but not a story on another host it does not name",
        began(3, WEB, 30 * MIN),
        (),
        (story(10, 0, (1, DB, True), (2, DB, True)),),
    ),
    Case(
        "a story that began after the issue is not joined late",
        began(3, DB, -MIN * 10),
        (),
        (story(10, 0, (1, DB, True), (2, DB, True)),),
    ),
    Case(
        "an issue that qualifies for two stories joins the one that began first",
        began(5, DB, 40 * MIN),
        (began(3, DB, 38 * MIN, story_id=11),),
        (
            story(11, 36 * MIN, (3, DB, True), (4, DB, True)),
            story(10, 0, (1, DB, True), (2, DB, True)),
        ),
        expected=Join(10, None, "late", None),
    ),
    Case(
        "a story is preferred to forming a new one",
        began(3, WEB, 2 * MIN),
        (began(9, WEB, 0), began(1, WEB, MIN, story_id=10)),
        (story(10, MIN, (1, WEB, True), (2, WEB, True)),),
        expected=Join(10, None, "together", None),
    ),
    Case(
        "of two free partners, the one that began first is joined",
        began(3, WEB, 2 * MIN),
        (began(2, WEB, MIN), began(1, WEB, 0)),
        expected=Join(None, 1, "together", None),
    ),
    Case(
        "an issue is never judged against itself",
        began(1, WEB, 0),
        (began(1, WEB, MIN),),
    ),
)


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_the_rule(case: Case) -> None:
    assert judge(case.new, case.others, case.stories) == case.expected


NAMES: tuple[tuple[str, set[int]], ...] = (
    ("could not connect to server: Connection refused (db-1:5432)", {DB}),
    ("pausing all queues: database unavailable (db-1)", {DB}),
    ("resolving db-1.lan failed", {DB}),
    ("DB-1 is away", {DB}),
    ("db-10 is away", {5}),
    ("db-1x is not db-1's name", {DB}),
    ("old-db-1 is another host", set()),
    ("db-1_backup is another host", set()),
    ("the nas and files-1", {6, FILES}),
    ("42 is a number, never a name", set()),
    ("nothing named here", set()),
)


@pytest.mark.parametrize(("text", "expected"), NAMES, ids=[t for t, _ in NAMES])
def test_names_a_host_as_a_whole_word(text: str, expected: set[int]) -> None:
    assert names_in([text], HOSTS) == expected


def test_a_name_of_two_characters_never_counts() -> None:
    assert names_in(["ha is up, so is db"], {1: "ha", 2: "db"}) == set()


@pytest.mark.parametrize(
    ("gap", "flapping", "expected"),
    [
        (2 * H, False, True),
        (H + 30 * MIN, False, False),
        (3 * H, True, False),
    ],
    ids=[
        "seen again after two hours begins",
        "after an hour and a half does not",
        "a flapping issue does not",
    ],
)
def test_begins_again(gap: int, flapping: bool, expected: bool) -> None:
    assert begins_again(T, T + gap, flapping=flapping) is expected


def test_the_hubs_title_names_the_hosts() -> None:
    assert story_title(3, ["db-1"]) == "3 issues began together on db-1"
    assert story_title(2, ["web-1", "db-1"]) == "2 issues began together on web-1 and db-1"
    assert (
        story_title(4, ["web-1", "db-1", "nas"]) == "4 issues began together on web-1, db-1 and nas"
    )


@pytest.mark.parametrize(
    ("text", "hosts", "expected"),
    [
        ("reached db-1.lan", {1: "db-1", 2: "db-1.lan"}, {1, 2}),
        ("reached db-1 then db-1.lan", {1: "db-1.lan", 2: "db-1"}, {1, 2}),
        ("living room is down", {1: "living", 2: "living room"}, {1, 2}),
        ("living-room is down", {1: "living", 2: "living room"}, set()),
        ("DB-1 and Db-1", {1: "db-1", 2: "DB-1"}, {1, 2}),
        ("web-10 only", {1: "web-1", 2: "web-10"}, {2}),
    ],
    ids=[
        "a name within a longer one",
        "both apart",
        "a space after",
        "a dash after",
        "case",
        "a longer name",
    ],
)
def test_names_that_overlap_are_each_found(
    text: str, hosts: dict[int, str], expected: set[int]
) -> None:
    assert names_in([text], hosts) == expected
    assert names_in([text], host_names(hosts)) == expected


# --- dependencies and causes -------------------------------------------------------------------

MEDIA = 8
# The media host depends on the files host: (dependent, depended on).
DEPENDS = frozenset({(MEDIA, FILES)})


def test_a_host_that_depends_on_another_joins_its_issue_without_naming_it() -> None:
    joined = judge(began(2, MEDIA, MIN), [began(1, FILES, 0)], [], depends=DEPENDS)

    assert joined == Join(None, 1, "depends", None)


def test_the_host_depended_on_joins_its_dependents_issue_too() -> None:
    joined = judge(began(2, FILES, MIN), [began(1, MEDIA, 0)], [], depends=DEPENDS)

    assert joined == Join(None, 1, "depends", None)


def test_without_the_dependency_two_hosts_that_name_nothing_stay_apart() -> None:
    assert judge(began(2, MEDIA, MIN), [began(1, FILES, 0)], []) is None


def test_a_dependent_hosts_issue_joins_a_story_late() -> None:
    told = story(9, 0, (1, FILES, True), (2, FILES, True))

    joined = judge(began(3, MEDIA, 30 * MIN), [], [told], depends=DEPENDS)

    assert joined == Join(9, None, "late", None)


def facts(
    issue_id: int,
    source_id: int,
    at: int,
    *,
    down: bool = False,
    changed: bool = False,
    names: frozenset[int] = frozenset(),
) -> CauseFacts:
    return CauseFacts(issue_id, source_id, T + at, down, changed, names)


def test_a_host_out_of_reach_is_the_cause_before_anything_else() -> None:
    found = cause(
        [
            facts(1, MEDIA, 0, changed=True),
            facts(2, FILES, MIN, down=True),
            facts(3, WEB, -MIN, names=frozenset({MEDIA})),
        ],
        depends=DEPENDS,
    )

    assert found == Cause(2, "unreachable")


def test_then_the_host_the_others_depend_on() -> None:
    found = cause(
        [facts(1, MEDIA, 0), facts(2, FILES, 2 * MIN), facts(3, MEDIA, MIN)],
        depends=DEPENDS,
    )

    assert found == Cause(2, "depended_on")


def test_then_the_host_the_others_name() -> None:
    found = cause(
        [
            facts(1, WEB, 0, names=frozenset({DB})),
            facts(2, DB, 2 * MIN),
            facts(3, BUILD, MIN, names=frozenset({DB})),
        ]
    )

    assert found == Cause(2, "named")


def test_then_one_that_changed_just_before() -> None:
    found = cause([facts(1, WEB, 0), facts(2, WEB, MIN, changed=True)])

    assert found == Cause(2, "changed")


def test_else_the_first_to_begin() -> None:
    found = cause([facts(1, WEB, MIN), facts(2, WEB, 0), facts(3, WEB, 0)])

    assert found == Cause(2, "first")


def test_a_story_of_fewer_than_two_has_no_cause() -> None:
    assert cause([facts(1, WEB, 0)]) is None
