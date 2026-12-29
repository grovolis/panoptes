"""Build the static demo: the web app over answers recorded from the made-up hub.

Serves the same throwaway hub as `screenshots.py`, signs a browser in and walks every page it can
reach by its links, from Today down to each issue, host, service and stream, keeping the answer
to every read the web app makes. It then copies `web/dist` to the output, without the service
worker or the compressed copies, and puts `demo_shim.js` in front of the app, which answers those
reads in the browser, refuses every change and sets the clock to the scene's evening. The result
is a directory of static files that needs no hub and holds nothing but made-up data, which any
static host can serve; a path it does not know must be answered with `index.html`.
Run it with `make demo`, which builds the web app first.
"""

import argparse
import asyncio
import json
import re
import shutil
import tempfile
from collections.abc import Iterable
from itertools import product
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from playwright.async_api import BrowserContext, Page, Response, async_playwright

from scene_hub import (
    LOCALE,
    NOW,
    NOW_MS,
    ROOT,
    TIMEZONE,
    WIDE,
    free_port,
    hub,
    serve,
    settle,
    sign_in,
    stop,
)

HOME = "https://github.com/grovolis/panoptes"
# Where a walk stops, so that it ends in minutes. It does stop there, with pages left: those are
# mostly the same issues under other tabs and filters, and the walk says how many.
MOST_PAGES = 700
# Pages walked side by side: nearly all of a page's time is waiting for it to fall quiet.
AT_ONCE = 8
# Reads that are someone's own and would mean nothing in a shared demo.
SKIPPED_READS = ("/api/auth/passkeys", "/api/access/")
# An issue's own read, beside which are recorded the reads the app makes only once a button is
# pressed, which a walk by links never does: the ways it can be watched, and what suggests more
# to it before it is ignored.
_ISSUE = re.compile(r"/api/issues/\d+")
_PRESSED = ("watch", "evidence")
# What Timeline's buttons choose, which no link leads to; each choice is in the page's address.
_RANGES = ("", "7d", "30d", "all")
_KINDS = ("", "issues", "changes", "alerts")
# Pages whose links are followed but which are not worth recording a second time.
NOT_FOLLOWED = ("/api/", "/sw.js", "/oauth/", "/.well-known/", "/mcp")
# For a static host that reads a `_headers` file (Cloudflare Pages, Netlify). Scripts come only
# from the demo's own files; the shim draws its badge with a style element of its own.
POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "connect-src 'self'",
        "font-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    ]
)
HEADERS = f"""/*
  Content-Security-Policy: {POLICY}
  X-Content-Type-Options: nosniff
  Referrer-Policy: no-referrer
  Permissions-Policy: camera=(), microphone=(), geolocation=()
  X-Robots-Tag: noindex
/demo/answers.json
  Cache-Control: no-cache
"""


def _key(url: str) -> str:
    parts = urlsplit(url)
    return parts.path + (f"?{parts.query}" if parts.query else "")


async def _links(page: Page) -> list[str]:
    hrefs: list[str] = await page.eval_on_selector_all(
        "a[href^='/']", "links => links.map(a => a.getAttribute('href'))"
    )
    return [h.split("#")[0] for h in hrefs if h and not h.startswith(NOT_FOLLOWED)]


async def _press(
    context: BrowserContext,
    base: str,
    out: dict[str, dict[str, object]],
    failed: set[tuple[str, int]],
) -> None:
    for key in sorted(k for k in out if _ISSUE.fullmatch(k)):
        for read in _PRESSED:
            answer = await context.request.get(f"{base}{key}/{read}")
            if answer.status >= 500:
                failed.add((f"{key}/{read}", answer.status))
            if answer.ok:
                out[f"{key}/{read}"] = {
                    "status": answer.status,
                    "type": answer.headers.get("content-type", "application/json"),
                    "body": await answer.text(),
                }


def _timelines(hosts: Iterable[int]) -> list[str]:
    paths = []
    for host, kind, span in product(("", *map(str, hosts)), _KINDS, _RANGES):
        chosen = {"range": span, "kind": kind, "host": host}
        query = urlencode({name: value for name, value in chosen.items() if value})
        paths.append(f"/timeline?{query}" if query else "/timeline")
    return paths


