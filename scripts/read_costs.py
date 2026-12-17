"""What the web app's reads cost the hub, measured over the made-up hub.

Signs in to the hub of `tests/scene.py` (no web app, no watcher) and asks each page's first reads
over the app itself, several times each: one by one, then a page's reads all at once as the page
sends them. It prints the median time of each read, split as the hub's `Server-Timing` splits it
(database, the hub's own work), and its size. Times depend on the machine, so they are not
documented; the figures are for comparing a change against the code before it on one machine.

With `--fresh`, the answers the hub remembers between writes are forgotten before each read, so
that every read is worked out anew: what the owner waits for after acting, rather than what a
read the hub remembers costs. `--self-test` checks that every read answers and says where its time
went, both ways.
"""

import argparse
import asyncio
import json
import re
import statistics
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx
import pyotp

from scene_hub import NOW, PASSWORD, TOTP_SECRET, USERNAME, hub

BASE = "http://127.0.0.1:7266"
# Each page's first reads, as the web app sends them when the page opens.
PAGES: dict[str, tuple[str, ...]] = {
    "today": ("/api/dashboard", "/api/attention", "/api/timeline", "/api/suggestions"),
    "issues": ("/api/issues/problems", "/api/issues", "/api/stories"),
    "issues-table": ("/api/issues/table",),
    "where-it-hurts": ("/api/issues/trouble",),
    "hosts": ("/api/sources", "/api/sources/lanes", "/api/sources/reach"),
    "logs": ("/api/sources/streams",),
    "timeline": ("/api/events",),
    "lanes": ("/api/events/window",),
    "tuning": ("/api/tuning", "/api/tuning/scorecard", "/api/tuning/ledger", "/api/facts"),
    "settings": ("/api/settings/model", "/api/settings/pipeline", "/api/doctor"),
}
TIMING = re.compile(r"(\w+);dur=([\d.]+)")
TIMES = 7


@dataclass
class Read:
    path: str
    status: int
    total_ms: float
    db_ms: float
    app_ms: float
    kib: float


@dataclass
class Page:
    name: str
    reads: list[Read]
    together_ms: float


async def _signed_in(client: httpx.AsyncClient) -> None:
    state = (await client.get("/api/auth/state")).json()
    answer = await client.post(
        "/api/auth/sign-in",
        json={"username": USERNAME, "password": PASSWORD, "code": pyotp.TOTP(TOTP_SECRET).at(NOW)},
        headers={"X-CSRF-Token": state["csrf"], "Origin": BASE},
    )
    answer.raise_for_status()


def _split(header: str) -> dict[str, float]:
    return {name: float(ms) for name, ms in TIMING.findall(header)}


async def _read(client: httpx.AsyncClient, path: str, forget: Callable[[], None]) -> Read:
    totals, dbs, apps = [], [], []
    status, size = 0, 0
    for _ in range(TIMES):
        forget()
        answer = await client.get(path)
        status, size = answer.status_code, len(answer.content)
        split = _split(answer.headers.get("server-timing", ""))
        totals.append(split.get("total", 0.0))
        dbs.append(split.get("db", 0.0))
        apps.append(split.get("app", 0.0))
    return Read(
        path,
        status,
        statistics.median(totals),
        statistics.median(dbs),
        statistics.median(apps),
        round(size / 1024, 1),
    )


async def measure(data: Path, *, fresh: bool = False) -> list[Page]:
    app, _ = await hub(data, scene=True, web=False)

    def forget() -> None:
        if fresh:
            app.state.answers.clear()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
        await _signed_in(client)
        pages = []
        for name, paths in PAGES.items():
            reads = [await _read(client, path, forget) for path in paths]
            together = []
            for _ in range(TIMES):
                forget()
                began = time.perf_counter()
                await asyncio.gather(*(client.get(path) for path in paths))
                together.append((time.perf_counter() - began) * 1000)
            pages.append(Page(name, reads, statistics.median(together)))
        return pages


def _print(pages: list[Page]) -> None:
    for page in pages:
        alone = sum(read.total_ms for read in page.reads)
        print(f"{page.name}: {page.together_ms:.1f} ms together ({alone:.1f} ms one by one)")
        for r in page.reads:
            print(
                f"  {r.total_ms:7.1f} ms  db {r.db_ms:6.1f}  hub {r.app_ms:6.1f}"
                f"  {r.kib:7.1f} KiB  {r.status}  {r.path}"
            )


async def run(*, as_json: bool, fresh: bool) -> None:
    with tempfile.TemporaryDirectory() as data:
        pages = await measure(Path(data), fresh=fresh)
    if as_json:
        print(json.dumps([asdict(page) for page in pages], indent=2))
    else:
        _print(pages)


async def self_test() -> None:
    ways = []
    for fresh in (False, True):
        with tempfile.TemporaryDirectory() as data:
            ways.append(await measure(Path(data), fresh=fresh))
    pages = ways[0]
    for page in [p for way in ways for p in way]:
        for read in page.reads:
            if read.status != 200:
                raise SystemExit(f"{read.path} answered {read.status}")
            if read.total_ms <= 0:
                raise SystemExit(f"{read.path} did not say where its time went")
    print(
        f"Self-test passed: {sum(len(p.reads) for p in pages)} reads on {len(pages)} pages,"
        " remembered and fresh."
    )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--json", action="store_true", help="print the figures as data")
    parser.add_argument(
        "--fresh", action="store_true", help="forget the remembered answers before each read"
    )
    parser.add_argument("--self-test", action="store_true", help="check the measurement")
    args = parser.parse_args(argv)
    asyncio.run(self_test() if args.self_test else run(as_json=args.json, fresh=args.fresh))


if __name__ == "__main__":
    main()
