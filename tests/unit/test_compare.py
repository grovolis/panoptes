import json
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

import pytest

from compare_core import (
    NAMES,
    SCREENS,
    TOLERANCE,
    Result,
    padded_size,
    pairs,
    png_size,
    reference_url,
    report,
    summary,
)

ROOT = Path(__file__).resolve().parents[2]
DIFF_JS = ROOT / "scripts" / "compare_diff.js"


def png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = b"".join(b"\x00" + b"\xff" * 3 * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def test_every_screen_of_the_redesign_is_compared() -> None:
    assert NAMES == (
        "overview",
        "overview-week",
        "issues",
        "issues-week",
        "issues-table",
        "issues-where",
        "hosts",
        "logs",
        "logs-patterns",
    )
    for screen in SCREENS:
        assert (ROOT / "docs" / "specs" / "2026-12-04-web-redesign" / screen.reference).is_file()


def test_each_screen_names_its_page_of_the_app() -> None:
    streams = {"db-1/postgres": 7}
    assert [s.app(streams) for s in SCREENS] == [
        "/",
        "/?range=168",
        "/issues",
        "/issues?range=168",
        "/issues?view=table",
        "/issues?view=where",
        "/hosts",
        "/logs?stream=7",
        "/logs?stream=7&view=patterns",
    ]


def test_a_reference_is_opened_by_file_with_its_state() -> None:
    by_name = {s.name: s for s in SCREENS}
    overview = by_name["overview"]
    assert reference_url(ROOT, overview).endswith("/2026-12-04-web-redesign/overview.html?still=1")
    assert reference_url(ROOT, overview).startswith("file:///")
    assert reference_url(ROOT, by_name["overview-week"]).endswith(
        "/overview.html?still=1&range=168"
    )
    assert reference_url(ROOT, by_name["issues"]).endswith("/issues.html")
    assert reference_url(ROOT, by_name["issues-week"]).endswith("/issues.html?range=168")
    assert reference_url(ROOT, by_name["issues-table"]).endswith("/issues.html?view=table")
    assert reference_url(ROOT, by_name["issues-where"]).endswith("/issues.html?view=where")
    assert reference_url(ROOT, by_name["logs"]).endswith("/logs.html?host=db-1&svc=postgres")
    assert reference_url(ROOT, by_name["logs-patterns"]).endswith(
        "/logs.html?host=db-1&svc=postgres&view=patterns"
    )


def test_every_pair_without_a_filter() -> None:
    chosen = pairs()
    assert len(chosen) == 9 * 2 * 2
    assert len({p.stem for p in chosen}) == len(chosen)
    assert chosen[0].stem == "overview-wide-light"
    assert chosen[0].viewport == (1440, 960)


def test_the_filters_narrow_the_pairs() -> None:
    chosen = pairs(only=["logs", "hosts"], sizes=["phone"], themes=["dark"])
    assert [p.stem for p in chosen] == ["hosts-phone-dark", "logs-phone-dark"]
    assert chosen[0].viewport == (390, 844)


def test_an_unknown_filter_is_refused() -> None:
    with pytest.raises(ValueError, match="Unknown: digests"):
        pairs(only=["digests"])


def test_the_size_is_read_from_the_header() -> None:
    assert png_size(png(3, 5)) == (3, 5)
    with pytest.raises(ValueError, match="Not a PNG"):
        png_size(b"GIF89a" + bytes(30))


def test_pictures_are_padded_to_the_larger_of_each_side() -> None:
    assert padded_size((2880, 3000), (2880, 4100)) == (2880, 4100)
    assert padded_size((800, 10), (780, 20)) == (800, 20)


def test_the_share_is_per_cent_to_two_places() -> None:
    result = Result("overview", "wide", "dark", 3, 1000, 1)
    assert result.total == 3000
    assert result.share == 0.03
    assert Result("overview", "wide", "dark", 0, 0, 0).share == 0.0


def test_the_report_carries_the_tolerance_and_every_count() -> None:
    body = report([Result("logs", "phone", "light", 10, 10, 25)])
    assert body["tolerance"] == TOLERANCE
    assert body["pairs"] == [
        {
            "screen": "logs",
            "size": "phone",
            "theme": "light",
            "width": 10,
            "height": 10,
            "total": 100,
            "differing": 25,
            "share": 25.0,
        }
    ]
    assert json.loads(json.dumps(body)) == body


def test_the_summary_lines_up_its_columns() -> None:
    table = summary(
        [
            Result("overview", "wide", "light", 2880, 3000, 0),
            Result("logs", "phone", "dark", 780, 2000, 1_234_567),
        ]
    ).splitlines()
    assert table[0].split() == ["screen", "size", "theme", "pixels", "differing", "share"]
    assert table[1].split() == ["overview", "wide", "light", "8,640,000", "0", "0.00", "%"]
    assert table[2].split() == ["logs", "phone", "dark", "1,560,000", "1,234,567", "79.14", "%"]
    assert len({len(line) for line in table}) == 1


# The pixels are compared in the browser; Node runs the same functions without a page.
NODE = shutil.which("node")


def run_diff(cases: str) -> dict[str, int]:
    assert NODE is not None
    script = f"""
      {DIFF_JS.read_text(encoding="utf-8")}
      const {{ diff, picture, paint, MARK }} = globalThis.panoptesCompare;
      const t = {TOLERANCE};
      const white = (h = 100) => picture(200, h, [255, 255, 255]);
      const out = {{}};
      {cases}
      console.log(JSON.stringify(out));
    """
    done = subprocess.run(  # noqa: S603  (a fixed program and our own script)
        [NODE, "-"], input=script, capture_output=True, text=True, check=True, timeout=30
    )
    answer: dict[str, int] = json.loads(done.stdout)
    return answer


@pytest.mark.skipif(NODE is None, reason="needs Node")
def test_identical_pictures_differ_by_nothing() -> None:
    assert run_diff("out.n = diff(white(), white(), 200, 100, t).differing;") == {"n": 0}


@pytest.mark.skipif(NODE is None, reason="needs Node")
def test_a_change_beyond_the_tolerance_counts_and_one_within_does_not() -> None:
    counts = run_diff(
        """
        out.block = diff(white(), paint(white(), 5, 5, 10, 20, [0, 0, 0]), 200, 100, t).differing;
        out.within = diff(white(), paint(white(), 9, 9, 1, 1, [255 - t, 255, 255]), 200, 100, t)
          .differing;
        out.beyond = diff(white(), paint(white(), 9, 9, 1, 1, [254 - t, 255, 255]), 200, 100, t)
          .differing;
        out.blue = diff(white(), paint(white(), 9, 9, 3, 1, [255, 255, 0]), 200, 100, t).differing;
        """
    )
    assert counts == {"block": 200, "within": 0, "beyond": 1, "blue": 3}


@pytest.mark.skipif(NODE is None, reason="needs Node")
def test_padding_counts_as_different() -> None:
    counts = run_diff(
        """
        out.taller = diff(white(), white(130), 200, 130, t).differing;
        out.wider = diff(white(), picture(210, 100, [255, 255, 255]), 210, 100, t).differing;
        out.corner = diff(white(130), picture(210, 100, [255, 255, 255]), 210, 130, t).differing;
        """
    )
    assert counts == {"taller": 200 * 30, "wider": 10 * 100, "corner": 10 * 100 + 200 * 30 + 300}


@pytest.mark.skipif(NODE is None, reason="needs Node")
def test_the_diff_marks_what_differs_and_keeps_the_rest_faint() -> None:
    counts = run_diff(
        """
        const d = diff(white(), paint(white(), 0, 0, 1, 1, [0, 0, 0]), 200, 100, t);
        out.mark = [...d.data.slice(0, 4)].join() === [...MARK, 255].join() ? 1 : 0;
        out.faint = d.data[4];
        out.size = d.data.length;
        """
    )
    assert counts == {"mark": 1, "faint": 255, "size": 200 * 100 * 4}
