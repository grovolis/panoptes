import { expect, test } from "vitest";

import style from "../style.css?raw";
import { ruleFor } from "../test-helpers";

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

test("a suggestion's evidence stands in a well at its right, and under it where there is no room", () => {
  expect(ruleFor(".tu-sugg")).toMatch(/display: flex;\s*flex-wrap: wrap;/);
  const words = ruleFor(".tu-txt");
  expect(words).toMatch(/flex: 999 1 420px;/);
  expect(words).toMatch(/padding: 20px 24px 22px;/);
  const well = ruleFor(".tu-ev");
  expect(well).toMatch(/flex: 1 1 280px;/);
  expect(well).toMatch(/margin: 10px;/);
  expect(well).toMatch(/padding: 16px 18px;/);
  // The well is told by its ground, not by an edge.
  expect(well).not.toMatch(/border/);
  // Neither asks for more than a phone has once each has a line to itself.
  expect(words).toMatch(/min-width: 0;/);
  expect(well).toMatch(/min-width: 0;/);
});

test("the page's name, a part's and a suggestion's are set as headings of three sizes", () => {
  for (const [selector, size] of [
    [".tuning-head h1", "26px"],
    [".tu-head h2", "17px"],
    [".tuning .tu-txt h2", "19px"],
  ] as const) {
    const rule = ruleFor(selector);
    expect(rule, selector).toMatch(new RegExp(`font-size: ${size};`));
    expect(rule, selector).toMatch(/letter-spacing: -0\.025em;/);
  }
});

test("a table's heads are set as labels, with hairlines between its rows alone", () => {
  const head = ruleFor(".tu-table thead th");
  expect(head).toMatch(/color: var\(--ink-3\);/);
  expect(head).toMatch(/font-size: 12\.5px;/);
  expect(head).toMatch(/font-weight: 700;/);
  expect(ruleFor(".tuning .tu-table tbody tr:last-child > *")).toMatch(
    /border-bottom: 0;/,
  );
});

test("a chip's words wrap rather than hide where a suggestion is from", () => {
  expect(ruleFor(".tu-chips > .chip > span")).toMatch(/white-space: normal;/);
});

test("the dots and the week keep their colours under a forced palette", () => {
  expect(css).toMatch(/\.tu-dots \{[^}]*forced-color-adjust: none;/);
  expect(css).toMatch(/\.tu-week \{[^}]*forced-color-adjust: none;/);
});

test("a run that did not come is a ring in grey, in amber only where it needs the owner, and never red", () => {
  expect(css).toMatch(
    /\.tu-dots i\.miss \{ border: 2px solid var\(--d3\); background: none; \}/,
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
    /\.tuning-split \{[^}]*grid-template-columns: 230px minmax\(0, 1fr\);/,
  );
  // The width the page renders the picker at (NARROW, page.tsx).
  expect(media("(max-width: 1180px)")).toMatch(
    /\.tuning-split \{ grid-template-columns: minmax\(0, 1fr\);/,
  );
});

test("a long unbroken title cannot widen a question or a form past its panel", () => {
  for (const selector of [".tu-confirm", ".tu-edit", ".tu-form"]) {
    expect(ruleFor(selector), selector).toMatch(
      /grid-template-columns: minmax\(0, 1fr\);/,
    );
    // The column holds its width; the title has to break to stay in it.
    expect(ruleFor(selector), selector).toMatch(/overflow-wrap: anywhere;/);
  }
  expect(ruleFor(".tuning .iss-ask > h3")).toMatch(/overflow-wrap: anywhere;/);
});
