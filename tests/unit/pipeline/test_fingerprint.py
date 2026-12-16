import random
import re
import time

import pytest

from corpus.fingerprints import GROUPS
from corpus.levels import CASES
from panoptes.pipeline.fingerprint import fingerprint, template, title_of
from panoptes.pipeline.normalise import to_events
from panoptes.pipeline.redact import REDACTED, Redactor
from panoptes.pipeline.types import RawLine

ALL_LINES = [line for group in GROUPS for line in group]


def event_template(text: str) -> str:
    """The template of what the pipeline makes of these lines, which must be one event."""
    lines = [RawLine(position, line) for position, line in enumerate(text.split("\n"))]
    events = list(to_events(lines, 65536))
    assert len(events) == 1, text
    return template(events[0].text)


# --- the corpus --------------------------------------------------------------------------------


def test_the_corpus_is_big_enough() -> None:
    assert len(GROUPS) >= 30
    assert all(len(group) >= 3 for group in GROUPS)


@pytest.mark.parametrize("group", GROUPS, ids=[group[0][:50] for group in GROUPS])
def test_same_problem_one_template(group: list[str]) -> None:
    assert len({event_template(line) for line in group}) == 1


def test_different_problems_differ() -> None:
    firsts = [event_template(group[0]) for group in GROUPS]
    assert len(set(firsts)) == len(GROUPS)


def test_no_template_is_shared_between_groups() -> None:
    owner: dict[str, int] = {}
    for position, group in enumerate(GROUPS):
        for line in group:
            assert owner.setdefault(event_template(line), position) == position


def test_near_misses_stay_apart() -> None:
    def of(word: str) -> str:
        return template(f"connect to 192.0.2.1:25: Connection {word}")

    assert of("refused") != of("reset")
    assert template("Timeout reading from 192.0.2.1") != template("Timeout writing to 192.0.2.1")
    assert template("Traceback (most recent call last):\nValueError: bad") != template(
        "Traceback (most recent call last):\nKeyError: bad"
    )


# --- what is masked ----------------------------------------------------------------------------


