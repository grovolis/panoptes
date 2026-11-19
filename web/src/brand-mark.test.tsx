import { render } from "@testing-library/preact";
import { expect, test } from "vitest";

import { BrandMark } from "./brand";
import css from "./style.css?raw";

function mark(size?: number) {
  const { container } = render(
    size === undefined ? <BrandMark /> : <BrandMark size={size} />,
  );
  const svg = container.querySelector("svg");
  expect(svg).not.toBeNull();
  return svg as SVGSVGElement;
}

test("the mark is hidden from assistive technology and 64 px tall by default", () => {
  const svg = mark();
  expect(svg).toHaveAttribute("aria-hidden", "true");
  expect(svg).toHaveAttribute("viewBox", "4 29 192 142");
  expect(svg).toHaveAttribute("height", "64");
  expect(svg).toHaveAttribute("width", "87");
});

test("a size sets the height and keeps the kit's proportions", () => {
  const svg = mark(32);
  expect(svg).toHaveAttribute("height", "32");
  expect(svg).toHaveAttribute("width", "43");
});

test("it is the kit's log-eye with an idle ring where the disc was", () => {
  const svg = mark();
  const paths = svg.querySelectorAll("path");
  expect(paths).toHaveLength(1);
  expect(paths[0]).toHaveAttribute("fill", "currentColor");
  expect(paths[0]?.getAttribute("d")).toMatch(/^M41 118H78\.55C/);
  const ring = svg.querySelector("circle");
  expect(ring).toHaveAttribute("cx", "100");
  expect(ring).toHaveAttribute("cy", "100");
  expect(ring).toHaveAttribute("r", "13");
  expect(ring).toHaveAttribute("fill", "none");
  expect(ring).toHaveAttribute("stroke-width", "8");
  expect(svg.querySelectorAll("circle")).toHaveLength(1);
});

test("it never animates", () => {
  const svg = mark();
  expect(svg.querySelector("animate, animateTransform")).toBeNull();
  expect(svg.innerHTML).not.toMatch(/dasharray|dashoffset|class="run"/);
});

test("the card's 40 px button gives way to the 44 px touch target", () => {
  const fine = /@media \(pointer: fine\)\s*\{/.exec(css);
  expect(fine).not.toBeNull();
  const start = (fine?.index ?? 0) + (fine?.[0].length ?? 0);
  let depth = 1;
  let end = start;
  while (depth > 0 && end < css.length) {
    if (css[end] === "{") depth += 1;
    if (css[end] === "}") depth -= 1;
    end += 1;
  }
  const inside = css.slice(start, end);
  const outside = css.slice(0, start) + css.slice(end);
  const forty = /\.auth-card \.btn\s*\{[^}]*min-height:\s*40px/;
  expect(inside).toMatch(forty);
  expect(outside).not.toMatch(forty);
});