async def _crawl(base: str, hosts: Iterable[int], out: dict[str, dict[str, object]]) -> int:
    failed: set[tuple[str, int]] = set()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        session = await sign_in(browser, base)
        context = await browser.new_context(
            viewport={"width": WIDE[0], "height": WIDE[1]},
            locale=LOCALE,
            timezone_id=TIMEZONE,
            storage_state=session,
        )
        await context.clock.set_fixed_time(NOW)
        pending: list[asyncio.Task[None]] = []

        async def keep(response: Response) -> None:
            request = response.request
            key = _key(response.url)
            if request.method != "GET" or not key.startswith("/api/"):
                return
            if key.startswith(SKIPPED_READS):
                return
            # Left out, since the demo would answer it with the fault every time.
            if response.status >= 500:
                failed.add((key, response.status))
                return
            try:
                body = await response.text()
            except Exception:  # a read the page abandoned has no body
                return
            out[key] = {
                "status": response.status,
                "type": response.headers.get("content-type", "application/json"),
                "body": body,
            }

        context.on("response", lambda r: pending.append(asyncio.ensure_future(keep(r))))

        async def walk(page: Page, path: str) -> list[str]:
            await page.goto(base + path)
            try:
                await asyncio.wait_for(settle(page), timeout=8)
            except TimeoutError:
                print(f"  {path}: still busy after 8 s, kept what it read")
            return await _links(page)

        pages = [await context.new_page() for _ in range(AT_ONCE)]
        walked = 0
        queue = [
            "/",
            "/issues",
            *_timelines(hosts),
            "/hosts",
            "/logs",
            "/tuning",
            "/digests",
            "/settings",
        ]
        queued = set(queue)
        while queue and walked < MOST_PAGES:
            batch = queue[: min(AT_ONCE, MOST_PAGES - walked)]
            del queue[: len(batch)]
            # In the queue's order whichever page is done first, so that every run walks the same.
            found = await asyncio.gather(
                *(walk(p, path) for p, path in zip(pages, batch, strict=False))
            )
            walked += len(batch)
            if walked % (AT_ONCE * 10) == 0:
                print(f"  {walked} pages, {len(queue)} waiting, {len(out)} reads", flush=True)
            for link in (link for links in found for link in links):
                if link not in queued:
                    queued.add(link)
                    queue.append(link)
        if queue:
            print(f"  stopped at {MOST_PAGES} pages, {len(queue)} not walked")
        await asyncio.gather(*pending)
        await _press(context, base, out, failed)
        await context.close()
        await browser.close()
        for key, status in sorted(failed):
            print(f"  not kept, the hub failed: {key} answered {status}")
        return walked


def _assemble(web: Path, out: Path, answers: dict[str, dict[str, object]]) -> None:
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(web, out, ignore=shutil.ignore_patterns("*.br", "*.gz", "sw.js", "sw.js.map"))
    (out / "demo").mkdir()
    (out / "demo" / "answers.json").write_text(json.dumps(answers, sort_keys=True))
    config = json.dumps({"now": NOW_MS, "answers": "/demo/answers.json", "home": HOME})
    shim = (ROOT / "scripts" / "demo_shim.js").read_text()
    # In the shim's own file, so that the page runs no script of its own and the policy below
    # can refuse every inline one.
    (out / "demo" / "shim.js").write_text(f"window.__PANOPTES_DEMO__ = {config};\n{shim}")
    (out / "_headers").write_text(HEADERS)
    index = out / "index.html"
    html = index.read_text()
    head = "<head>"
    if head not in html:
        raise SystemExit("index.html has no <head> to put the demo's shim in.")
    # Before every other script, so that the app's first read is already answered here.
    tags = (
        '<head>\n    <script src="/demo/shim.js"></script>\n'
        '    <meta name="robots" content="noindex">'
    )
    index.write_text(html.replace(head, tags, 1))


async def main(out: Path, again: bool) -> None:
    answers: dict[str, dict[str, object]] = {}
    recorded = out / "demo" / "answers.json"
    if again:
        if not recorded.exists():
            raise SystemExit(f"Nothing recorded at {recorded} to build again from.")
        answers = json.loads(recorded.read_text())
        _assemble(ROOT / "web" / "dist", out, answers)
        print(f"  {out}: built again from {len(answers)} recorded reads")
        return
    with tempfile.TemporaryDirectory() as root:
        servers = []
        try:
            app, scene = await hub(Path(root), scene=True)
            if scene is None:
                raise SystemExit("The made-up hub was not built.")
            port = free_port()
            servers.append(await serve(app, port))
            pages = await _crawl(f"http://localhost:{port}", scene.sources.values(), answers)
        finally:
            await stop(servers)
    _assemble(ROOT / "web" / "dist", out, answers)
    size = (out / "demo" / "answers.json").stat().st_size // 1024
    print(f"  {out}: {pages} pages walked, {len(answers)} reads kept ({size} KiB)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / "demo")
    parser.add_argument(
        "--again", action="store_true", help="build from the reads last recorded, without a crawl"
    )
    args = parser.parse_args()
    if not (ROOT / "web" / "dist" / "index.html").exists():
        raise SystemExit("Build the web app first: make build")
    asyncio.run(main(args.out, args.again))