def test_template_examples() -> None:
    assert (
        template(
            "2026-01-02T03:04:05.123Z upstream 10.0.3.7:8080 timed out after 30s (req 9f8e7d6c5b4a)"
        )
        == "<ts> upstream <ip> timed out after <n> (req <hex>)"
    )
    assert (
        template('Device "kitchen_motion" (0x00158d0001a2b3c4) not responding')
        == "Device <str> (<hex>) not responding"
    )
    assert (
        template("GET /api/items/4412?page=3&token=[redacted] 502") == "GET /api/items/<n>?<q> <n>"
    )


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("at 2026-01-02T03:04:05Z done", "at <ts> done"),
        ("at 2026-01-02T03:04:05.123456+01:00 done", "at <ts> done"),
        ("at 2026-01-02 03:04:05,123 done", "at <ts> done"),
        ("at 2026-01-02 03:04 done", "at <ts> done"),
        ("at 2026/01/02 03:04:05 done", "at <ts> done"),
        ("on 2026-01-02 done", "on <ts> done"),
        ("at 20260102T030405Z done", "at <ts> done"),
        ("[02/Jan/2026:03:04:05 +0000] done", "[<ts>] done"),
        ("Fri, 02 Jan 2026 03:04:05 GMT done", "<ts> done"),
        ("2 January 2026 done", "<ts> done"),
        ("Jan  2 03:04:05 host1 sshd", "<ts> host1 sshd"),
        ("Fri Jan  2 03:04:05 2026 done", "<ts> done"),
        ("on Jan 2, 2026 done", "on <ts> done"),
        ("at 12/31/2026 done", "at <ts> done"),
        ("at 03:04:05 done", "at <ts> done"),
        ("at 03:04:05.123 done", "at <ts> done"),
        ("at 3:04:05 PM done", "at <ts> done"),
        ("at 03:04:05: done", "at <ts>: done"),
        # A padded hour, a month with no year, a month name in other orders, klog's prefix.
        ("at 2026-01-02  3:04:05 done", "at <ts> done"),
        ("at 2026-01-02 3:04:05 done", "at <ts> done"),
        ("at 2026-01-02T3:04 done", "at <ts> done"),
        ("2 Jan 03:04:05 - [error] x", "<ts> - [error] x"),
        ("15 March 13:04:05 - x", "<ts> - x"),
        ("Fri 2 Jan 03:04:05 - x", "<ts> - x"),
        ("on January 2nd 2026 done", "on <ts> done"),
        ("on 2nd January 2026 done", "on <ts> done"),
        ("on Jan 2 2026 03:04:05 done", "on <ts> done"),
        ("E0102 13:04:05.123456       1 reflector.go:138] x", "<ts> <n> reflector.go:<n>] x"),
        ("I1130 23:59:59.000001 x", "<ts> x"),
        ("W0314 03:04:05 x", "<ts> x"),
        ("F0314 3:04:05 x", "<ts> x"),
        # Not times.
        ("e0102 13:04:05 x", "<hex> <ts> x"),
        ("X0102 13:04:05 x", "X0102 <ts> x"),
        ("May the force be with you", "May the force be with you"),
        ("2 Jan is a date", "<n> Jan is a date"),
        ("ports 80:80", "ports <n>:<n>"),
        ("ratio 3:4", "ratio <n>:<n>"),
    ],
)
def test_timestamps(line: str, expected: str) -> None:
    assert template(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("job 3f2a9c1e-7b4d-4e8a-9c3b-1a2b3c4d5e6f ended", "job <uuid> ended"),
        ("job 3F2A9C1E-7B4D-4E8A-9C3B-1A2B3C4D5E6F ended", "job <uuid> ended"),
        ("mail from alice.b+tag@example.com failed", "mail from <email> failed"),
        ("mail to bob@mail.example.co.uk failed", "mail to <email> failed"),
        ("a@b", "a@b"),
        ("seen aa:bb:cc:dd:ee:ff on eth0", "seen <mac> on eth0"),
        ("seen AA-BB-CC-DD-EE-FF today", "seen <mac> today"),
        ("ieee 00:15:8d:00:01:a2:b3:c4 joined", "ieee <mac> joined"),
    ],
)
def test_identifiers(line: str, expected: str) -> None:
    assert template(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("from 192.0.2.14 failed", "from <ip> failed"),
        ("from 192.0.2.14:51522 failed", "from <ip> failed"),
        ("from 192.0.2.14. Done", "from <ip>. Done"),
        ("net 192.0.2.0/24 down", "net <ip> down"),
        ("from 2001:db8::1 failed", "from <ip> failed"),
        ("from [2001:db8::1]:8080 failed", "from <ip> failed"),
        ("from fe80::1%eth0 failed", "from <ip> failed"),
        ("from fe80::1: failed", "from <ip>: failed"),
        ("from ::1 failed", "from <ip> failed"),
        ("from ::ffff:192.0.2.1 failed", "from <ip> failed"),
        ("from 2001:db8:0:0:0:0:0:1 failed", "from <ip> failed"),
        # Not addresses: too many parts, out of range, a scope operator, a bare colon pair.
        ("version 1.2.3.4.5 out", "version <n> out"),
        ("from 999.1.1.1 failed", "from <n> failed"),
        ("std::vector push failed", "std::vector push failed"),
        ("a :: b", "a :: b"),
        ("Foo::bar::baz failed", "Foo::bar::baz failed"),
    ],
)
def test_addresses(line: str, expected: str) -> None:
    assert template(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("req 9f8e7d6c5b4a done", "req <hex> done"),
        ("req 9F8E7D6C5B4A done", "req <hex> done"),
        ("sha deadbeef1 done", "sha <hex> done"),
        ("addr 0xff done", "addr <hex> done"),
        ("addr 0XDEADBEEF done", "addr <hex> done"),
        ("(0x1d)", "(<hex>)"),
        # Hexadecimal letters alone are a word.
        ("word deadbeef done", "word deadbeef done"),
        ("word facade done", "word facade done"),
        ("word cafe done", "word cafe done"),
        # A short run with a digit and a letter is an identifier, whichever it starts with, so
        # that two exchanges of one shape share a template.
        ("id abc123 done", "id <hex> done"),
        ("frame 0a1b 2c3d ff00 e1e2 received", "frame <hex> <hex> <hex> <hex> received"),
        # After a `#`, a run of hex with a letter in it is a counter, from three characters.
        ("tag #beef done", "tag #<hex> done"),
        ("tag #be1f done", "tag #<hex> done"),
        ("ep1>#b8e locked", "ep1>#<hex> locked"),
        ("ep1>#eaca locked", "ep1>#<hex> locked"),
        ("tag #fa done", "tag #fa done"),
        ("worker 31#31 up", "worker <n>#<n> up"),
        ("issue #be done", "issue #be done"),
        ("issue #bear done", "issue #bear done"),
        ("exchange @27:1\u2022a1b2\u21f5c3d4", "exchange @<n>:<n>\u2022<hex>\u21f5<hex>"),
        ("exchange @3:2\u2022fe01\u21f50d9a", "exchange @<n>:<n>\u2022<hex>\u21f5<hex>"),
        # Beside a mark that is not ASCII, a run of hex letters alone is an identifier too.
        ("exchange @3:2\u2022bcca\u21f50d9a", "exchange @<n>:<n>\u2022<hex>\u21f5<hex>"),
        ("exchange \u00abdead\u00bb", "exchange \u00ab<hex>\u00bb"),
        # A letter that is not ASCII is part of a word, and a space parts a mark from one.
        ("caf\u00e9 face \u2022 decade", "caf\u00e9 face \u2022 decade"),
        ("na\u00efve beef", "na\u00efve beef"),
        # Three characters is still a name or a number.
        ("codec ac3 on", "codec ac3 on"),
        ("pid 1a2 on", "pid <n> on"),
        # A run is bounded by non-word characters; a mixed run that is not hex is an identifier
        # when its letters and digits keep changing places, and a name when they do not.
        ("x9f8e7d6c5b4a", "<id>"),
        ("client x7Kq9zP2 joined", "client <id> joined"),
        ("token aZ3kP9qL", "token <id>"),
        ("job abc123xyz789 done", "job <id> done"),
        ("zigbee2mqtt sha256sum md5sum aarch64 base64url", None),
        ("disk sda12 ext4 h264 log4j python3 x86 eth0 wlan0", None),
        ("req_9f8e7d6c5b4a", "req_<hex>"),
        ("req_a1b2c3d4e5f6", "req_<hex>"),
        ("mqttjs_a1b2c3d4", "mqttjs_<hex>"),
        ("mqttjs_9f8e7d6c", "mqttjs_<hex>"),
        ("tasmota_A1B2C3D4 on", "tasmota_<hex> on"),
        ("sensor.0x00158d0001a2b3c4_battery", "sensor.<hex>_battery"),
        ("a9f8e7d6c5b4a_x", "<hex>_x"),
        ("9f8e7d6c5b4ax", "<n>"),
        # All digits is a number, however long, so that sizes agree whatever their length.
        ("took 9876543 ns", "took <n> ns"),
        ("took 12345678 ns", "took <n> ns"),
        ("took 1767323045123456 ns", "took <n> ns"),
    ],
)
def test_hex(line: str, expected: str | None) -> None:
    assert template(line) == (line if expected is None else expected)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ('says "hello there" ok', "says <str> ok"),
        ("says 'hello there' ok", "says <str> ok"),
        ('says "" ok', "says <str> ok"),
        (r'says "a \"b\" c" ok', "says <str> ok"),
        (r"says 'a \'b\' c' ok", "says <str> ok"),
        ("name='kitchen_motion',x=1", "name=<str>,x=<n>"),
        # An apostrophe is not a quote.
        ("can't open it", "can't open it"),
        ("the users' table 'x' is gone", "the users' table <str> is gone"),
        ("it's a 'quoted' word's end", "it's a <str> word's end"),
        ("rock 'n' roll", "rock <str> roll"),
        ("unclosed 'quote here", "unclosed 'quote here"),
        ('unclosed "quote here', 'unclosed "quote here'),
    ],
)
def test_quoted_strings(line: str, expected: str) -> None:
    assert template(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("GET /x?a=1&b=2 ok", "GET /x?<q> ok"),
        ("GET /x?a=1&b=[redacted]&c=%20x ok", "GET /x?<q> ok"),
        ("GET /x?a[]=1&a[]=2 ok", "GET /x?<q> ok"),
        ("(GET /x?a=1)", "(GET /x?<q>)"),
        ("GET /x?a=https://example.com/y?z=1", "GET /x?<q>"),
        # A question mark that does not open a query string.
        ("Is it down? yes", "Is it down? yes"),
        ("GET /x?flag ok", "GET /x?flag ok"),
        ("what?x", "what?x"),
    ],
)
def test_query_strings(line: str, expected: str) -> None:
    assert template(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("took 12ms", "took <n>"),
        ("used 3.5GB of 8GiB", "used <n> of <n>"),
        ("disk 91% full", "disk <n> full"),
        ("retry 3 of 5", "retry <n> of <n>"),
        ("temp -4.5 C", "temp -<n> C"),
        ("1,234 rows", "<n>,<n> rows"),
        ("(code 23)", "(code <n>)"),
        ("pid=4821", "pid=<n>"),
        ("kernel 6.1.0 booted", "kernel <n> booted"),
        ("[Errno 111]", "[Errno <n>]"),
        ("30s", "<n>"),
        # A digit after a letter is part of a name.
        ("disk sda1 full", "disk sda1 full"),
        ("utf8 decode failed", "utf8 decode failed"),
        ("zigbee2mqtt stopped", "zigbee2mqtt stopped"),
        ("http2 stream reset", "http2 stream reset"),
        ("ipv4 only", "ipv4 only"),
        ("worker_3 died", "worker_<n> died"),
        ("SyncWorker_12", "SyncWorker_<n>"),
        # A number does not take the words of a snake_case name after it.
        ("3d_printer_bed_temp", "<n>_printer_bed_temp"),
        ("3d_printer_nozzle_temp", "<n>_printer_nozzle_temp"),
        ("12_000 rows", "<n>_<n> rows"),
        ("1a000 rows", "<hex> rows"),
        ("1g000 rows", "<n> rows"),
        # A version is one number, with or without its v.
        ("app v1.2.3 up", "app <n> up"),
        ("app v10.14 up", "app <n> up"),
        ("api v2 up", "api v2 up"),
        ("a v1.x up", "a v1.x up"),
        ("psycopg2.OperationalError", "psycopg2.OperationalError"),
        # ASCII digits only.
        ("٣ items", "٣ items"),
    ],
)
def test_numbers(line: str, expected: str) -> None:
    assert template(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # The message of a JSON or logfmt line, under any of its keys, in any case. A JSON
        # object alone on its line is a structured line; behind a prefix it is text like the rest.
        ('app: {"msg":"disk full"}', 'app: {"msg":"disk full"}'),
        ('app: {"msg": "disk full"}', 'app: {"msg": "disk full"}'),
        ('app: { "msg" : "disk full" }', 'app: { "msg" : "disk full" }'),
        ('{"MSG":"Disk Full"}', '{"MSG":"Disk Full"}'),
        ('app: {"level":"error","message":"x"}', 'app: {"level":"error","message":"x"}'),
        ('msg="disk full" path="/data"', 'msg="disk full" path=<str>'),
        ('Err="timed out" reason="gone"', 'Err="timed out" reason="gone"'),
        ("msg='disk full'", "msg='disk full'"),
        ('event="x" detail="y" description="z" status="s" lvl="l" severity="v"', None),
        # What is inside a kept string is masked like any other text.
        ('msg="open 192.0.2.1:80 in 12ms"', 'msg="open <ip> in <n>"'),
        ('msg="job 3f2a9c1e-7b4d-4e8a-9c3b-1a2b3c4d5e6f took 3s"', 'msg="job <uuid> took <n>"'),
        (r'app: {"msg":"cannot open \"/data/x\" now"}', 'app: {"msg":"cannot open <str> now"}'),
        ("msg=\"it's 'x' here\"", 'msg="it\'s <str> here"'),
        # Any other key holds a value.
        (
            'app: {"msg":"a","path":"/data","host":"db-1"}',
            'app: {"msg":"a",<str>:<str>,<str>:<str>}',
        ),
        ('error_message="disk full"', 'error_message="disk full"'),
        ('errorMessage="disk full"', 'errorMessage="disk full"'),
        ('error_msg="disk full"', 'error_msg="disk full"'),
        ('{"exception":"disk full"}', '{"exception":"disk full"}'),
        (
            'app: {"@m":"disk full 3","@mt":"disk {n}"}',
            'app: {"@m":"disk full <n>","@mt":"disk {n}"}',
        ),
        ('my_msg="disk full"', "my_msg=<str>"),
        ('x.msg="disk full"', "x.msg=<str>"),
        ('xmsg="disk full"', "xmsg=<str>"),
        ('msgs="disk full"', "msgs=<str>"),
        ('"msg" "disk full"', "<str> <str>"),
        # The argument of a printed exception.
        ("Error('boom 3')", "Error('boom <n>')"),
        ("ValueError('bad 3')", "ValueError('bad <n>')"),
        ("OSError(2, 'No such file')", "OSError(<n>, 'No such file')"),
        ("DeprecationWarning('old')", "DeprecationWarning('old')"),
        ('KeyboardException("x")', 'KeyboardException("x")'),
        ("Error(\"say 'hi'\")", 'Error("say <str>")'),
        # Not one: the name is not an exception, or the string is not its argument.
        ("Foo('boom')", "Foo(<str>)"),
        ("ValueError: bad int() with base 10: 'abc'", "ValueError: bad int() with base <n>: <str>"),
        ("KeyError: 'x'", "KeyError: <str>"),
        ("Error(foo('x'))", "Error(foo(<str>))"),
        # Only a string before any other quote, after bare arguments, is the message.
        ("Error('a', 'b')", "Error('a', <str>)"),
    ],
)
def test_message_strings_are_kept(line: str, expected: str | None) -> None:
    if expected is None:
        assert template(line) == line
    else:
        assert template(line) == expected


