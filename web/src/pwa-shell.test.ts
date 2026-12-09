import { expect, test } from "vitest";

import page from "../index.html?raw";
import manifestText from "../public/site.webmanifest?raw";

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

test("the page fills the screen to its edges, under the status bar", () => {
  // Without viewport-fit=cover iPhone gives every safe-area inset as 0.
  expect(page).toMatch(/viewport-fit=cover/);
  expect(page).toMatch(
    /name="apple-mobile-web-app-status-bar-style"\s+content="black-translucent"/,
  );
  expect(page).toMatch(/rel="manifest" href="\/site.webmanifest"/);
});
