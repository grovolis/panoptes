"""What a terminal is shown of each result, and nothing it could take as an instruction."""

import pytest

from pan import models, render

TIME = 1_800_000_000_000


@pytest.mark.parametrize(
    ("given", "shown"),
    [
        ("plain", "plain"),
        ("\x1b[31mred\x1b[0m", "red"),
        ("\x1b]0;a title\x07after", "after"),
        ("\x1b]8;;http://198.51.100.1/\x1b\\link\x1b]8;;\x1b\\", "link"),
        ("unterminated \x1b]0;title", "unterminated "),
        ("\x1bcreset", "reset"),
        ("a\tb\nc\rd", "a b c d"),
        ("\u202eabc\u202c \u2066x\u2069", "abc x"),
        ("zero\u200bwidth", "zerowidth"),
        ("c1 \x9b31m", "c1 31m"),
        ("line\u2028break", "line break"),
        ("\x00\x07\x7f", ""),
    ],
)
def test_clean_leaves_only_printable_text(given: str, shown: str) -> None:
    assert render.clean(given) == shown


def test_clean_keeps_line_breaks_when_asked() -> None:
    assert render.clean("one\ntwo\x1b[2J", one_line=False) == "one\ntwo"


def test_cleaned_reaches_keys_and_nested_values() -> None:
    assert render.cleaned({"k\x1b[1m": ["v\u202e", {"n": 1, "t": "\x07x"}]}) == {
        "k": ["v", {"n": 1, "t": "x"}]
    }


def test_when_is_dash_for_no_time() -> None:
    assert render.when(None) == "-"


def test_a_story_shows_its_members() -> None:
    story = models.StoryDetail(
        id=3,
        began_ms=TIME,
        members=[
            models.StoryMember(
                issue_id=9,
                host_id=1,
                joined_by="together",
                onset_ms=TIME,
                last_seen_ms=TIME,
                untrusted=models.MemberText(title="db down", host="nas"),
            )
        ],
        untrusted=models.StoryText(title="storage trouble", cause="a full disk", hosts=["nas"]),
    )
    shown = render.story(story)
    assert "Story 3: storage trouble" in shown and "a full disk" in shown and "db down" in shown


def test_a_digest_shows_its_words_and_items() -> None:
    digest = models.DigestDetail(
        id=2,
        period_start_ms=TIME,
        period_end_ms=TIME,
        created_ms=TIME,
        delivered="sent",
        items=[
            models.DigestEntry(
                issue_id=9,
                category="new",
                count=4,
                untrusted=models.DigestEntryText(title="db down", host="nas"),
            )
        ],
        untrusted=models.DigestText(broke="the database", can_wait="a warning"),
    )
    shown = render.digest(digest)
    assert "Broke: the database" in shown and "Can wait: a warning" in shown
    assert "db down" in shown and "unjudged" in shown


def test_an_issue_shows_its_detail_events_and_samples() -> None:
    issue = models.IssueDetail(
        id=9,
        host_id=1,
        status="open",
        severity="alert",
        hard_rule=True,
        muted=True,
        count=1,
        first_seen_ms=TIME,
        last_seen_ms=TIME,
        action="fix",
        last_day=[0] * 24,
        events=[models.IssueEvent(at_ms=TIME, type="created")],
        samples=[models.IssueSample(at_ms=TIME, untrusted=models.SampleText(text="boom"))],
        untrusted=models.IssueDetailText(
            title="db down", host="nas", stream="db", topic="database", cause="disk"
        ),
    )
    shown = render.issue(issue)
    for said in ("hard rule", "muted", "seen 1 times", "Topic: database", "Suggested: fix"):
        assert said.lower() in shown.lower()
    assert "created" in shown and "boom" in shown and "stream: db" in shown