def test_the_redaction_marker_stays() -> None:
    assert template(f"password={REDACTED} retry 3") == f"password={REDACTED} retry <n>"
    assert template(f'token="{REDACTED}" retry 3') == f'token="{REDACTED}" retry <n>'
    assert (
        template(f"user {REDACTED}@example.com {REDACTED}")
        == f"user {REDACTED}@example.com {REDACTED}"
    )
    assert template(f"{REDACTED}{REDACTED}") == f"{REDACTED}{REDACTED}"


def test_whitespace_is_collapsed() -> None:
    assert template("  a \t b\u00a0 c  ") == "a b c"
    assert template("") == ""
    assert template(" \n\t ") == ""


def test_the_template_is_truncated() -> None:
    long = template("word " * 200)
    assert len(long) <= 300
    assert long == ("word " * 60).rstrip()


# --- several lines -----------------------------------------------------------------------------


def test_multi_line_template_uses_first_and_last_line() -> None:
    text = (
        "Traceback (most recent call last):\n"
        '  File "/app/x.py", line 4, in f\n'
        "    g()\n"
        "KeyError: 'k7'"
    )
    assert template(text) == "Traceback (most recent call last): | KeyError: <str>"


def test_the_middle_of_an_event_does_not_matter() -> None:
    one = template("start 1\nmiddle a\nend 3")
    two = template("start 1\nsomething else entirely\nmore\nend 3")
    assert one == two == "start <n> | end <n>"


