import json

from panoptes.doctor import Check, as_json, exit_code, render

CHECKS = [
    Check("data directory", "ok", "It can be written to."),
    Check("backups", "warn", "The latest nightly copy is 40 h old.", "Look at the hub's log."),
    Check("database", "fail", "There is no database.", "Start the hub once to make it."),
]


def test_render_gives_one_line_a_check_and_the_fix_indented_below() -> None:
    assert render(CHECKS).splitlines() == [
        "ok    data directory  It can be written to.",
        "warn  backups         The latest nightly copy is 40 h old.",
        "      Look at the hub's log.",
        "fail  database        There is no database.",
        "      Start the hub once to make it.",
    ]


def test_render_escapes_what_a_terminal_would_act_on() -> None:
    text = render([Check("source \x1b[31mweb", "fail", "Down\x07.", "Fix\x1b]0;x\x07 it.")])
    assert "\x1b" not in text and "\x07" not in text
    assert "source \\x1b[31mweb" in text


def test_exit_code_is_one_with_any_failure() -> None:
    assert exit_code(CHECKS) == 1
    assert exit_code(CHECKS[:2]) == 0
    assert exit_code([]) == 0


def test_as_json_holds_every_check_and_whether_all_passed() -> None:
    found = as_json(CHECKS)
    assert json.loads(json.dumps(found)) == found
    assert found["ok"] is False
    assert found["checks"] == [
        {
            "name": "data directory",
            "status": "ok",
            "summary": "It can be written to.",
            "fix": None,
        },
        {
            "name": "backups",
            "status": "warn",
            "summary": "The latest nightly copy is 40 h old.",
            "fix": "Look at the hub's log.",
        },
        {
            "name": "database",
            "status": "fail",
            "summary": "There is no database.",
            "fix": "Start the hub once to make it.",
        },
    ]
    assert as_json(CHECKS[:2])["ok"] is True
