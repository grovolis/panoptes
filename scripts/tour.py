"""Record the README's short tour as a GIF, from the made-up hub, never a real one.

Serves the same throwaway hub as `screenshots.py`, walks a signed-in browser through the evening
the disk on db-1 fills (Today, the issue, its host, its logs), and saves
`docs/images/tour-light.gif` and `tour-dark.gif`. Frames are full screenshots taken as fast as
the browser gives them, each kept for as long as it was on screen, because Playwright's own video
is too soft for small text.
A drawn pointer stands in for the mouse, which a headless browser does not show. Needs ffmpeg.
Run it with `make tour`, which builds the web app first.
"""

import argparse
import asyncio
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from playwright.async_api import Browser, Page, StorageState, async_playwright

from scene_hub import LOCALE, NOW, ROOT, TIMEZONE, free_port, hub, serve, settle, sign_in, stop

SIZE = (1280, 800)
# Wide enough to read a row of the Issues table on a README, small enough to load on a phone.
WIDTH = 960
FPS = 12
FFMPEG = shutil.which("ffmpeg") or ""

# A pointer drawn on the page, following the mouse's events.
POINTER = """
(() => {
  const dot = document.createElement('div');
  dot.id = 'tour-pointer';
  Object.assign(dot.style, {
    position: 'fixed', left: '0', top: '0', width: '30px', height: '30px', zIndex: '2147483647',
    pointerEvents: 'none', transform: 'translate(-100px, -100px)',
    background: 'url("data:image/svg+xml,' + encodeURIComponent(
      '<svg xmlns=\\'http://www.w3.org/2000/svg\\' viewBox=\\'0 0 22 22\\'>' +
      '<path d=\\'M3 2l14 9-6 1.5L8 19z\\' fill=\\'#111\\' stroke=\\'#fff\\'' +
      ' stroke-width=\\'1.5\\' stroke-linejoin=\\'round\\'/></svg>') + '") no-repeat 0 0 / contain',
  });
  const place = (e) => {
    dot.style.transform = `translate(${e.clientX - 3}px, ${e.clientY - 2}px)`;
  };
  addEventListener('mousemove', place, true);
  addEventListener('mousedown', place, true);
  const attach = () => document.body.appendChild(dot);
  if (document.body) attach(); else addEventListener('DOMContentLoaded', attach);
})();
"""


class Recorder:
    """Screenshots in a loop, each with the time it was taken, until stopped."""

    def __init__(self, page: Page, out: Path) -> None:
        self.page = page
        self.out = out
        self.frames: list[tuple[Path, float]] = []
        self._running = False
        self._task: asyncio.Task[None] | None = None

    async def _loop(self) -> None:
        while self._running:
            path = self.out / f"{len(self.frames):05d}.png"
            await self.page.screenshot(path=str(path))
            self.frames.append((path, time.monotonic()))
            await asyncio.sleep(1 / FPS)

    def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def hold(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    async def finish(self) -> list[tuple[Path, float]]:
        self._running = False
        if self._task is not None:
            await self._task
        return self.frames


async def _glide(page: Page, selector: str, *, steps: int = 18) -> None:
    """Move the pointer to an element's middle, slowly enough to follow, then click it."""
    target = page.locator(selector).first
    await target.scroll_into_view_if_needed()
    box = await target.bounding_box()
    if box is None:
        raise SystemExit(f"Nothing to click at {selector}")
    await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=steps)
    await asyncio.sleep(0.35)
    await page.mouse.down()
    await page.mouse.up()


async def _tour(page: Page, base: str, rec: Recorder) -> None:
    await page.goto(base + "/")
    await settle(page)
    # Over the heading, where hovering shows nothing.
    await page.mouse.move(SIZE[0] * 0.6, 70)
    rec.start()
    # Today: one thing needs you.
    await rec.hold(2.6)
    await _glide(page, ".needs a.btn.primary")
    await settle(page)
    # The disk's issue, with what began with it and the model's assessment.
    await rec.hold(3.4)
    await _glide(page, "nav.pillnav a[href='/hosts']")
    await settle(page)
    await rec.hold(1.0)
    # Its host's database, with what it logged and its open issues.
    await _glide(page, "tr:has-text('postgres')")
    await settle(page)
    await rec.hold(2.6)
    await _glide(page, "text=Read its logs")
    await settle(page)
    # Off the chart, whose bars show a tip under the pointer, to the line that matters.
    await page.mouse.move(SIZE[0] * 0.93, SIZE[1] * 0.68, steps=14)
    # What became of each line.
    await rec.hold(3.2)


def _stitch(frames: list[tuple[Path, float]], work: Path, gif: Path, ffmpeg: str) -> None:
    listing = work / "frames.txt"
    lines = []
    # The last frame is held a little before the GIF starts again.
    ends = [at for _, at in frames[1:]] + [frames[-1][1] + 1.2]
    for (path, at), after in zip(frames, ends, strict=True):
        lines.append(f"file '{path}'\nduration {after - at:.3f}\n")
    # The concat demuxer takes the last file's duration only when it is listed once more.
    lines.append(f"file '{frames[-1][0]}'\n")
    listing.write_text("".join(lines))
    filters = (
        f"fps={FPS},scale={WIDTH}:-1:flags=lanczos,split[a][b];"
        "[a]palettegen=max_colors=128:stats_mode=diff[p];"
        "[b][p]paletteuse=dither=none:diff_mode=rectangle"
    )
    subprocess.run(  # noqa: S603  (a fixed command over files this script wrote)
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(listing),
            "-filter_complex",
            filters,
            "-loop",
            "0",
            str(gif),
        ],
        check=True,
    )


async def _record(
    browser: Browser, base: str, session: StorageState, scheme: str, out: Path
) -> None:
    context = await browser.new_context(
        viewport={"width": SIZE[0], "height": SIZE[1]},
        color_scheme=scheme,  # type: ignore[arg-type]
        locale=LOCALE,
        timezone_id=TIMEZONE,
        storage_state=session,
    )
    await context.clock.set_fixed_time(NOW)
    await context.add_init_script(POINTER)
    page = await context.new_page()
    with tempfile.TemporaryDirectory() as work:
        rec = Recorder(page, Path(work))
        await _tour(page, base, rec)
        frames = await rec.finish()
        await context.close()
        gif = out / f"tour-{scheme}.gif"
        _stitch(frames, Path(work), gif, FFMPEG)
    print(f"  {gif} ({gif.stat().st_size // 1024} KiB, {len(frames)} frames)")


async def main(out: Path, schemes: list[str]) -> None:
    with tempfile.TemporaryDirectory() as root:
        servers = []
        try:
            app, scene = await hub(Path(root), scene=True)
            if scene is None:
                raise SystemExit("The made-up hub was not built.")
            port = free_port()
            servers.append(await serve(app, port))
            base = f"http://localhost:{port}"
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                session = await sign_in(browser, base)
                for scheme in schemes:
                    await _record(browser, base, session, scheme, out)
                await browser.close()
        finally:
            await stop(servers)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "images")
    parser.add_argument("schemes", nargs="*", default=["light", "dark"])
    args = parser.parse_args()
    if not (ROOT / "web" / "dist" / "index.html").exists():
        raise SystemExit("Build the web app first: make build")
    if FFMPEG == "":
        raise SystemExit("The tour needs ffmpeg.")
    args.out.mkdir(parents=True, exist_ok=True)
    asyncio.run(main(args.out, args.schemes))
