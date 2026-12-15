import pytest

from panoptes.pipeline.clusters import MAX_COMPARED, WILD, Templates, joined

TS = "<ts> WARNING (Recorder) [homeassistant.components.sensor.recorder]"


def unit_line(entity: str, unit: str) -> str:
    return (
        f"{TS} The unit of {entity} ({unit}) cannot be converted to the unit of previously "
        "compiled statistics"
    )


def test_an_entity_and_its_unit_join_one_template() -> None:
    known = unit_line("sensor.phone_distance", "m")
    got = joined(unit_line("sensor.phone_steps", "steps"), known)
    assert got == unit_line(WILD, "m").replace("(m)", WILD)


@pytest.mark.parametrize(
    ("new", "known"),
    [
        # A plain word is what a line says, not what it is about.
        (f"{TS} Connection lost to the bridge now", f"{TS} Connection restored to the bridge now"),
        # A logger names whose problem it is.
        (
            "<ts> ERROR (MainThread) [a.b] Connection lost to the bridge",
            "<ts> ERROR (MainThread) [c.d] Connection lost to the bridge",
        ),
        # So does a level.
        ("<ts> ERROR sensor.a went away now", "<ts> WARNING sensor.a went away now"),
        # Lines of different lengths are different lines.
        (f"{TS} unit of sensor.a is m", f"{TS} unit of sensor.a is m today"),
        # Too short to tell a value from the point of the line.
        ("GET /a <n>", "GET /b <n>"),
        # Too many places differ.
        (
            "<ts> INFO copy /a/b to /c/d as e.f done",
            "<ts> INFO copy /x/y to /z/w as g.h done",
        ),
    ],
)
def test_lines_that_differ_in_what_they_say_stay_apart(new: str, known: str) -> None:
    assert joined(new, known) is None


def test_a_wild_place_takes_any_identifier_but_not_a_word() -> None:
    known = f"INFO:httpx:HTTP Request: GET {WILD} <str>"
    assert joined("INFO:httpx:HTTP Request: GET http://example.com/api/x <str>", known) == known
    assert joined("INFO:httpx:HTTP Request: GET everything <str>", known) is None


def test_templates_give_a_new_shape_the_known_fingerprint() -> None:
    templates = Templates({"fp-a": unit_line("sensor.a", "m")})
    first = templates.place("fp-new", unit_line("sensor.b", "m"))
    assert first == ("fp-a", unit_line(WILD, "m"))
    # The widened template is what later lines are told by, and what is to be stored.
    again = templates.place("fp-other", unit_line("sensor.c", "m"))
    assert again == ("fp-a", unit_line(WILD, "m"))
    assert templates.changed == {"fp-a": unit_line(WILD, "m")}


def test_a_shape_that_joins_nothing_is_its_own_template_from_then_on() -> None:
    templates = Templates({})
    a = unit_line("sensor.a", "m")
    assert templates.place("fp-1", a) == ("fp-1", a)
    assert templates.place("fp-2", unit_line("sensor.b", "m")) == ("fp-1", unit_line(WILD, "m"))
    assert templates.changed == {"fp-1": unit_line(WILD, "m")}


def test_a_known_fingerprint_keeps_its_own_template() -> None:
    templates = Templates({"fp-a": unit_line("sensor.a", "m"), "fp-b": unit_line("sensor.b", "m")})
    # Kept apart before merging was there: what is stored already stays as it is.
    b = unit_line("sensor.b", "m")
    assert templates.place("fp-b", b) == ("fp-b", b)


def test_a_template_with_no_text_is_never_joined() -> None:
    templates = Templates({"fp-a": None})
    a = unit_line("sensor.a", "m")
    assert templates.place("fp-n", a) == ("fp-n", a)


def test_joining_costs_little_however_many_templates_have_another_length() -> None:
    templates = Templates({f"fp-{n}": "word " * (n % 50 + 1) for n in range(5_000)})
    assert templates.place("fp-x", unit_line("sensor.a", "m"))[0] == "fp-x"


def test_a_stream_of_ever_new_lines_is_compared_a_bounded_number_of_times() -> None:
    # Untrusted text: each new shape of one length costs at most MAX_COMPARED comparisons.
    templates = Templates({})
    for n in range(MAX_COMPARED * 5):
        templates.place(f"fp-{n}", f"word{n} plain words here tail{n}")
    assert templates.place("fp-last", "lastword plain words here tail")[0] == "fp-last"
    assert sum(len(fps) for fps in templates._by_length.values()) == MAX_COMPARED


def test_a_template_never_holds_more_wild_places_than_one_in_five() -> None:
    # Ten tokens: two may vary, ever, however the differences arrive.
    templates = Templates({"fp-a": "copy a.1 to b.1 then report it was all done"})
    assert templates.place("fp-b", "copy a.2 to b.1 then report it was all done")[0] == "fp-a"
    assert templates.place("fp-c", "copy a.3 to b.2 then report it was all done")[0] == "fp-a"
    assert templates.template("fp-a") == "copy <*> to <*> then report it was all done"
    assert templates.place("fp-d", "copy a.4 to b.3 then report it.2 was all done")[0] == "fp-d"
