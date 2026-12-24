import { expect, test } from "vitest";

import style from "../style.css?raw";

const css = style.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ");

function media(query: string): string {
  return css
    .split(`@media ${query} {`)
    .slice(1)
    .map((part) => part.slice(0, part.indexOf("} }") + 1))
    .join(" ");
}

test("a table scrolls within itself, and keeps its hidden words inside", () => {
  expect(css).toMatch(
    /\.tu-scroll \{[^}]*position: relative;[^}]*overflow-x: auto;/,
  );
  expect(media("(max-width: 820px)")).toMatch(
    /\.tu-scroll table \{ min-width: 680px; \}/,
  );
});

test("on a phone a suggestion's evidence goes under it", () => {
  expect(css).toMatch(
    /\.tu-sugg \{[^}]*grid-template-columns: minmax\(0, 1fr\) 300px;/,
  );
  const phone = media("(max-width: 820px)");
  expect(phone).toMatch(
    /\.tu-sugg \{ grid-template-columns: minmax\(0, 1fr\); \}/,
  );
  expect(phone).toMatch(/\.tu-ev \{[^}]*border-left: 0;/);
});

test("a suggestion with nothing to stand beside it takes the card's width", () => {
  expect(css).toMatch(
    /\.tu-sugg\.tu-whole \{ grid-template-columns: minmax\(0, 1fr\); \}/,
  );
});

test("the dots and the week keep their colours under a forced palette", () => {
  expect(css).toMatch(/\.tu-dots \{[^}]*forced-color-adjust: none;/);
  expect(css).toMatch(/\.tu-week \{[^}]*forced-color-adjust: none;/);
});

test("a run that did not come is a ring in ink, in amber only where it needs the owner, and never red", () => {
  expect(css).toMatch(
    /\.tu-dots i\.miss \{ border: 2px solid var\(--ink-3\); background: none; \}/,
  );
  expect(css).toMatch(
    /\.tu-dots i\.owed \{ border: 2px solid var\(--amber\); background: none; \}/,
  );
  expect(css).not.toMatch(/\.tu-dots[^{]*\{[^}]*var\(--red\)/);
});

test("the dots an evidence tells apart are the ramp's darkest, which asks nothing of the owner", () => {
  expect(css).toMatch(/\.tu-dots i\.dark \{ background: var\(--d5\); \}/);
});

test("a field's edge is the rim, and the fold's summary is touch-sized on a touch screen", () => {
  expect(css).toMatch(/ \.input \{[^}]*border: 1px solid var\(--rim\);/);
  expect(css).toMatch(/ \.select \{[^}]*border: 1px solid var\(--rim\);/);
  // The page gives them no edge of its own.
  expect(css).not.toMatch(/\.tuning \.(input|select)\b/);
  expect(media("(pointer: coarse)")).toMatch(
    /\.tu-decided summary \{ min-height: 44px; \}/,
  );
});

test("the scorecard's columns and key keep their colours under a forced palette", () => {
  expect(css).toMatch(/\.tu-cols \{[^}]*forced-color-adjust: none;/);
  expect(css).toMatch(/\.tu-keys \{[^}]*forced-color-adjust: none;/);
});

test("the scorecard's quietened are the pale of the ramp, never amber or red", () => {
  expect(css).toMatch(/\.tu-cols > i \{[^}]*background: var\(--d5\);/);
  expect(css).toMatch(/\.tu-cols b \{[^}]*background: var\(--d2\);/);
  expect(css).not.toMatch(
    /\.tu-(cols|keys|figs)[^{]*\{[^}]*var\(--(amber|red)\)/,
  );
});

test("on a phone the four figures stand two by two and the weeks go under their name", () => {
  expect(css).toMatch(
    /\.tu-figs \{[^}]*grid-template-columns: repeat\(4, minmax\(0, 1fr\)\);/,
  );
  const phone = media("(max-width: 820px)");
  expect(phone).toMatch(
    /\.tu-figs \{ grid-template-columns: repeat\(2, minmax\(0, 1fr\)\); \}/,
  );
  expect(phone).toMatch(
    /\.tu-weeks \{ grid-template-columns: minmax\(0, 1fr\); \}/,
  );
});

test("the list of parts gives way to a picker before the tables run out of room", () => {
  expect(css).toMatch(
    /\.tuning-split \{[^}]*grid-template-columns: 176px minmax\(0, 1fr\);/,
  );
  // The width the page renders the picker at (NARROW, page.tsx).
  expect(media("(max-width: 1180px)")).toMatch(
    /\.tuning-split \{ grid-template-columns: minmax\(0, 1fr\);/,
  );
});
