"""Take the documentation's screenshots from a made-up hub, never a real one.

Builds a hub in a throwaway data directory from `tests/scene.py`, serves it with the built web
app and no schedule or notifier, so that nothing is read, resolved or sent while it is
photographed, and saves each page in the light and the dark theme to `docs/images/`. A second
hub is the same one on a quiet day, and a third, fresh one gives the setup wizard. Run it with
`make screenshots`, which builds the web app first.
"""

import argparse
import asyncio
import re
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import uvicorn
from playwright.async_api import Browser, Page, StorageState, async_playwright

from scene_hub import (
    LOCALE,
    NOW,
    PHONE,
    ROOT,
    TIMEZONE,
    WIDE,
    Day,
    Scene,
    free_port,
    hub,
    serve,
    settle,
    sign_in,
    stop,
)


@dataclass(frozen=True)
class Shot:
    name: str
    path: Callable[[Scene], str]
    viewport: tuple[int, int] = WIDE
    signed_in: bool = True
    # Done on the page before the picture: a click, a wait for something to show.
    prepare: Callable[[Page], Awaitable[None]] | None = None
    # The day the made-up hub is on: the evening the disk needs the owner, or a quiet one.
    day: Day = "bad"


async def _add_host(page: Page) -> None:
    await page.get_by_role("button", name="Add a host").first.click()
    await page.get_by_label("Name").first.fill("mail-1")


async def _open_db(page: Page) -> None:
    await page.get_by_role("button", name="db-1").first.click()


_ALONE = re.compile(r"/api/issues/\d+/group$")
_FAILED_LOAD = "Failed to load resource: the server responded with a status of 404 (Not Found)"

SHOTS = [
    # The evening the disk on db-1 needs the owner, down to what changed since the last look.
    Shot("today", lambda s: "/", viewport=(1440, 1540)),
    # A quiet day: nothing needs the owner, and what was handled without them.
    Shot("today-quiet", lambda s: "/", viewport=(1440, 1100), day="quiet"),
    # The disk's pane beside the list it was chosen in.
    Shot("issues", lambda s: f"/issues/{s.issues['disk']}"),
    # Everything watched, with the pane of postgres on db-1.
    Shot(
        "hosts",
        lambda s: f"/hosts/{s.sources['db-1']}/services/{s.streams['db-1/postgres']}",
        viewport=(1440, 1100),
    ),
    Shot("hosts-add", lambda s: "/hosts", prepare=_add_host),
    # Tall enough to reach the disk's warning at 22:38 among the hour's ignored connections.
    Shot("logs", lambda s: f"/logs?stream={s.streams['db-1/postgres']}", viewport=(1440, 1240)),
    # The evening as the timeline lists it, newest first.
    Shot("timeline", lambda s: "/timeline", viewport=(1440, 1100)),
    # The same evening on one clock, db-1 opened to its services and its disk chosen.
    Shot(
        "timeline-lanes",
        lambda s: "/timeline?view=lanes",
        viewport=(1440, 1100),
        prepare=_open_db,
    ),
    Shot("tuning", lambda s: "/tuning", viewport=(1440, 1100)),
    Shot("status", lambda s: "/settings", viewport=(1440, 1100)),
    Shot("notifications", lambda s: "/settings/notifications"),
    Shot("sign-in", lambda s: "/", signed_in=False),
    Shot("today-phone", lambda s: "/", viewport=PHONE),
    Shot("issue-phone", lambda s: f"/issues/{s.issues['disk']}", viewport=PHONE),
    # The rest of the tour the website shows a visitor on a phone.
    Shot("hosts-phone", lambda s: "/hosts", viewport=PHONE),
    Shot("logs-phone", lambda s: f"/logs?stream={s.streams['db-1/postgres']}", viewport=PHONE),
    Shot("tuning-phone", lambda s: "/tuning", viewport=PHONE),
    Shot("timeline-phone", lambda s: "/timeline", viewport=PHONE),
    Shot("timeline-lanes-phone", lambda s: "/timeline?view=lanes", viewport=PHONE),
]


