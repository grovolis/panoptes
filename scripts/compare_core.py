"""What `compare.py` compares and how it scores a pair, kept apart from the browser so that it
can be tested: the screens, the sizes, the padding, the tolerance and the report.

The pixels themselves are compared in the browser by `compare_diff.js`, which applies the rule
stated here: a pixel differs when any channel differs by more than `TOLERANCE`, or when only one
of the two pictures reaches it.
"""

import struct
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

REFERENCE_DIR = Path("docs") / "specs" / "2026-12-04-web-redesign"
# Out of 255 on each channel. Enough to absorb the anti-aliasing of the same glyph drawn twice,
# well short of any change of colour a reader would notice.
TOLERANCE = 8
# Pixels; Chromium's PNG screenshots are taken at the device scale, like the documentation's.
SCALE = 2
THEMES = ("light", "dark")
SIZES: dict[str, tuple[int, int]] = {"wide": (1440, 960), "phone": (390, 844)}
# The flat colour a shorter picture is extended with, chosen to be in neither theme's palette.
PAD = (255, 0, 255)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class Screen:
    name: str
    reference: str
    # The query string the reference's own script reads near its end, naming the state shown.
    state: dict[str, str]
    # The page of the app, from the scene's streams by `host/stream`.
    app: Callable[[dict[str, int]], str] = field(compare=False)


SCREENS = (
    # `still` ends the overview's entrance at once: with the browser's timers paused for the
    # countdown, the timeout that would end it never fires.
    Screen("overview", "overview.html", {"still": "1"}, lambda s: "/"),
    Screen(
        "overview-week", "overview.html", {"still": "1", "range": "168"}, lambda s: "/?range=168"
    ),
    # The reference opens on its stories, which ship later; with its data one issue to a row they
    # are the list on a shared axis that the app opens on. The table ships too.
    Screen("issues", "issues.html", {}, lambda s: "/issues"),
    Screen("issues-week", "issues.html", {"range": "168"}, lambda s: "/issues?range=168"),
    Screen("issues-table", "issues.html", {"view": "table"}, lambda s: "/issues?view=table"),
    Screen("issues-where", "issues.html", {"view": "where"}, lambda s: "/issues?view=where"),
    Screen("hosts", "hosts.html", {}, lambda s: "/hosts"),
    Screen(
        "logs",
        "logs.html",
        {"host": "db-1", "svc": "postgres"},
        lambda s: f"/logs?stream={s['db-1/postgres']}",
    ),
    Screen(
        "logs-patterns",
        "logs.html",
        {"host": "db-1", "svc": "postgres", "view": "patterns"},
        lambda s: f"/logs?stream={s['db-1/postgres']}&view=patterns",
    ),
)
NAMES = tuple(s.name for s in SCREENS)


@dataclass(frozen=True)
class Pair:
    screen: Screen
    size: str
    theme: str

    @property
    def stem(self) -> str:
        return f"{self.screen.name}-{self.size}-{self.theme}"

    @property
    def viewport(self) -> tuple[int, int]:
        return SIZES[self.size]


def pairs(
    only: Iterable[str] = (), sizes: Iterable[str] = (), themes: Iterable[str] = ()
) -> list[Pair]:
    """Every screen in every size and theme, narrowed by each filter that is not empty."""
    names, sizes, themes = set(only), set(sizes), set(themes)
    for wanted, known in ((names, NAMES), (sizes, tuple(SIZES)), (themes, THEMES)):
        unknown = sorted(wanted - set(known))
        if unknown:
            raise ValueError(f"Unknown: {', '.join(unknown)}; known: {', '.join(known)}")
    return [
        Pair(screen, size, theme)
        for screen in SCREENS
        if not names or screen.name in names
        for size in SIZES
        if not sizes or size in sizes
        for theme in THEMES
        if not themes or theme in themes
    ]


def reference_url(root: Path, screen: Screen) -> str:
    url = (root / REFERENCE_DIR / screen.reference).resolve().as_uri()
    return f"{url}?{urlencode(screen.state)}" if screen.state else url


def png_size(data: bytes) -> tuple[int, int]:
    """Width and height from a PNG's header, which is always its first chunk."""
    if data[:8] != PNG_SIGNATURE or data[12:16] != b"IHDR":
        raise ValueError("Not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def padded_size(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    """Both pictures are extended to the larger of each side, so every pixel of either counts."""
    return max(a[0], b[0]), max(a[1], b[1])


@dataclass(frozen=True)
class Result:
    screen: str
    size: str
    theme: str
    width: int
    height: int
    differing: int

    @property
    def total(self) -> int:
        return self.width * self.height

    @property
    def share(self) -> float:
        """Per cent, to two places, so that the report reads the same on every run."""
        return round(100 * self.differing / self.total, 2) if self.total else 0.0


def report(results: Iterable[Result]) -> dict[str, Any]:
    return {
        "tolerance": TOLERANCE,
        "scale": SCALE,
        "pairs": [
            {
                "screen": r.screen,
                "size": r.size,
                "theme": r.theme,
                "width": r.width,
                "height": r.height,
                "total": r.total,
                "differing": r.differing,
                "share": r.share,
            }
            for r in results
        ],
    }


def summary(results: Iterable[Result]) -> str:
    rows = [("screen", "size", "theme", "pixels", "differing", "share")]
    rows += [
        (r.screen, r.size, r.theme, f"{r.total:,}", f"{r.differing:,}", f"{r.share:.2f} %")
        for r in results
    ]
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    # Words to the left, numbers to the right.
    return "\n".join(
        "  ".join(
            cell.ljust(widths[i]) if i < 3 else cell.rjust(widths[i]) for i, cell in enumerate(row)
        ).rstrip()
        for row in rows
    )