JAVA_TRACE = (
    "org.springframework.beans.factory.BeanCreationException: Error creating bean\n"
    "\tat org.springframework.Foo.bar(Foo.java:12)\n"
    "Caused by: {cause}\n"
    "\tat java.base/java.net.Net.connect0(Native Method)\n"
    "\t... 23 more"
)


LOGBACK_TRACE = (
    "org.springframework.beans.factory.BeanCreationException: Error creating bean\n"
    "\tat org.springframework.Foo.bar(Foo.java:12)\n"
    "Caused by: {cause}\n"
    "\tat java.base/java.net.Net.connect0(Native Method)\n"
    "\t... 58 common frames omitted"
)


def test_logbacks_trailer_is_not_a_last_line() -> None:
    refused = template(LOGBACK_TRACE.format(cause="java.net.ConnectException: Connection refused"))
    denied = template(LOGBACK_TRACE.format(cause="java.sql.SQLException: Access denied"))
    assert refused.endswith(" | Caused by: java.net.ConnectException: Connection refused")
    assert refused != denied


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("retry 2 decoders 03:04:05", "retry <n> decoders <ts>"),
        ("found 3 separators 1024 bytes", "found <n> separators <n> bytes"),
        ("2 Mar 03:04:05 x", "<ts> x"),
        ("2 March 03:04:05 x", "<ts> x"),
        ("2 Sept 03:04:05 x", "<ts> x"),
        ("2 Marching 03:04:05 x", "<n> Marching <ts> x"),
        ("on Marching 2 2026", "on Marching <n> <n>"),
        ("[02/Jan/2026:03:04:05 +0000]", "[<ts>]"),
        ("Sept. 2, 2026 x", "<ts> x"),
        ("2 Mayhem 2026 x", "<n> Mayhem <n> x"),
    ],
)
def test_a_month_is_a_whole_word(line: str, expected: str) -> None:
    assert template(line) == expected


def test_the_last_line_is_not_a_frame_or_a_trailer() -> None:
    refused = template(JAVA_TRACE.format(cause="java.net.ConnectException: Connection refused"))
    denied = template(JAVA_TRACE.format(cause="java.sql.SQLException: Access denied"))
    assert refused == (
        "org.springframework.beans.factory.BeanCreationException: Error creating bean"
        " | Caused by: java.net.ConnectException: Connection refused"
    )
    assert refused != denied


@pytest.mark.parametrize(
    "frames",
    [
        "\tat a.b.C.d(C.java:1)\n\tat a.b.E.f(E.java:2)",
        "  at a.b.C.d (/app/c.js:1:2)\n  at a.b.E.f (/app/e.js:2:3)",
        "\t... 12 more",
        "\t... 12 more\n",
        '  File "/app/a.py", line 4, in f',
        "\t/app/main.go:42 +0x1d",
        "\tmain.main()\n\t/app/main.go:42 +0x1d",
        "goroutine 1 [running]:",
        "created by main.main in goroutine 1",
        "created by main.main in goroutine 1\n\t/app/main.go:12 +0x5a",
        "\t... 58 common frames omitted",
        "\t... 7 more\n\t... 58 common frames omitted",
        "    ~^^^",
        "    ^^^^^^^^",
        "        ~~~~~~^^^^^",
        "  at async Promise.all (index 0)",
        "  at new Foo (/app/foo.js:1:2)",
        "  at /app/foo.js:1:2",
        "  at Object.<anonymous> (/app/foo.js:1:2)",
        "\tat com.example.Foo$Bar.<init>(Foo.java:3)",
        "\tat a.b.C.d(C.java:1)\n\n\tat a.b.E.f(E.java:2)\n\n",
        # Node's alias frames, Java's module versions and class loaders, a frame with no source.
        "    at TCPConnectWrap.afterConnect [as oncomplete] (node:net:1595:16)",
        "    at Socket.emit [as _emit] (/app/node_modules/x/index.js:3:9)",
        "\tat java.base@17.0.2/java.lang.Thread.run(Thread.java:833)",
        "\tat com.foo.loader/foo@9.0/com.foo.Bar.baz(Bar.java:12)",
        "    at <anonymous>",
        "    at new Promise (<anonymous>)",
        "    at file:///app/server.mjs:4:7",
        "    at async file:///app/server.mjs:4:7",
        "    at node:internal/main/run_main_module:28:49",
        # Go's functions, with and without a receiver, and the end of `go run`.
        "main.main()",
        "main.foo(0x1)",
        "main.(*Worker).run(0xc000012345, {0x4a2b3c?, 0x5c1a20?})",
        "github.com/example/app/server.(*Server).Serve(0xc0001a2000)",
        "panic({0x4a2b3c?, 0x5c1a20?})",
        "created by main.start in goroutine 1",
        "created by main.start",
        "exit status 2",
        # Node's version under its banner, and an error's properties after its frames.
        "\nNode.js v20.11.0",
        "    at a (/app/a.js:1:2) {\n  code: 'ECONNREFUSED',\n  port: 5432\n}",
        "Emitted 'error' event on Socket instance at:\n    at emitErrorNT (node:internal/x:1:2)",
    ],
)
def test_frames_after_the_first_line_add_nothing(frames: str) -> None:
    text = f"boom 1\n{frames}"
    # What is left is the first line, as a last line has to be one that is no frame.
    assert template(text) == "boom <n>"


