"""Take the documentation's screenshots from a made-up hub, never a real one.

Builds a hub in a throwaway data directory from `tests/scene.py`, serves it with the built web
app and no schedule or notifier, so that nothing is read, resolved or sent while it is
photographed, and saves each page in the light and the dark theme to `docs/images/`. A second,
fresh hub gives the setup wizard. Run it with `make screenshots`, which builds the web app first.
"""

import argparse
import asyncio
import socket
import sys
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pyotp
import uvicorn
from fastapi import FastAPI
from playwright.async_api import Browser, Page, StorageState, async_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from panoptes.api.app import create_app  # noqa: E402
from panoptes.config import load_settings  # noqa: E402
from panoptes.crypto import SecretBox, derive_key  # noqa: E402
from panoptes.db.engine import create_engine  # noqa: E402
from panoptes.db.migrate import upgrade_to_head  # noqa: E402
from scene import PASSWORD, TOTP_SECRET, USERNAME, Scene, build_scene  # noqa: E402

SECRET_KEY = "a made-up secret key for the screenshots"  # noqa: S105  (made up)
SETUP_CODE = "SCREENSHOT"
WIDE = (1440, 960)
PHONE = (390, 844)
# A Thursday evening in December, in London, for the hub's clock and the browser's alike, so that
# every run shows the same times. It is the moment the scene's story is told at.
NOW = datetime(2026, 12, 3, 22, 47, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)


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
    await page.get_by_role("button", name="Add a Docker host").click()
    await page.get_by_label("Name").first.fill("mail-1")


async def _open_first_row(page: Page) -> None:
    await page.locator(".lrow-words", has_text="Disk nearly full").click()
    await page.get_by_text("Next step").first.wait_for()


SHOTS = [
    Shot("overview", lambda s: "/"),
    Shot("issues", lambda s: "/issues", prepare=_open_first_row),
    Shot("issue", lambda s: f"/issues/{s.issues['disk']}"),
    Shot("hosts", lambda s: "/hosts", prepare=_add_host),
    Shot("notifications", lambda s: "/settings/notifications"),
    Shot("sign-in", lambda s: "/", signed_in=False),
    Shot("issues-phone", lambda s: "/issues", viewport=PHONE),
]


# The servers' tasks, held so that they are not collected while they run.
_TASKS: set[asyncio.Task[None]] = set()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _serve(app: FastAPI, port: int) -> uvicorn.Server:
    # No lifespan: no schedule, notifier or sources, so the scene stays as it was written.
    config = uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="warning")
    server = uvicorn.Server(config)
    _TASKS.add(asyncio.get_running_loop().create_task(server.serve()))
    while not server.started:  # noqa: ASYNC110  (Uvicorn offers no event to wait on)
        await asyncio.sleep(0.05)
    return server


async def _hub(data: Path, *, scene: bool) -> tuple[FastAPI, Scene | None]:
    settings = load_settings(
        {
            "PANOPTES_DATA_DIR": str(data),
            "PANOPTES_DOCKER_HOST": "none",
            "PANOPTES_SECRET_KEY": SECRET_KEY,
            "PANOPTES_WEB_DIR": str(ROOT / "web" / "dist"),
        }
    )
    key = derive_key(SECRET_KEY)
    upgrade_to_head(settings.database_path, key)
    engine = create_engine(settings.database_path)
    box = SecretBox(key)
    built = await build_scene(engine, box, NOW_MS) if scene else None
    app = create_app(
        settings,
        engine,
        box=box,
        clock=lambda: NOW_MS,
        setup_code=None if scene else SETUP_CODE,
        sources={},
    )
    return app, built


async def _session(browser: Browser, base: str) -> StorageState:
    """Signed in once: an authenticator's code is taken once, so every page shares the cookie."""
    context = await browser.new_context()
    state = await (await context.request.get(f"{base}/api/auth/state")).json()
    answer = await context.request.post(
        f"{base}/api/auth/sign-in",
        data={"username": USERNAME, "password": PASSWORD, "code": pyotp.TOTP(TOTP_SECRET).at(NOW)},
        headers={"X-CSRF-Token": state["csrf"], "Origin": base},
    )
    if not answer.ok:
        raise SystemExit(f"Could not sign in to the made-up hub: {answer.status}")
    stored = await context.storage_state()
    await context.close()
    return stored


async def _settle(page: Page) -> None:
    await page.wait_for_load_state("networkidle")
    # Fonts, and the lanes' and strips' first paint.
    await page.evaluate("document.fonts.ready")
    await page.wait_for_timeout(400)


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
        locale="en-GB",
        timezone_id="Europe/London",
        storage_state=session if shot.signed_in else None,
    )
    await context.clock.set_fixed_time(NOW)
    page = await context.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    await page.goto(base + shot.path(scene))
    await _settle(page)
    if shot.prepare is not None:
        await shot.prepare(page)
        await _settle(page)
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
        locale="en-GB",
        timezone_id="Europe/London",
    )
    await context.clock.set_fixed_time(NOW)
    page = await context.new_page()
    await page.goto(base + "/")
    await _settle(page)
    path = out / f"setup-{scheme}.png"
    await page.screenshot(path=str(path), animations="disabled")
    await context.close()
    print(f"  {path}")


async def main(out: Path, only: set[str]) -> None:
    with tempfile.TemporaryDirectory() as made, tempfile.TemporaryDirectory() as fresh:
        app, scene = await _hub(Path(made), scene=True)
        if scene is None:
            raise SystemExit("The made-up hub was not built.")
        fresh_app, _ = await _hub(Path(fresh), scene=False)
        port, fresh_port = _free_port(), _free_port()
        servers = [await _serve(app, port), await _serve(fresh_app, fresh_port)]
        # localhost, not 127.0.0.1: passkeys work only at a hostname.
        base, fresh_base = f"http://localhost:{port}", f"http://localhost:{fresh_port}"
        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                session = await _session(browser, base)
                for scheme in ("light", "dark"):
                    for shot in SHOTS:
                        if not only or shot.name in only:
                            await _take(browser, base, session, scene, shot, scheme, out)
                    if not only or "setup" in only:
                        await _wizard(browser, fresh_base, scheme, out)
                await browser.close()
        finally:
            for server in servers:
                server.should_exit = True
            await asyncio.sleep(0.2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "images")
    parser.add_argument("only", nargs="*", help="the shots to take, by name; all when none")
    args = parser.parse_args()
    if not (ROOT / "web" / "dist" / "index.html").exists():
        raise SystemExit("Build the web app first: make build")
    args.out.mkdir(parents=True, exist_ok=True)
    asyncio.run(main(args.out, set(args.only)))
