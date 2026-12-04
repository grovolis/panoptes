"""Compare the redesign's reference pages with the app's pages over the made-up hub.

For each screen, size and theme, photographs the reference in `docs/specs/2026-12-04-web-redesign/`
and the matching page of a hub built from `tests/scene.py`, both the same way, and writes the two,
a picture of the pixels that differ and all three side by side, with `report.json` and a summary.
Run it with `make compare`, which builds the web app first. `--self-test` checks the comparison.
"""

import argparse
import asyncio
import base64
import json
import sys
import tempfile
from pathlib import Path

from playwright.async_api import Browser, Page, StorageState, async_playwright

from compare_core import (
    NAMES,
    PAD,
    SCALE,
    SCREENS,
    SIZES,
    THEMES,
    TOLERANCE,
    Pair,
    Result,
    padded_size,
    pairs,
    png_size,
    reference_url,
    report,
    summary,
)
from scene_hub import (
    LOCALE,
    NOW,
    ROOT,
    TIMEZONE,
    free_port,
    hub,
    serve,
    settle,
    sign_in,
    stop,
)

DIFF_JS = Path(__file__).resolve().parent / "compare_diff.js"
# Both sides alike: no motion to catch halfway, and no caret to blink.
STILL = """
*, *::before, *::after {
  animation: none !important;
  transition: none !important;
  caret-color: transparent !important;
  scroll-behavior: auto !important;
}
"""


async def _capture(
    browser: Browser,
    url: str,
    pair: Pair,
    *,
    storage: StorageState | None = None,
    pause: bool = False,
) -> tuple[bytes, list[str]]:
    width, height = pair.viewport
    context = await browser.new_context(
        viewport={"width": width, "height": height},
        device_scale_factor=SCALE,
        color_scheme=pair.theme,  # type: ignore[arg-type]
        locale=LOCALE,
        timezone_id=TIMEZONE,
        storage_state=storage,
    )
    if pause:
        # The reference's countdown ticks on its own timer, whatever the date says, so its timers
        # are stopped at the scene's moment rather than only its date fixed.
        await context.clock.install(time=NOW)
        await context.clock.pause_at(NOW)
    else:
        # As the documentation's screenshots: the app's own timers run, its date stands still.
        await context.clock.set_fixed_time(NOW)
    page = await context.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    await page.goto(url)
    await page.add_style_tag(content=STILL)
    await settle(page)
    picture = await page.screenshot(full_page=True, animations="disabled", caret="hide")
    await context.close()
    return picture, errors


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


async def _bench(browser: Browser) -> Page:
    """A blank page that holds the comparison, apart from the pages being compared."""
    page = await (await browser.new_context()).new_page()
    await page.add_script_tag(content=DIFF_JS.read_text(encoding="utf-8"))
    return page


async def _compare(bench: Page, reference: bytes, app: bytes) -> tuple[int, int, int, bytes]:
    width, height = padded_size(png_size(reference), png_size(app))
    answer = await bench.evaluate(
        "([r, a, w, h, t]) => panoptesCompare.compare(r, a, w, h, t)",
        [_b64(reference), _b64(app), width, height, TOLERANCE],
    )
    return width, height, int(answer["differing"]), base64.b64decode(answer["diff"])


async def _compose(bench: Page, labels: list[tuple[str, str]]) -> bytes:
    side = await bench.evaluate(
        "([l, p, s]) => panoptesCompare.compose(l, p, s)", [labels, list(PAD), SCALE]
    )
    return base64.b64decode(side)


def _warn(side: str, pair: Pair, errors: list[str]) -> None:
    for error in errors:
        print(f"  warning: {pair.stem} ({side}) logged: {error}", file=sys.stderr)


