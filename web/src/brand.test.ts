import { expect, test } from "vitest";

import html from "../index.html?raw";
import attentionIcon from "../public/favicon-attention.svg?raw";
import icon from "../public/favicon.svg?raw";
import manifestText from "../public/site.webmanifest?raw";

const FILES = [
  "favicon.ico",
  "favicon.svg",
  "favicon-attention.svg",
  "favicon-attention.ico",
  "apple-touch-icon.png",
  "icon-192.png",
  "icon-512.png",
  "icon-maskable-512.png",
  "site.webmanifest",
];

const published = Object.keys(
  import.meta.glob("../public/*", { query: "?url", eager: true }),
).map((path) => path.replace("../public/", ""));

test.each(FILES)("%s is served from the site's root", (name) => {
  expect(published).toContain(name);
});

test("the page links its icons, apple icon and manifest, in that order", () => {
  const links = [
    '<link rel="icon" href="/favicon.ico" sizes="48x48" />',
    '<link rel="icon" href="/favicon.svg" type="image/svg+xml" />',
    '<link rel="apple-touch-icon" href="/apple-touch-icon.png" />',
    '<link rel="manifest" href="/site.webmanifest" />',
  ];
  const squashed = html.replace(/\s+/g, " ");
  const at = links.map((link) => squashed.indexOf(link));
  expect(at).not.toContain(-1);
  expect([...at].sort((a, b) => a - b)).toEqual(at);
  expect(html).not.toContain('href="data:,"');
});

test("the manifest names only icons that are served", () => {
  const manifest = JSON.parse(manifestText) as { icons: { src: string }[] };
  expect(manifest.icons.length).toBeGreaterThan(0);
  for (const { src } of manifest.icons) {
    expect(published).toContain(src.replace(/^\//, ""));
  }
});

test.each([
  ["favicon.svg", icon],
  ["favicon-attention.svg", attentionIcon],
])("%s names no address but the SVG namespace", (_name, svg) => {
  const urls = svg.match(/https?:\/\/[^"')\s]+/g) ?? [];
  expect(urls.filter((url) => url !== "http://www.w3.org/2000/svg")).toEqual(
    [],
  );
});