def test_an_event_of_frames_alone_falls_back_to_its_last_line() -> None:
    assert (
        template("\tat a.B.c(B.java:1)\n\tat a.B.d(B.java:2)")
        == "at a.B.c(B.java:<n>) | at a.B.d(B.java:<n>)"
    )


def test_a_line_that_only_looks_like_a_frame_is_one() -> None:
    assert template("start 1\nattempt at 3 failed") == "start <n> | attempt at <n> failed"
    assert template("start 1\n  at least 3 failed") == "start <n> | at least <n> failed"
    assert template("Report:\n  at most 3 files kept") == "Report: | at most <n> files kept"
    assert template("Report:\n  at 3 files skipped") == "Report: | at <n> files skipped"


@pytest.mark.parametrize(
    ("last", "expected"),
    [
        ("  at noon (local time)", "at noon (local time)"),
        ("  at 12:30:00 retried", "at <ts> retried"),
        ("  at 12:30:00", "at <ts>"),
        ("  at home (see notes)", "at home (see notes)"),
        ("created by admin", "created by admin"),
        ("created by admin in goroutine 1", "created by admin in goroutine <n>"),
        ("retry(3)", "retry(<n>)"),
        ("Report done (3 files)", "Report done (<n> files)"),
        ("exit status unknown", "exit status unknown"),
        ("Node.js is required", "Node.js is required"),
        ("}", "}"),
    ],
)
def test_prose_in_the_shape_of_a_frame_is_still_a_last_line(last: str, expected: str) -> None:
    assert template(f"start 1\n{last}") == f"start <n> | {expected}"


@pytest.mark.alone
def test_many_trailing_frames_do_not_cost_more() -> None:
    text = "boom\n" + "\tat a.B.c(B.java:1)\n" * 100_000
    started = time.perf_counter()
    assert template(text) == "boom"
    assert time.perf_counter() - started < 0.2


def test_two_lines_are_joined_with_a_bar() -> None:
    assert template("first 1\nlast 2") == "first <n> | last <n>"


def test_trailing_blank_lines_are_not_the_last_line() -> None:
    assert template("first 1\nlast 2\n\n  \n") == "first <n> | last <n>"
    assert template("first 1\n") == "first <n>"


def test_the_template_keeps_the_start_of_each_line() -> None:
    first = "a" * 250 + " 1\n" + "middle\n" + "z" * 250 + " 2"
    assert template(first) == ("a" * 250 + " <n> | " + "z" * 250)[:300]


# --- stability ---------------------------------------------------------------------------------


@pytest.mark.parametrize("line", ALL_LINES)
def test_template_is_stable_under_reapplication(line: str) -> None:
    once = event_template(line)
    assert template(once) == once


def test_the_level_corpus_is_stable_too() -> None:
    for line, _ in CASES:
        once = template(line)
        assert template(once) == once


_PIECES = [
    *"0123456789abcdefABCDEFxXzZ",
    *" \t\n\n\"'\\?&=:.,;/-_+%@#!()[]{}<>|*~",
    "[redacted]",
    'msg="',
    '"msg":"',
    "level=",
    "Error(",
    "KeyError(",
    "err='",
    '\\"',
    "<n>",
    "<ts>",
    "<ip>",
    "<hex>",
    "<str>",
    "<uuid>",
    "<email>",
    "<mac>",
    "?<q>",
    "0x",
    "::",
    "192.0.2.1",
    "2001:db8::1",
    "[::1]:80",
    "12:30:45",
    "2026-01-02T03:04:05Z",
    "Jan 2 03:04:05",
    "2 Jan 3:04:05",
    "E0102 13:04:05.123",
    "2026-01-02  3:04",
    "v1.2.3",
    "mqttjs_a1b2c3d4",
    "\\n\tat a.B.c(B.java:1)",
    "\n\t... 3 more",
    "\nCaused by: x",
    "aa:bb:cc:dd:ee:ff",
    "deadbeef",
    "9f8e7d6c5b4a",
    "user@example.com",
    "3f2a9c1e-7b4d-4e8a-9c3b-1a2b3c4d5e6f",
    "12ms",
    "91%",
    "3.5GB",
    "sda1",
    "\u2019",
    "\u0130",
    "\u00e9",
    "\u00a0",
    "\r",
]


def test_template_is_stable_over_seeded_fuzz() -> None:
    rng = random.Random(20261110)  # noqa: S311 -- reproducible test data, not security
    for _ in range(4000):
        text = "".join(rng.choice(_PIECES) for _ in range(rng.randint(1, 60)))
        once = template(text)
        assert len(once) <= 300
        assert template(once) == once, repr(text)


