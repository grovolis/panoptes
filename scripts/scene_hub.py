"""The made-up hub that `screenshots.py` photographs, and how it reaches it.

Built in a throwaway data directory from `tests/scene.py` and served with the built web app and
no lifespan, so that nothing is read, resolved or sent while it is photographed. The Logs page
reads each host's made-up logs from `tests/scene_logs.py`, written when asked, and Settings'
Status the scene's own checks in place of the doctor's. `mcp_costs.py` asks the same hub over
MCP, without the web app or Playwright.
"""

import asyncio
import socket
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pyotp
import uvicorn
from fastapi import FastAPI

if TYPE_CHECKING:
    # Only the browser's helpers need Playwright, which `mcp_costs.py` runs without.
    from playwright.async_api import Browser, Page, StorageState

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from panoptes.api.app import create_app  # noqa: E402
from panoptes.config import load_settings  # noqa: E402
from panoptes.crypto import SecretBox, derive_key  # noqa: E402
from panoptes.db.engine import create_engine  # noqa: E402
from panoptes.db.migrate import upgrade_to_head  # noqa: E402
from scene import PASSWORD as PASSWORD  # noqa: E402  (for the scripts that import this)
from scene import TOTP_SECRET as TOTP_SECRET  # noqa: E402  (for the scripts that import this)
from scene import USERNAME as USERNAME  # noqa: E402  (for the scripts that import this)
from scene import Day as Day  # noqa: E402  (for the scripts that import this)
from scene import Scene as Scene  # noqa: E402  (for the scripts that import this)
from scene import build_scene, scene_doctor  # noqa: E402
from scene_logs import scene_sources  # noqa: E402

SECRET_KEY = "a made-up secret key for the screenshots"  # noqa: S105  (made up)
SETUP_CODE = "SCREENSHOT"
WIDE = (1440, 960)
PHONE = (390, 844)
# A Thursday evening in December, in London, for the hub's clock and the browser's alike, so that
# every run shows the same times. It is the moment the scene's story is told at.
NOW = datetime(2026, 12, 3, 22, 47, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
LOCALE = "en-GB"
TIMEZONE = "Europe/London"

# The servers' tasks, held so that they are not collected while they run.
_TASKS: set[asyncio.Task[None]] = set()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def serve(app: FastAPI, port: int) -> uvicorn.Server:
    # No lifespan: no schedule, notifier or opened sources, so the scene stays as it was written.
    config = uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="warning")
    server = uvicorn.Server(config)
    _TASKS.add(asyncio.get_running_loop().create_task(server.serve()))
    while not server.started:  # noqa: ASYNC110  (Uvicorn offers no event to wait on)
        await asyncio.sleep(0.05)
    return server


async def hub(
    data: Path, *, scene: bool, web: bool = True, day: Day = "bad", lan_url: str | None = None
) -> tuple[FastAPI, Scene | None]:
    """The hub, over the scene told as `day` has it: the evening the disk needs the owner
    (`bad`), the same with a host out of reach (`unreachable`), or the day on which nothing
    needs them (`quiet`). With `lan_url` it offers OAuth at that address."""
    env = {
        "PANOPTES_DATA_DIR": str(data),
        "PANOPTES_DOCKER_HOST": "none",
        "PANOPTES_SECRET_KEY": SECRET_KEY,
    }
    if lan_url:
        env["PANOPTES_LAN_URL"] = lan_url
    if web:
        env["PANOPTES_WEB_DIR"] = str(ROOT / "web" / "dist")
    settings = load_settings(env)
    key = derive_key(SECRET_KEY)
    upgrade_to_head(settings.database_path, key)
    engine = create_engine(settings.database_path)
    box = SecretBox(key)
    built = await build_scene(engine, box, NOW_MS, day=day) if scene else None
    app = create_app(
        settings,
        engine,
        box=box,
        clock=lambda: NOW_MS,
        setup_code=None if scene else SETUP_CODE,
        # Each made-up host's logs, for the Logs page; nothing reads them but a request.
        sources={} if built is None else scene_sources(built, NOW_MS),
    )
    if built is not None:
        # The scene's own checks: the real ones would be of this throwaway directory, and the
        # Status page would differ from run to run.
        app.state.doctor = scene_doctor(built)
    return app, built


async def sign_in(browser: Browser, base: str) -> StorageState:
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


async def settle(page: Page) -> None:
    await page.wait_for_load_state("networkidle")
    # Fonts, and the lanes' and strips' first paint.
    await page.evaluate("document.fonts.ready")
    await page.wait_for_timeout(400)


async def stop(servers: list[uvicorn.Server]) -> None:
    for server in servers:
        server.should_exit = True
    await asyncio.sleep(0.2)
