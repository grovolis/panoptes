import { render } from "@testing-library/preact";
import { expect, test } from "vitest";

import css from "../style.css?raw";
import type { Lane } from "./hosts";
import { Cells, shades } from "./lanes";

// Every block that opens with this media query, joined.
function withinMedia(media: string): string {
  const opening = `@media ${media} {`;
  const blocks: string[] = [];
  for (
    let start = css.indexOf(opening);
    start >= 0;
    start = css.indexOf(opening, start + 1)
  ) {
    const body = start + opening.length;
    let depth = 1;
    for (let i = body; i < css.length; i += 1) {
      if (css[i] === "{") depth += 1;
      if (css[i] === "}") depth -= 1;
      if (depth === 0) {
        blocks.push(css.slice(body, i));
        break;
      }
    }
  }
  return blocks.join("\n");
}

function rule(selector: string, media: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return (
    new RegExp(`(?:^\\s*|[{}]\\s*)${escaped} \\{([^}]*)\\}`).exec(
      withinMedia(media),
    )?.[1] ?? ""
  );
}

test("shades of nothing are nothing", () => {
  expect(shades([0, 0, 0])).toEqual([0, 0, 0]);
  expect(shades([])).toEqual([]);
});

test("shades keep the hours before a host was watched empty", () => {
  expect(shades([null, null, 0, 5])).toEqual([null, null, 0, 3]);
  expect(shades([null, null])).toEqual([null, null]);
});

test("shades are thirds of the busiest hour, the busiest itself the darkest", () => {
  expect(shades([1, 3, 4, 6, 7, 9])).toEqual([1, 1, 2, 2, 3, 3]);
});

test("one busy hour among quiet ones leaves the rest the palest", () => {
  expect(shades([2, 1, 3, 300, 0, 2])).toEqual([1, 1, 1, 3, 0, 1]);
});

test("the stylesheet shows 72 cells on a wide screen, 48 at mid widths and 24 on a phone, and the legend only when wide", () => {
  expect(
    rule(".cells i:nth-last-child(n + 49)", "(max-width: 1179px)"),
  ).toContain("display: none;");
  expect(
    rule(".cells i:nth-last-child(n + 25)", "(max-width: 719px)"),
  ).toContain("display: none;");
  expect(rule(".lane-key", "(max-width: 1179px)")).toContain("display: none;");
});

test("the window is the one dark-ground box, with the cells 22 px tall and 2 px apart", () => {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const window = /(?:^|[{}]\s*)\.window \{([^}]*)\}/.exec(plain)?.[1] ?? "";
  expect(window).toContain("background: var(--win);");
  expect(window).toContain("border: 1px solid var(--win-edge);");
  expect(window).toContain("border-radius: var(--r-window);");
  expect(window).toContain(
    "box-shadow: inset 0 1px 0 var(--win-top), var(--sh-2);",
  );
  const cells = /(?:^|[{}]\s*)\.cells \{([^}]*)\}/.exec(plain)?.[1] ?? "";
  expect(cells).toContain("height: 22px;");
  expect(cells).toContain("gap: 2px;");
});

test("the pulse is an animation that reduced motion stops, and cells keep their colours when forced", () => {
  expect(css).toMatch(/\.pulse::after \{[^}]*animation: ping/);
  const reduced = withinMedia("(prefers-reduced-motion: reduce)");
  expect(reduced).toContain("animation: none !important;");
  const forced = withinMedia("(forced-colors: active)");
  expect(forced).toMatch(/\.window[^{]*\{[^}]*forced-color-adjust: none;/);
});

test("a lane shorter than the cells shown is padded at the start, its newest hour last", () => {
  const lane: Lane = {
    source_id: 1,
    events: [0, 3, 9],
    marks: [null, null, "now"],
    need: null,
    can_wait: 0,
  };
  const { container } = render(<Cells lane={lane} />);
  const cells = Array.from(container.querySelectorAll(".cells i"));
  expect(cells).toHaveLength(72);
  expect(cells.slice(0, 69).every((c) => c.classList.contains("none"))).toBe(
    true,
  );
  expect(cells.slice(-3).map((c) => c.className)).toEqual(["s0", "s1", "now"]);
});
