import { render } from "@testing-library/preact";
import { expect, test } from "vitest";

import { BrandMark } from "./brand";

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
