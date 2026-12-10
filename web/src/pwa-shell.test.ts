import { expect, test } from "vitest";

import page from "../index.html?raw";
import manifestText from "../public/site.webmanifest?raw";
import css from "./style.css?raw";

type Manifest = Record<string, unknown> & {
  icons: { purpose?: string; sizes: string }[];
  shortcuts: { url: string }[];
};

const manifest = JSON.parse(manifestText) as Manifest;

test("the manifest gives the installed app one identity and its own window", () => {
  expect(manifest.id).toBe("/");
  expect(manifest.start_url).toBe("/");
  expect(manifest.scope).toBe("/");
  expect(manifest.display).toBe("standalone");
  // A notification opens the window already there rather than another.
  expect(manifest.launch_handler).toEqual({
    client_mode: ["navigate-existing", "auto"],
  });
  expect(manifest.icons.map((i) => i.sizes)).toEqual([
    "192x192",
    "512x512",
    "512x512",
  ]);
  expect(manifest.icons.some((i) => i.purpose === "maskable")).toBe(true);
  expect(manifest.shortcuts.map((s) => s.url)).toEqual(["/", "/issues"]);
});

// The body of the first rule or block opened by `opening`, braces matched.
function block(opening: string): string {
  const start = css.indexOf(opening);
  expect(start).toBeGreaterThanOrEqual(0);
  let depth = 0;
  for (let i = css.indexOf("{", start); i < css.length; i += 1) {
    if (css[i] === "{") depth += 1;
    if (css[i] === "}") depth -= 1;
    if (depth === 0) return css.slice(start, i + 1);
  }
  throw new Error(`${opening} is never closed`);
}

test("the page fills the screen to its edges, below a status bar of its own", () => {
  // Without viewport-fit=cover iPhone gives every safe-area inset as 0.
  expect(page).toMatch(/viewport-fit=cover/);
  // Under black-translucent iOS 27 draws a blur over the top of an installed
  // app that no element can cover (WebKit bug 301994), so the page starts
  // below the status bar instead.
  expect(page).toMatch(
    /name="apple-mobile-web-app-status-bar-style"\s+content="default"/,
  );
  expect(page).toMatch(/rel="manifest" href="\/site.webmanifest"/);
});

test("on a phone the pane is the only thing that scrolls, below the status bar", () => {
  const phone = block("@media (max-width: 820px) {");
  // A swipe that reaches the pane's end does not pass to the page behind,
  // which on iOS then keeps the next swipes too.
  expect(phone).toMatch(
    /\.page\.split > \.pane \{[^}]*overscroll-behavior: contain;/,
  );
  expect(phone).toMatch(
    /:root:has\(\.page\.split > \.pane\) \{[^}]*overflow: hidden;/,
  );
  // Laid over the whole screen, Close stays clear of the clock.
  expect(phone).toMatch(
    /\.pane > header\.top \{[^}]*padding-top: calc\(18px \+ env\(safe-area-inset-top, 0px\)\);/,
  );
});
