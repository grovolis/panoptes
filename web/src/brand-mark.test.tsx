import { render, screen } from "@testing-library/preact";
import { expect, test } from "vitest";

import { BrandMark, GateColumn, GateNote, Lockup } from "./brand";
import css from "./style.css?raw";

function mark(needs?: boolean) {
  const { container } = render(
    needs === undefined ? <BrandMark /> : <BrandMark needs={needs} />,
  );
  const svg = container.querySelector("svg");
  expect(svg).not.toBeNull();
  return svg as SVGSVGElement;
}

// Every rule of the stylesheet whose selectors include this one.
function bodiesOf(selector: string): string {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  return [...plain.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter((m) =>
      (m[1] ?? "")
        .split(",")
        .map((s) => s.trim())
        .includes(selector),
    )
    .map((m) => m[2] ?? "")
    .join("\n");
}

test("the mark is hidden from assistive technology and keeps the kit's proportions", () => {
  const svg = mark();
  expect(svg).toHaveAttribute("aria-hidden", "true");
  expect(svg).toHaveAttribute("focusable", "false");
  expect(svg).toHaveAttribute("viewBox", "4 29 192 142");
  expect(bodiesOf(".gate-mark")).toMatch(/height:\s*auto;/);
});

test("it is the kit's whole log-eye, as the sidebar draws it: the eye and its disc", () => {
  const svg = mark();
  const paths = svg.querySelectorAll("path");
  expect(paths).toHaveLength(1);
  expect(paths[0]).toHaveAttribute("fill", "currentColor");
  expect(paths[0]?.getAttribute("d")).toMatch(/^M41 118H78\.55C/);
  const disc = svg.querySelector("circle");
  expect(disc).toHaveClass("disc");
  expect(disc).toHaveAttribute("cx", "100");
  expect(disc).toHaveAttribute("cy", "100");
  expect(disc).toHaveAttribute("r", "17.5");
  expect(svg.querySelectorAll("circle")).toHaveLength(1);
});

test("the disc is ink, and amber only where something needs the owner", () => {
  expect(mark()).not.toHaveClass("needs");
  expect(mark(false)).not.toHaveClass("needs");
  expect(mark(true)).toHaveClass("gate-mark", "needs");
  expect(bodiesOf(".gate-mark .disc")).toMatch(/fill:\s*currentColor;/);
  expect(bodiesOf(".gate-mark.needs .disc")).toMatch(/fill:\s*var\(--amber\);/);
  // Told by its colour alone, which a forced palette takes away.
  const forced = css.slice(css.lastIndexOf("@media (forced-colors: active)"));
  expect(forced).toMatch(
    /\.gate-mark\.needs \.disc\s*\{\s*fill:\s*currentColor;/,
  );
});

test("it never animates", () => {
  const svg = mark(true);
  expect(svg.querySelector("animate, animateTransform")).toBeNull();
  expect(svg.innerHTML).not.toMatch(/dasharray|dashoffset|class="run"/);
  expect(bodiesOf(".gate-mark .disc")).not.toMatch(/animation|transition/);
});

test("the name beside the mark is a heading only where the screen has no other", () => {
  const { unmount } = render(<Lockup />);
  expect(screen.queryByRole("heading")).toBeNull();
  expect(screen.getByText("Panoptes").tagName).toBe("P");
  unmount();
  render(<Lockup heading />);
  expect(
    screen.getByRole("heading", { level: 1, name: "Panoptes" }),
  ).toHaveClass("gate-name");
});

test("the column gives the hub's version only once it is known, and says a first start in words", () => {
  const { unmount } = render(
    <GateColumn>
      <p>Inside</p>
    </GateColumn>,
  );
  expect(screen.getByRole("main")).toHaveClass("gate", "gate-centre");
  expect(screen.getByRole("main").firstElementChild).toHaveClass("gate-col");
  expect(screen.queryByText(/^Hub/)).toBeNull();
  unmount();
  render(
    <GateColumn version="0.1.0" firstStart width="wide">
      <p>Inside</p>
    </GateColumn>,
  );
  expect(screen.getByRole("main").firstElementChild).toHaveClass(
    "gate-col",
    "wide",
  );
  expect(screen.getByText(/^Hub/)).toHaveTextContent("Hub 0.1.0, first start");
});

test("a note is an alert unless it is told to be a status, and nothing without a message", () => {
  const { container, unmount } = render(<GateNote message={null} />);
  expect(container).toBeEmptyDOMElement();
  unmount();
  render(<GateNote message="The code is not right." />);
  const note = screen.getByRole("alert");
  expect(note).toHaveClass("gate-note");
  expect(note.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  render(<GateNote message="Your session has ended." role="status" />);
  expect(screen.getByRole("status")).toHaveTextContent(
    "Your session has ended.",
  );
});

test("a button of these screens is 44 px on a touch screen, which no later rule undoes", () => {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  // Every rule that sets these buttons' height, in the order they apply.
  const heights = [
    ...plain.matchAll(
      /\n\s*(:is\(\.dg, \.gate\) \.btn|\.gate-panel \.btn) \{\s*([^}]*)\}/g,
    ),
  ].filter((rule) => /min-height/.test(rule[2] ?? ""));
  // Only the panel's, and only where the pointer is fine: on a touch screen
  // every button keeps the 44 px all buttons have there.
  expect(heights.map((rule) => rule[1])).toEqual([".gate-panel .btn"]);
  expect(plain).toMatch(
    /@media \(pointer: fine\) \{\s*\.gate-panel \.btn \{\s*min-height: 40px;\s*\}\s*\}/,
  );
  expect(plain).toMatch(
    /@media \(pointer: coarse\) \{\s*\.btn,\s*\.toast button \{\s*min-height: 44px;/,
  );
  // The panel's taller button is for a fine pointer alone.
  const forty = heights.filter((rule) => rule[1] === ".gate-panel .btn");
  expect(forty).toHaveLength(1);
  const ahead = plain.slice(0, forty[0]?.index ?? 0);
  expect(ahead.slice(ahead.lastIndexOf("@media"))).toMatch(
    /^@media \(pointer: fine\) \{\s*$/,
  );
});