def test_template_is_stable_over_long_fuzz() -> None:
    rng = random.Random(7)  # noqa: S311 -- reproducible test data, not security
    for _ in range(40):
        text = "".join(rng.choice(_PIECES) for _ in range(rng.randint(400, 1500)))
        once = template(text)
        assert template(once) == once, repr(text)


# --- cost --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "unit",
    [
        "a",
        "1.2.3.4 ",
        'x "\\',
        "'a ",
        "?a",
        "@",
        ":",
        "ab:",
        "0x",
        "9f8e7d6c5",
        "a@b.",
        "1 ",
        " ",
        "<n>",
        "[redacted]",
        'msg="a" ',
        '"msg":"a",',
        "Error('a' ",
        'msg="\\"',
        "'a' ",
        '"a" ',
    ],
)
@pytest.mark.alone
def test_a_two_megabyte_line_is_cheap(unit: str) -> None:
    text = unit * (2_000_000 // len(unit))
    started = time.perf_counter()
    result = template(text)
    assert time.perf_counter() - started < 0.5
    assert len(result) <= 300


HOSTILE = [
    '\\"',
    '"\\',
    "'\\",
    "\\'",
    "'\\'",
    '"\\"',
    "x'\\",
    ' "',
    " '",
    "a:",
    ":",
    "::",
    "[::",
    "1:",
    "1.",
    "0x",
    "a1",
    "a@",
    "?a",
    "?a=",
    "[",
    "<",
    "-",
    "9f8e",
    "abcd\u2022",
    "\u2022abcd",
    "abcdef",
    "x7Kq9",
    "#",
    "#1",
    "a_",
    "1_",
    "msg=",
    'msg="',
    "Error('",
    'Error("',
    "E0102 ",
    "Jan ",
    "1 Jan ",
    "2026-01-02 ",
    "\\\n",
    "\n  at a(",
    "\n  at a:1:1",
    "\n  ~^",
    "  ~^ ",
    "\n\t... 3 more",
    "\ncreated by ",
    "\n  at ",
    " ",
    "\n  at a [as ",
    "\n  at a [as b] (",
    "\n  at a (x:1",
    "\n  at a.b@",
    "\n  at <",
    "\na.(*",
    "\na.b(",
    "\npanic(",
    "\ncreated by a.",
    "\nexit status ",
    "\nNode.js v",
    "\n}",
    "{\n",
    "\nEmitted '",
]


@pytest.mark.alone
@pytest.mark.parametrize("unit", HOSTILE)
def test_a_hostile_event_costs_no_more_than_an_ordinary_one(unit: str) -> None:
    # Under the cap, so the bound is on the work per event, not on its size: an event of
    # ordinary lines of this length takes under a millisecond, and a quadratic pattern 90.
    line = (unit * 4096)[:4096]
    text = f"{line}\n{line}"
    template(text)
    best = min(_time(text) for _ in range(3))
    assert best < 0.02, f"{best * 1000:.1f} ms"


STRUCTURED_HOSTILE = [
    '{"level":"error","logger":"a","msg":"' + "x 192.0.2.1 " * 330 + '"}',
    '{"msg":"m","error":"' + '\\"' * 1500 + '"}',
    '{"a":' + "[" * 2000 + "1" + "]" * 2000 + ',"msg":"m"}',
    "{" * 4096,
    '{"msg":"' + "\\u0041" * 600 + '"}',
    "{" + '"k":[1,{"a":"b"}],' * 200 + '"msg":"m","x":"broken',
    "{" + '"k": 1 ,' * 500 + '"msg"',
]


@pytest.mark.parametrize("line", STRUCTURED_HOSTILE, ids=range(len(STRUCTURED_HOSTILE)))
def test_a_structured_line_costs_no_more(line: str) -> None:
    assert len(line) <= 4096
    template(line)
    best = min(_time(line) for _ in range(3))
    assert best < 0.02, f"{best * 1000:.1f} ms"


def _time(text: str) -> float:
    started = time.perf_counter()
    template(text)
    return time.perf_counter() - started


@pytest.mark.alone
def test_a_two_megabyte_event_of_many_lines_is_cheap() -> None:
    text = "\n".join(f"line {number} 192.0.2.1" for number in range(100_000))
    started = time.perf_counter()
    assert template(text) == "line <n> <ip> | line <n> <ip>"
    assert time.perf_counter() - started < 0.5


# --- structured lines --------------------------------------------------------------------------

PROXY_LINE = (
    '{"level":"error","ts":1767323045.1,"logger":"http.log.error",'
    '"msg":"dial tcp 192.0.2.5:8080: connect: connection refused",'
    '"request":{"remote_ip":"192.0.2.14"}}'
)


def test_structured_title_is_level_logger_and_message() -> None:
    assert (
        template(PROXY_LINE) == "error http.log.error: dial tcp <ip>: connect: connection refused"
    )


def test_structured_error_key_is_appended() -> None:
    line = '{"level":"warn","logger":"app","msg":"request failed","error":"timeout after 30s"}'
    assert template(line) == "warn app: request failed | timeout after <n>"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ('{"msg":"disk full","pid":7}', "disk full"),
        ('{"level":"error","msg":"disk full"}', "error: disk full"),
        ('{"logger":"app","msg":"disk full"}', "app: disk full"),
        ('{"level":50,"msg":"disk full"}', "disk full"),
        ('{"level":50,"logger":"app","msg":"disk full"}', "app: disk full"),
        ('{"level":30.5,"msg":"disk full"}', "disk full"),
        ('{"lvl":"warn","name":"db","message":"slow query"}', "warn db: slow query"),
        ('{"@l":"Error","@mt":"Failed for {User}","@m":"Failed for bob"}', "error: Failed for bob"),
        ('{"severity":"ERROR","component":"c","event":"started"}', "error c: started"),
        ('{"msg":"m","err":"first","error":"second"}', "m | second"),
        ('{"msg":"m","exception":"boom","extra":{"error":"nested"}}', "m | boom"),
        ('{"msg":"m","error":{"code":5}}', "m"),
        ('{"msg":"m","error":""}', "m"),
        ('{"level":true,"msg":"m"}', "m"),
        ('{"level":"","logger":"","msg":"m"}', "m"),
        ('  {"msg":"padded"}  ', "padded"),
    ],
)
def test_structured_shapes(line: str, expected: str) -> None:
    assert template(line) == expected