def test_logs_facts_and_rules_are_tables() -> None:
    logs = models.Logs(
        stream_id=1,
        host_id=1,
        from_ms=TIME,
        to_ms=TIME,
        matched=2,
        lines=[
            models.LogLine(
                pattern="pattern-0000abcd",
                count=2,
                first_ms=TIME,
                last_ms=TIME,
                level="error",
                became="issue",
                untrusted=models.LogText(text="disk full"),
            )
        ],
    )
    assert "disk full" in render.logs(logs)
    assert render.logs(logs.model_copy(update={"lines": []})) == ""
    facts = models.Facts(
        facts=[
            models.FactLine(
                id=1,
                scope="host",
                host_id=1,
                origin="owner",
                created_ms=TIME,
                untrusted=models.FactText(text="backups at two", host="nas"),
            )
        ]
    )
    assert "backups at two" in render.facts(facts) and "nas" in render.facts(facts)
    assert render.facts(models.Facts(facts=[])) == ""
    rules = models.Rules(
        rules=[
            models.RuleLine(
                id=1,
                kind="regex",
                created_ms=TIME,
                untrusted=models.RuleText(value="^noise", note="chatter"),
            )
        ]
    )
    assert "^noise" in render.rules(rules) and "chatter" in render.rules(rules)
    assert render.rules(models.Rules(rules=[])) == ""


def test_an_overview_shows_what_needs_attention_and_the_hosts() -> None:
    overview = models.Overview(
        state="attention",
        needs=1,
        open=1,
        by_severity=models.BySeverity(alert=1),
        maintenance=0,
        top=[
            models.NeedLine(
                reason="hard_rule",
                issue_id=9,
                host_id=1,
                since_ms=TIME,
                untrusted=models.NeedText(title="db down", host="nas"),
            )
        ],
        hosts=[
            models.HostLine(id=1, state="attention", open=1, untrusted=models.Named(name="nas"))
        ],
    )
    shown = render.overview(overview)
    assert "hard_rule" in shown and "db down" in shown and "attention" in shown


def test_the_last_column_is_never_cut() -> None:
    line = "ERROR " + "x" * 400
    shown = render.table(["A", "LINE"], [["y" * 100, line]])
    assert line in shown
    assert "y" * (render.CELL - 1) + "…" in shown


def test_an_assessment_shows_its_verdict() -> None:
    preview = models.AssessmentPreview(
        issue_id=9,
        severity="alert",
        model_severity="digest",
        action="fix",
        untrusted=models.PreviewText(
            summary="The disk is full." + "\x1b[2J",
            cause="Logs were never rotated.",
            next_step="Rotate the logs.",
            action_reason="It will fill again.",
            topic="disk",
        ),
    )
    shown = render.assessment(preview)
    for said in (
        "alert",
        "digest",
        "fix",
        "The disk is full.",
        "Logs were never rotated.",
        "Rotate the logs.",
        "It will fill again.",
    ):
        assert said in shown
    assert "\x1b" not in shown


def test_a_verdict_event_shows_its_severities_model_and_words_cleaned() -> None:
    event = models.IssueEvent(
        at_ms=TIME,
        type="verdict",
        severity="alert",
        before="digest",
        untrusted=models.EventText(model="example-model", reason="disk \x1b[31mfull"),
    )
    assert render._verdict(event) == "digest -> alert, example-model, disk full"
    assert render._verdict(models.IssueEvent(at_ms=TIME, type="created")) == "-"


def test_lists_and_stats_are_tables_with_the_next_page() -> None:
    streams = models.StreamList(
        streams=[
            models.StreamLine(
                id=4,
                host_id=1,
                open=2,
                gone=True,
                untrusted=models.StreamText(host="nas", stream="web‮"),
            )
        ],
        omitted=3,
        cursor="1.4",
    )
    shown = render.stream_list(streams)
    assert "gone" in shown and "web" in shown and "‮" not in shown
    assert shown.endswith("pan list streams --cursor 1.4")
    stats = models.Stats(
        days=2,
        first_day="2027-01-14",
        issues=[3, 2],
        verdicts=models.VerdictSplit(alert=1),
        model=models.ModelUse(calls=2, cost_micro=1_500_000),
        templates=[
            models.TemplateLine(
                issue_id=9,
                host_id=1,
                seen=40,
                untrusted=models.TemplateText(title="disk <n>% full", host="nas"),
            )
        ],
        streams=[
            models.StreamDays(
                host_id=1,
                stream_id=4,
                issues=[3, 0],
                lines=[500, 0],
                untrusted=models.Place(host="nas", stream="web"),
            )
        ],
    )
    shown = render.stats(stats)
    assert "new issues each day 3 2" in shown
    assert "disk <n>% full" in shown and "500 0" in shown
    assert "$1.50" in shown