async def _take(
    browser: Browser,
    base: str,
    session: StorageState,
    scene: Scene,
    shot: Shot,
    scheme: str,
    out: Path,
) -> None:
    context = await browser.new_context(
        viewport={"width": shot.viewport[0], "height": shot.viewport[1]},
        device_scale_factor=2,
        color_scheme=scheme,  # type: ignore[arg-type]
        locale=LOCALE,
        timezone_id=TIMEZONE,
        storage_state=session if shot.signed_in else None,
    )
    await context.clock.set_fixed_time(NOW)
    page = await context.new_page()
    errors: list[str] = []
    # An issue alone in its topic answers its group's read with 404, which the pane takes as no
    # group; the browser logs any failed load as an error, so those are told apart by their
    # address and every other failure still stops the run.
    failed: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("response", lambda r: failed.append(r.url) if r.status >= 400 else None)
    await page.goto(base + shot.path(scene))
    await settle(page)
    if shot.prepare is not None:
        await shot.prepare(page)
        await settle(page)
    path = out / f"{shot.name}-{scheme}.png"
    await page.screenshot(path=str(path), animations="disabled")
    await context.close()
    for _ in [url for url in failed if _ALONE.search(url)]:
        if _FAILED_LOAD in errors:
            errors.remove(_FAILED_LOAD)
    if errors:
        raise SystemExit(f"{shot.name} ({scheme}) logged errors: {errors}")
    print(f"  {path}")


async def _wizard(browser: Browser, base: str, scheme: str, out: Path) -> None:
    context = await browser.new_context(
        viewport={"width": WIDE[0], "height": WIDE[1]},
        device_scale_factor=2,
        color_scheme=scheme,  # type: ignore[arg-type]
        locale=LOCALE,
        timezone_id=TIMEZONE,
    )
    await context.clock.set_fixed_time(NOW)
    page = await context.new_page()
    await page.goto(base + "/")
    await settle(page)
    path = out / f"setup-{scheme}.png"
    await page.screenshot(path=str(path), animations="disabled")
    await context.close()
    print(f"  {path}")


@dataclass(frozen=True)
class Served:
    base: str
    scene: Scene
    session: StorageState


async def main(out: Path, only: set[str]) -> None:
    days: list[Day] = sorted({shot.day for shot in SHOTS if not only or shot.name in only})
    with tempfile.TemporaryDirectory() as root:
        servers: list[uvicorn.Server] = []
        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                served: dict[str, Served] = {}
                for day in days:
                    (Path(root) / day).mkdir()
                    app, scene = await hub(Path(root) / day, scene=True, day=day)
                    if scene is None:
                        raise SystemExit("The made-up hub was not built.")
                    port = free_port()
                    servers.append(await serve(app, port))
                    # localhost, not 127.0.0.1: passkeys work only at a hostname.
                    base = f"http://localhost:{port}"
                    served[day] = Served(base, scene, await sign_in(browser, base))
                (Path(root) / "fresh").mkdir()
                fresh_app, _ = await hub(Path(root) / "fresh", scene=False)
                fresh_port = free_port()
                servers.append(await serve(fresh_app, fresh_port))
                for scheme in ("light", "dark"):
                    for shot in SHOTS:
                        if not only or shot.name in only:
                            at = served[shot.day]
                            await _take(browser, at.base, at.session, at.scene, shot, scheme, out)
                    if not only or "setup" in only:
                        await _wizard(browser, f"http://localhost:{fresh_port}", scheme, out)
                await browser.close()
        finally:
            await stop(servers)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "images")
    parser.add_argument("only", nargs="*", help="the shots to take, by name; all when none")
    args = parser.parse_args()
    if not (ROOT / "web" / "dist" / "index.html").exists():
        raise SystemExit("Build the web app first: make build")
    args.out.mkdir(parents=True, exist_ok=True)
    asyncio.run(main(args.out, set(args.only)))