def test_structured_message_wins_in_key_order() -> None:
    assert template('{"message":"b","msg":"a"}') == "a"
    assert template('{"event":"e","message":"b"}') == "b"


def test_structured_keys_other_than_the_four_do_not_tell_lines_apart() -> None:
    first = '{"level":"info","msg":"m","a":{"x":1},"status":200,"headers":{"h":["1"]}}'
    second = '{"level":"info","msg":"m","b":[1,2],"status":404}'
    assert template(first) == template(second)


def test_structured_logger_is_cut_to_sixty_characters() -> None:
    line = '{"logger":"' + "a" * 100 + '","msg":"m"}'
    assert template(line) == "a" * 60 + ": m"


def test_structured_error_is_cut_to_three_hundred_characters() -> None:
    line = '{"msg":"m","error":"' + "b" * 500 + '"}'
    # The whole template is cut at 300 characters, which is the tighter bound.
    assert template(line) == "m | " + "b" * 296


def test_structured_near_misses_stay_apart() -> None:
    base = template(PROXY_LINE)
    assert template(PROXY_LINE.replace("http.log.error", "http.log.access")) != base
    assert template(PROXY_LINE.replace("connection refused", "i/o timeout")) != base
    assert template(PROXY_LINE.replace('"error"', '"warn"')) != base


def test_structured_first_line_of_a_multi_line_event_keeps_the_last_line_rule() -> None:
    text = '{"level":"error","msg":"crashed"}\nTraceback (most recent call last):\nValueError: bad'
    assert template(text) == "error: crashed | ValueError: bad"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ('{"level":"error","msg":', '{"level":"error","msg":'),
        ('[{"msg":"disk full"}]', '[{"msg":"disk full"}]'),
        (
            '{"level":"error","logger":"app","status":500}',
            '{"level":"error",<str>:<str>,"status":<n>}',
        ),
        ('{"msg":""}', '{"msg":""}'),
        ('{"msg":404}', '{"msg":<n>}'),
        ('{"msg":["a"],"message":null}', '{"msg":[<str>],"message":null}'),
        ('{"msg":"' + "x" * 4100 + '"}', None),
    ],
)
def test_structured_fallbacks_are_the_masked_text(line: str, expected: str | None) -> None:
    got = template(line)
    if expected is None:
        # Over the line limit: cut, and masked as text.
        assert got.startswith('{"msg":"xxxx')
    else:
        assert got == expected


def test_a_secret_disguised_by_escapes_never_reaches_the_template() -> None:
    # The redactor reads the raw text, where `\u003d` is not an equals sign; decoding it would
    # bring the secret out whole.
    line = '{"level":"error","msg":"login failed password\\u003dhunter2hunter2"}'
    got = template(line)
    assert "\\" in got  # the escape is still there as text, as the redactor saw it
    assert "password=hunter2" not in got
    assert got.startswith('{"level":')


@pytest.mark.parametrize(
    "line",
    [
        '{"msg":"open https:\\/\\/example.com\\/path"}',
        '{"msg":"bell\\u0007 rung"}',
        '{"msg":"half \\ud800 pair"}',
        '{"msg":"reversed \\u202e text"}',
        '{"msg":"plain","error":"bell\\u0007"}',
        '{"msg":"plain","logger":"a\\/b"}',
        '{"level":"err\\u006fr","msg":"m"}',
        '{"msg":"tab\\there"}',
        '{"msg":"line\\nbreak"}',
        '{"msg":"isolate \\u2066 text"}',
        '{"msg":"Bearer\\u0020hunter2hunter2xyz","k":"-Bearer hunter2hunter2xyz"}',
        '{"msg":"Bearer hunter2hunter2xyz\\/","k":"Bearer hunter2hunter2xyz/"}',
        '{"msg":"caf\\u00e9"}',
    ],
)
def test_a_disguised_or_unclean_field_makes_the_whole_line_text(line: str) -> None:
    got = template(line)
    # Masked as text, so the line's own braces and keys are what is left.
    assert got.startswith("{")
    assert "\\" in line  # the escapes were never decoded into the template
    assert "\x07" not in got and "\ud800" not in got and "\u202e" not in got


def test_ordinary_escaped_quotes_and_backslashes_stay_structured() -> None:
    line = r'{"level":"error","msg":"cannot open \"data\" in C:\\tmp"}'
    assert template(line) == r"error: cannot open <str> in C:\tmp"


def test_a_string_level_is_lower_cased() -> None:
    assert template('{"level":"Error","msg":"m"}') == template('{"level":"error","msg":"m"}')
    assert template('{"level":"ERROR","msg":"m"}') == "error: m"


def test_a_deeply_nested_object_without_a_message_is_masked_text() -> None:
    line = '{"a":' * 600 + "1" + "}" * 600
    assert len(line) <= 4096
    assert template(line).startswith("{<str>:{<str>:")


def test_a_json_error_that_recurses_too_deep_is_masked_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def too_deep(*_: object) -> object:
        raise RecursionError

    monkeypatch.setattr("panoptes.pipeline.fingerprint.json.loads", too_deep)
    monkeypatch.setattr("panoptes.pipeline.fingerprint._DECODER.raw_decode", too_deep)
    assert template('{"msg":"disk full"}') == '{"msg":"disk full"}'


def test_a_string_level_is_cut_to_twenty_characters() -> None:
    assert template('{"level":"' + "e" * 300 + '","msg":"m"}') == "e" * 20 + ": m"


# --- structured lines the redactor broke -------------------------------------------------------