async def run(out: Path, chosen: list[Pair]) -> list[Result]:
    results: list[Result] = []
    with tempfile.TemporaryDirectory() as made:
        app, scene = await hub(Path(made), scene=True)
        if scene is None:
            raise SystemExit("The made-up hub was not built.")
        port = free_port()
        servers = [await serve(app, port)]
        # localhost, not 127.0.0.1, as the screenshots: passkeys work only at a hostname.
        base = f"http://localhost:{port}"
        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                storage = await sign_in(browser, base)
                bench = await _bench(browser)
                for pair in chosen:
                    ref_url = reference_url(ROOT, pair.screen)
                    path = pair.screen.app(scene.streams)
                    ref, ref_errors = await _capture(browser, ref_url, pair, pause=True)
                    got, app_errors = await _capture(browser, base + path, pair, storage=storage)
                    _warn("reference", pair, ref_errors)
                    _warn("app", pair, app_errors)
                    width, height, differing, diff = await _compare(bench, ref, got)
                    result = Result(
                        pair.screen.name, pair.size, pair.theme, width, height, differing
                    )
                    query = ref_url.partition("?")[2]
                    side = await _compose(
                        bench,
                        [
                            ("Reference", pair.screen.reference + (f"?{query}" if query else "")),
                            ("App", path),
                            (
                                "Diff",
                                f"{differing:,} of {result.total:,} pixels, {result.share:.2f} %",
                            ),
                        ],
                    )
                    for kind, data in (
                        ("reference", ref),
                        ("app", got),
                        ("diff", diff),
                        ("side", side),
                    ):
                        (out / f"{pair.stem}-{kind}.png").write_bytes(data)
                    print(f"  {out / pair.stem}-side.png")
                    results.append(result)
                await browser.close()
        finally:
            await stop(servers)
    return results


async def self_test() -> None:
    """Fails unless identical pictures score 0 and known differences score what they should."""
    failures: list[str] = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        bench = await _bench(browser)
        cases = await bench.evaluate(
            """(t) => {
              const { diff, picture, paint } = panoptesCompare;
              const white = () => picture(200, 100, [255, 255, 255]);
              const changed = paint(white(), 5, 5, 10, 20, [0, 0, 0]);
              paint(changed, 100, 50, 1, 1, [255 - t, 255, 255]);
              paint(changed, 150, 50, 1, 1, [255 - t - 1, 255, 255]);
              return {
                same: diff(white(), white(), 200, 100, t).differing,
                changed: diff(white(), changed, 200, 100, t).differing,
                taller: diff(white(), picture(200, 130, [255, 255, 255]), 200, 130, t).differing,
              };
            }""",
            TOLERANCE,
        )
        expected = {"same": 0, "changed": 10 * 20 + 1, "taller": 200 * 30}
        for name, count in expected.items():
            if cases[name] != count:
                failures.append(f"{name}: {cases[name]} differing pixels, expected {count}")
        # The same reference photographed twice must match itself to the pixel.
        pair = pairs(only=["overview"], sizes=["wide"], themes=["dark"])[0]
        url = reference_url(ROOT, SCREENS[0])
        first, _ = await _capture(browser, url, pair, pause=True)
        second, _ = await _capture(browser, url, pair, pause=True)
        for name, other in (("itself", first), ("a second photograph", second)):
            _, _, differing, _ = await _compare(bench, first, other)
            if differing:
                failures.append(f"overview against {name}: {differing} differing pixels")
        await browser.close()
    if failures:
        raise SystemExit("Self-test failed:\n  " + "\n  ".join(failures))
    print("Self-test passed: identical pictures differ by 0 pixels, known changes as expected.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / ".compare")
    parser.add_argument("--only", action="append", choices=NAMES, default=[], help="a screen")
    parser.add_argument("--size", action="append", choices=tuple(SIZES), default=[])
    parser.add_argument("--theme", action="append", choices=THEMES, default=[])
    parser.add_argument("--self-test", action="store_true", help="check the comparison itself")
    args = parser.parse_args()
    if args.self_test:
        asyncio.run(self_test())
        return
    if not (ROOT / "web" / "dist" / "index.html").exists():
        raise SystemExit("Build the web app first: make build")
    chosen = pairs(args.only, args.size, args.theme)
    args.out.mkdir(parents=True, exist_ok=True)
    results = asyncio.run(run(args.out, chosen))
    (args.out / "report.json").write_text(
        json.dumps(report(results), indent=2) + "\n", encoding="utf-8"
    )
    print(f"\nTolerance {TOLERANCE} of 255 on each channel; pictures at scale {SCALE}.\n")
    print(summary(results))
    print(f"\n  {args.out / 'report.json'}")


if __name__ == "__main__":
    main()
