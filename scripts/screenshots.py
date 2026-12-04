"""Take the documentation's screenshots from a made-up hub, never a real one.

Builds a hub in a throwaway data directory from `tests/scene.py`, serves it with the built web
app and no schedule or notifier, so that nothing is read, resolved or sent while it is
photographed, and saves each page in the light and the dark theme to `docs/images/`. A second,
fresh hub gives the setup wizard. Run it with `make screenshots`, which builds the web app first.
"""

import argparse
import asyncio
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from playwright.async_api import Browser, Page, StorageState, async_playwright

from scene_hub import (
    LOCALE,
    NOW,
    PHONE,
    ROOT,
    TIMEZONE,
    WIDE,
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
    full_page: bool = False


async def _add_host(page: Page) -> None:
    await page.get_by_role("button", name="Add a host").first.click()
    await page.get_by_label("Name").first.fill("mail-1")


async def _open_first_row(page: Page) -> None:
    # The disk's story, which leads the page.
    await page.locator(".il-unit > button").first.click()
    await page.locator(".il-unit.open .il-why").first.wait_for()


SHOTS = [
    # What needs the owner, the disk on db-1, is chosen on the timeline until something else is.
    # Tall enough for its panel and Handled today under the timeline, both whole.
    Shot("overview", lambda s: "/", viewport=(1440, 1440)),
    Shot("issues", lambda s: "/issues", prepare=_open_first_row),
    Shot("issue", lambda s: f"/issues/{s.issues['disk']}"),
    # Tall enough for what changed and the routines under the services, with the sidebar whole.
    Shot("hosts", lambda s: f"/hosts/{s.sources['db-1']}", viewport=(1440, 1400)),
    Shot("hosts-add", lambda s: "/hosts", prepare=_add_host),
    # Tall enough to reach the disk's warning at 22:38 among the hour's ignored connections.
    Shot("logs", lambda s: f"/logs?stream={s.streams['db-1/postgres']}", viewport=(1440, 1240)),
    Shot("notifications", lambda s: "/settings/notifications"),
    Shot("sign-in", lambda s: "/", signed_in=False),
    Shot("issues-phone", lambda s: "/issues", viewport=PHONE),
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
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    await page.goto(base + shot.path(scene))
    await settle(page)
    if shot.prepare is not None:
        await shot.prepare(page)
        await settle(page)
    path = out / f"{shot.name}-{scheme}.png"
    await page.screenshot(path=str(path), full_page=shot.full_page, animations="disabled")
    await context.close()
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


async def main(out: Path, only: set[str]) -> None:
    with tempfile.TemporaryDirectory() as made, tempfile.TemporaryDirectory() as fresh:
        app, scene = await hub(Path(made), scene=True)
        if scene is None:
            raise SystemExit("The made-up hub was not built.")
        fresh_app, _ = await hub(Path(fresh), scene=False)
        port, fresh_port = free_port(), free_port()
        servers = [await serve(app, port), await serve(fresh_app, fresh_port)]
        # localhost, not 127.0.0.1: passkeys work only at a hostname.
        base, fresh_base = f"http://localhost:{port}", f"http://localhost:{fresh_port}"
        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                session = await sign_in(browser, base)
                for scheme in ("light", "dark"):
                    for shot in SHOTS:
                        if not only or shot.name in only:
                            await _take(browser, base, session, scene, shot, scheme, out)
                    if not only or "setup" in only:
                        await _wizard(browser, fresh_base, scheme, out)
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