_CADDY_HEADERS = [
    '"User-Agent":["Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)"],"Accept":["image/*"]',
    '"Accept":["*/*"],"User-Agent":["curl/8.4.0"]',
    '"Accept-Encoding":["gzip, br"],"User-Agent":["Mozilla/5.0 (X11; Linux x86_64)"]',
    '"Cookie":["REDACTED"],"Referer":["https://home.example.com/lovelace/0"]',
    '"Sec-Fetch-Mode":["no-cors"]',
]
_CADDY_QUERIES = [
    "/api/camera_proxy/camera.door?token=test-token-not-real",
    "/api/image_proxy/image.door?token=other-token-not-real",
    "/library/parts/7/file.mkv?X-Plex-Token=plex-token-not-real",
    "/Videos/12/stream?api_key=test-key-not-real",
]


def _caddy_line(uri: str, headers: str, remote: str) -> str:
    return (
        '{"level":"error","ts":1767323045.123,"logger":"http.log.error",'
        '"msg":"dial tcp 192.0.2.5:8123: connect: connection refused",'
        f'"request":{{"remote_ip":"{remote}","proto":"HTTP/2.0","method":"GET",'
        f'"host":"home.example.com","uri":"{uri}","headers":{{{headers}}}}},'
        '"duration":0.0012,"status":502,"err_id":"abc123","err_trace":"reverseproxy.go:1373"}'
    )


def test_proxy_lines_with_a_secret_in_a_nested_string_are_one_template() -> None:
    # As the runner does it: the raw line through the real redactor, then the template.
    redactor = Redactor()
    lines = [
        _caddy_line(uri, headers, f"198.51.100.{number}")
        for number, (uri, headers) in enumerate(
            (uri, headers) for uri in _CADDY_QUERIES for headers in _CADDY_HEADERS
        )
    ]
    redacted = [redactor.redact(line) for line in lines]
    for line in redacted:
        assert "not-real" not in line
    assert {template(line) for line in redacted} == {
        "error http.log.error: dial tcp <ip>: connect: connection refused"
    }


def test_a_broken_line_keeps_the_members_before_the_damage() -> None:
    line = (
        '{"level":"warn","logger":"app","msg":"upstream slow","error":"timeout",'
        '"uri":"/x?token=' + REDACTED + ' (X11)"]}},"status":504}'
    )
    assert template(line) == "warn app: upstream slow | timeout"


def test_a_broken_line_loses_an_error_after_the_damage() -> None:
    line = '{"msg":"upstream slow","uri":"/x?token=' + REDACTED + ' (X11)"]},"error":"timeout"}'
    assert template(line) == "upstream slow"


@pytest.mark.parametrize(
    "line",
    [
        '{"level":"error","request":{"uri":"/x?token=' + REDACTED + ' (X11)"]}},"msg":"m"}',
        '{"level":"error","msg" "m","uri":"/x?token=' + REDACTED + '"}',
        '{"level":"error" "msg":"m"}',
        '{level:"error","msg":"m"}',
        '{"msg":"m" "level":"error"}',
    ],
)
def test_a_line_broken_before_its_message_is_masked_text(line: str) -> None:
    # Masked as text: the line's own brace is still its start.
    assert template(line).startswith("{")


def test_a_broken_line_with_a_disguising_escape_is_masked_text() -> None:
    line = '{"msg":"login password\\u003dhunter2","uri":"/x?token=' + REDACTED + ' (X11)"]}'
    assert template(line).startswith("{")


def test_a_broken_line_with_an_unclean_field_is_masked_text() -> None:
    line = '{"msg":"reversed \u202e text","uri":"/x?token=' + REDACTED + ' (X11)"]}'
    assert template(line).startswith("{")


# --- fingerprint -------------------------------------------------------------------------------


def test_fingerprint_separates_sources_and_streams() -> None:
    t = "x"
    assert len({fingerprint(1, "a", t), fingerprint(2, "a", t), fingerprint(1, "b", t)}) == 3
    assert re.fullmatch(r"[0-9a-f]{32}", fingerprint(1, "a", t))


def test_fingerprint_is_deterministic_and_depends_on_the_template() -> None:
    assert fingerprint(1, "a", "x") == fingerprint(1, "a", "x")
    assert fingerprint(1, "a", "x") != fingerprint(1, "a", "y")


def test_fingerprint_fields_cannot_run_together() -> None:
    assert fingerprint(1, "ab", "c") != fingerprint(1, "a", "bc")
    assert fingerprint(11, "a", "c") != fingerprint(1, "1a", "c")


def test_fingerprint_is_the_documented_hash() -> None:
    import hashlib

    expected = hashlib.sha256(b"7\x1fweb\x1ferror <n>").hexdigest()[:32]
    assert fingerprint(7, "web", "error <n>") == expected


def test_fingerprint_accepts_any_text() -> None:
    assert re.fullmatch(r"[0-9a-f]{32}", fingerprint(1, "\ud800", "\ud800 ✓"))


# --- titles ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("shape", "title"),
    [
        ("<ts> WARN Connection closed", "WARN Connection closed"),
        (
            "[<ts>] WARNING: Please, consider using a key pair.",
            "WARNING: Please, consider using a key pair.",
        ),
        ("<ts> | <ts>: ERROR boom", "ERROR boom"),
        ("(<ts>) error x", "error x"),
        ("<ts>,  - ERROR x", "ERROR x"),
        ("error at <ts> again", "error at <ts> again"),
        ("<ts> <ts>", "<ts> <ts>"),
        ("[<ts>]", "[<ts>]"),
        ("[<ts> WARN foo::bar] baz", "[WARN foo::bar] baz"),
        ("[<ts>  INFO x] y", "[INFO x] y"),
        ("[<ts> <ts>] y", "y"),
        ("[<ts> ]", "[<ts> ]"),
        ("[<ts>x] y", "[<ts>x] y"),
        ("error http.log.error: dial tcp", "error http.log.error: dial tcp"),
    ],
)
def test_a_title_leaves_out_a_leading_timestamp(shape: str, title: str) -> None:
    assert title_of(shape) == title


def test_a_title_follows_the_template_of_a_real_line() -> None:
    line = "2026-01-02 03:04:05 ERROR disk full"
    assert title_of(template(line)) == "ERROR disk full"
