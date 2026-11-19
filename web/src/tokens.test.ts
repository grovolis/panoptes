import { describe, expect, test } from "vitest";

import html from "../index.html?raw";
import licence from "../public/fonts/OFL.txt?raw";
import font from "../public/fonts/archivo.woff2?inline";
import css from "./style.css?raw";
import { DELETED_CLASSES } from "./test-helpers";

const TOKENS = {
  page: ["#ffffff", "#0e131c"],
  wash: ["#f5f7fb", "#151b27"],
  ink: ["#111b2e", "#e9edf5"],
  ink2: ["#56617a", "#98a3b8"],
  rule: ["#e3e7ef", "#222a39"],
  rule2: ["#c9d0de", "#36405a"],
  edge: ["#8a93a8", "#5f6b85"],
  blue: ["#1552e0", "#7ea6ff"],
  amber: ["#955200", "#f3b455"],
  "amber-mark": ["#c47a00", "#e8a23a"],
  "amber-dim": ["#f1d3a2", "#6f5222"],
  red: ["#b93026", "#ff8278"],
  cell: ["#eef1f7", "#19202e"],
  cell2: ["#d3dbec", "#2a3550"],
  cell3: ["#a7b4d1", "#46557f"],
  band: ["#d9e1f1", "#263249"],
};

const OLD = [
  "bg",
  "panel",
  "border",
  "strong",
  "muted",
  "neu",
  "neu-bg",
  "accent",
  "accent-bg",
  "on-accent",
  "code-bg",
  "att",
  "att-bg",
  "att-bar",
  "ser",
  "ser-bg",
  "ok",
  "ok-bg",
  "bar",
];

// The body of the first block that opens with this selector, braces balanced.
function block(text: string, opening: RegExp): string {
  const found = opening.exec(text);
  if (found === null) return "";
  let depth = 1;
  const start = found.index + found[0].length;
  for (let i = start; i < text.length; i += 1) {
    if (text[i] === "{") depth += 1;
    if (text[i] === "}") depth -= 1;
    if (depth === 0) return text.slice(start, i);
  }
  return "";
}

function colours(body: string): Map<string, string> {
  const found = new Map<string, string>();
  for (const [, name, value] of body.matchAll(
    /--([\w-]+):\s*(#[0-9a-f]{6})\s*;/gi,
  )) {
    if (name !== undefined && value !== undefined) {
      found.set(name, value.toLowerCase());
    }
  }
  return found;
}

const light = colours(block(css, /^:root\s*\{/m));
const dark = colours(
  block(block(css, /@media \(prefers-color-scheme: dark\)\s*\{/), /:root\s*\{/),
);

function luminance(hex: string): number {
  const channel = (i: number) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5);
}

function contrast(a: string, b: string): number {
  const [high, low] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return ((high ?? 0) + 0.05) / ((low ?? 0) + 0.05);
}

const FLOORS: [string, string, number][] = [
  ...["ink", "ink2", "blue", "amber", "red"].flatMap(
    (fg): [string, string, number][] => [
      [fg, "page", 4.5],
      [fg, "wash", 4.5],
    ],
  ),
  ["page", "ink", 4.5],
  ["edge", "page", 3],
  ["amber-mark", "page", 3],
  ["red", "page", 3],
];

describe.each([
  ["light", light, 0],
  ["dark", dark, 1],
] as const)("the %s theme", (_, theme, index) => {
  test("defines exactly the design's colour tokens", () => {
    expect([...theme.keys()].sort()).toEqual(Object.keys(TOKENS).sort());
    for (const [name, values] of Object.entries(TOKENS)) {
      expect(theme.get(name), name).toBe(values[index]);
    }
  });

  test.each(FLOORS)("%s on %s reaches %d:1", (fg, bg, floor) => {
    const ratio = contrast(theme.get(fg) ?? "", theme.get(bg) ?? "");
    expect(ratio).toBeGreaterThanOrEqual(floor);
  });
});

test("the dark block defines nothing but the colour tokens", () => {
  const body = block(
    block(css, /@media \(prefers-color-scheme: dark\)\s*\{/),
    /:root\s*\{/,
  );
  const names = [...body.matchAll(/--([\w-]+)\s*:/g)].map((m) => m[1]);
  expect(names.sort()).toEqual(Object.keys(TOKENS).sort());
});

test("no old token name is left", () => {
  for (const name of OLD) {
    expect(css, name).not.toMatch(new RegExp(`--${name}(?![\\w-])`));
  }
});

test("no uppercase labels and no shadows", () => {
  expect(css).not.toMatch(/text-transform:\s*uppercase/);
  expect(css).not.toMatch(/box-shadow/);
});

test("no rule is left for a class the redesign deleted", () => {
  for (const name of DELETED_CLASSES) {
    expect(css, name).not.toMatch(new RegExp(`\\.${name}(?![\\w-])`));
  }
});

test("the page itself never scrolls sideways", () => {
  for (const selector of ["html", "body", "main", ".page"]) {
    const rules = [
      ...css.matchAll(
        new RegExp(
          `(?:^|[},])\\s*${selector.replace(".", "\\.")}\\s*\\{`,
          "gm",
        ),
      ),
    ];
    for (const found of rules) {
      const body = block(css.slice(found.index), /\{/);
      expect(body, selector).not.toMatch(/overflow(-x)?\s*:\s*(scroll|auto)/);
    }
  }
});

test("nothing is fetched from another site", () => {
  expect(css).not.toMatch(/url\(\s*["']?\s*(https?:)?\/\//i);
  expect(html).not.toMatch(/(href|src)\s*=\s*["']?\s*(https?:)?\/\//i);
});

test("the typeface is declared as bundled", () => {
  const face = block(css, /@font-face\s*\{/);
  expect(face).toMatch(/font-family:\s*"Archivo";/);
  expect(face).toMatch(/font-weight:\s*400 700;/);
  expect(face).toMatch(/font-stretch:\s*88% 112%;/);
  expect(face).toMatch(/font-display:\s*swap;/);
  expect(face).toMatch(
    /src:\s*url\("\/fonts\/archivo\.woff2"\) format\("woff2"\);/,
  );
  expect(css).toMatch(/--sans:\s*"Archivo", system-ui, sans-serif;/);
});

test("the page preloads the font and names the dark page colour", () => {
  expect(html).toMatch(
    /<link\s+rel="preload"\s+href="\/fonts\/archivo\.woff2"\s+as="font"\s+type="font\/woff2"\s+crossorigin\s*\/>/,
  );
  expect(html).toMatch(
    /content="#0e131c"\s+media="\(prefers-color-scheme: dark\)"/,
  );
});

test("the font file is a WOFF2 of at most 200 KB, with its licence", () => {
  const bytes = atob(font.slice(font.indexOf(",") + 1));
  expect(bytes.slice(0, 4)).toBe("wOF2");
  expect(bytes.length).toBeLessThanOrEqual(200 * 1024);
  expect(licence).toContain("SIL OPEN FONT LICENSE Version 1.1");
});
