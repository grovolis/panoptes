import {
  act,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { Bars, Bullet, shade, Strip, type StripCell } from "./charts";
import { Link } from "./router";
import style from "./style.css?raw";
import { Tips } from "./tip";

const css = style.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ");

function classes(container: Element): string[] {
  return [...container.querySelectorAll(".cellstrip > *")].map(
    (cell) => cell.className,
  );
}

test("a strip draws one cell for each given, shaded by its level", () => {
  const { container } = render(
    <Strip
      label="Trouble on db-1 over the last 6 hours"
      cells={[
        {},
        { level: 0 },
        { level: 1 },
        { level: 2 },
        { level: 3 },
        { level: 4 },
        { level: 5 },
      ]}
    />,
  );
  expect(classes(container)).toEqual(["", "", "v1", "v2", "v3", "v4", "v5"]);
});

test("the hours that needed the owner are amber in place of the ramp, in three strengths", () => {
  const { container } = render(
    <Strip
      label="Trouble"
      cells={[
        { level: 0, amber: true },
        { level: 1, amber: true },
        { level: 2, amber: true },
        { level: 3, amber: true },
        { level: 4, amber: true },
        { level: 5, amber: true },
      ]}
    />,
  );
  expect(classes(container)).toEqual(["a1", "a1", "a1", "a2", "a3", "a3"]);
});

test("out of reach is striped whatever else the hour held, and a quiet hour of maintenance is hatched", () => {
  const { container } = render(
    <Strip
      label="Trouble"
      cells={[
        { down: true, level: 4, amber: true, maint: true },
        { maint: true },
        // What was seen during a window is still drawn as seen.
        { maint: true, level: 2 },
      ]}
    />,
  );
  expect(classes(container)).toEqual(["down", "maint", "v2"]);
});

test("a change in a cell's hour is a mark above it, beside its shade", () => {
  const { container } = render(
    <Strip
      label="Trouble"
      cells={[{ changed: true }, { level: 3, changed: true }]}
    />,
  );
  expect(classes(container)).toEqual(["chg", "v3 chg"]);
  expect(css).toMatch(
    /\.cellstrip \.chg::after \{[^}]*top: -7px;[^}]*border-top-color: var\(--ink\);/,
  );
});

test("a strip with no links is one image with its words, and its cells say nothing more", () => {
  const { container } = render(
    <Strip
      label="Trouble on db-1 over 24 hours: busiest at 14:00"
      cells={[{ level: 1, tip: "14:00. 3 seen" }, {}]}
    />,
  );
  const strip = screen.getByRole("img", {
    name: "Trouble on db-1 over 24 hours: busiest at 14:00",
  });
  expect(strip).toHaveClass("cellstrip");
  expect(strip).not.toHaveClass("thin");
  expect(container.querySelectorAll("a")).toHaveLength(0);
  expect(strip.querySelector("[data-tip]")).toHaveAttribute(
    "data-tip",
    "14:00. 3 seen",
  );
  expect(strip.children[1]).not.toHaveAttribute("data-tip");
});

test("a thin strip is the same cells in less height", () => {
  render(<Strip thin label="Trouble" cells={[{ level: 1 }]} />);
  expect(screen.getByRole("img", { name: "Trouble" })).toHaveClass(
    "cellstrip",
    "thin",
  );
  expect(css).toMatch(/\.cellstrip\.thin \{[^}]*height: 14px;/);
});

test("a cell with a link is a link named by its tooltip, in a named group, and opens without a reload", () => {
  window.history.replaceState(null, "", "/hosts");
  const cells: StripCell[] = [
    { level: 2, tip: "09:00. Disk nearly full", href: "/issues/44" },
    { level: 1, tip: "10:00. 2 seen" },
    {},
  ];
  render(<Strip label="Trouble on db-1 over 3 hours" cells={cells} />);
  const group = screen.getByRole("group", {
    name: "Trouble on db-1 over 3 hours",
  });
  expect(screen.queryByRole("img")).toBeNull();
  const links = within(group).getAllByRole("link");
  expect(links).toHaveLength(1);
  expect(links[0]).toHaveAccessibleName("09:00. Disk nearly full");
  expect(links[0]).toHaveAttribute("href", "/issues/44");
  expect(links[0]).toHaveClass("v2");
  // The cells that go nowhere are for the eye; the group's name covers them.
  expect(group.children[1]).toHaveAttribute("aria-hidden", "true");
  expect(group.children[2]).toHaveAttribute("aria-hidden", "true");
  fireEvent.click(links[0] as HTMLElement);
  expect(window.location.pathname).toBe("/issues/44");
});

test("one stop strip is a single stop for Tab, at its latest link, and the arrows move between its links", () => {
  const cells: StripCell[] = [
    { level: 2, tip: "09:00. Disk nearly full", href: "/issues?stream=1" },
    {},
    { level: 1, tip: "11:00. Slow query", href: "/issues?stream=1" },
    { level: 3, tip: "12:00. Disk nearly full", href: "/issues?stream=1" },
  ];
  render(<Strip oneStop label="Trouble on postgres" cells={cells} />);
  const links = screen.getAllByRole("link");
  expect(links.map((a) => a.getAttribute("tabindex"))).toEqual([
    "-1",
    "-1",
    "0",
  ]);
  links[2]?.focus();
  fireEvent.keyDown(links[2] as HTMLElement, { key: "ArrowLeft" });
  expect(links[1]).toHaveFocus();
  fireEvent.keyDown(links[1] as HTMLElement, { key: "Home" });
  expect(links[0]).toHaveFocus();
  // At an end the arrow stays where it is.
  fireEvent.keyDown(links[0] as HTMLElement, { key: "ArrowLeft" });
  expect(links[0]).toHaveFocus();
  fireEvent.keyDown(links[0] as HTMLElement, { key: "ArrowRight" });
  expect(links[1]).toHaveFocus();
  fireEvent.keyDown(links[1] as HTMLElement, { key: "End" });
  expect(links[2]).toHaveFocus();
  // Any other strip leaves every link in the order of the page.
  render(<Strip label="Trouble on backup" cells={cells} />);
  const plain = within(
    screen.getByRole("group", { name: "Trouble on backup" }),
  ).getAllByRole("link");
  expect(plain.every((a) => !a.hasAttribute("tabindex"))).toBe(true);
});

test("a strip's words are rendered as text", () => {
  const hostile = '<img src=x onerror="alert(1)">';
  render(
    <Strip
      label={hostile}
      cells={[{ level: 1, tip: hostile, href: "/issues/1" }]}
    />,
  );
  expect(screen.getByRole("group", { name: hostile })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: hostile })).toBeInTheDocument();
  expect(document.querySelector("img")).toBeNull();
});

test("a cell is shaded by how far it is above the usual rate, or by how much was seen where there is none", () => {
  expect(shade(0, 4)).toBe(0);
  expect(shade(0, null)).toBe(0);
  // Against a usual rate: up to 1.6 times, 3 times, 8 times, and beyond.
  expect(shade(1, 10)).toBe(1);
  expect(shade(16, 10)).toBe(1);
  expect(shade(17, 10)).toBe(2);
  expect(shade(30, 10)).toBe(2);
  expect(shade(31, 10)).toBe(3);
  expect(shade(80, 10)).toBe(3);
  expect(shade(81, 10)).toBe(4);
  // With none: one or two, up to twenty, and more.
  expect(shade(1, null)).toBe(2);
  expect(shade(2, 0)).toBe(2);
  expect(shade(3, null)).toBe(3);
  expect(shade(20, null)).toBe(3);
  expect(shade(21, null)).toBe(4);
});

test("the strip's cells keep their shades under a forced palette and show which is pointed at", () => {
  expect(css).toMatch(/\.cellstrip > \* \{[^}]*forced-color-adjust: none;/);
  expect(css).toMatch(
    /\.cellstrip > :hover, \.cellstrip > :focus-visible \{ outline: 2px solid var\(--ink\);/,
  );
  for (const level of ["v1", "v2", "v3", "v4", "v5"]) {
    expect(css).toMatch(
      new RegExp(
        `\\.cellstrip \\.${level} \\{ background: var\\(--d${level.slice(1)}\\); \\}`,
      ),
    );
  }
  expect(css).toMatch(/\.cellstrip \.a3 \{ background: var\(--amber\); \}/);
  expect(css).toMatch(/\.cellstrip \.down \{[^}]*var\(--red\) 0 2px/);
});

function bars(container: Element): SVGRectElement[] {
  return [...container.querySelectorAll<SVGRectElement>("svg.bars rect.b")];
}

test("bars draw one bar for each hour that saw something, on an axis", () => {
  const { container } = render(
    <Bars label="Sightings by the hour" values={[0, 4, 8, 0, 2, 1]} />,
  );
  const svg = container.querySelector("svg.bars");
  expect(svg).toHaveAttribute("viewBox", "0 0 300 96");
  const drawn = bars(container);
  expect(drawn).toHaveLength(4);
  // Six hours across 300: each bar 50 wide less a gap, the tallest 8.
  expect(drawn.map((b) => b.getAttribute("x"))).toEqual([
    "51.0",
    "101.0",
    "201.0",
    "251.0",
  ]);
  expect(drawn.every((b) => b.getAttribute("width") === "48.0")).toBe(true);
  const heights = drawn.map((b) => Number(b.getAttribute("height")));
  expect(heights[1]).toBeCloseTo(74, 0);
  expect(heights[0]).toBeCloseTo(37, 0);
  // Each stands on the axis.
  for (const bar of drawn) {
    expect(
      Number(bar.getAttribute("y")) + Number(bar.getAttribute("height")),
    ).toBeCloseTo(80, 0);
  }
  const axis = container.querySelector("line.axis");
  expect(axis).toHaveAttribute("y1", "80.5");
  expect(axis).toHaveAttribute("x2", "300");
  expect(container.querySelector("line.usual")).toBeNull();
  expect(container.querySelectorAll("text")).toHaveLength(0);
});

test("an hour that saw little still shows a bar", () => {
  const { container } = render(<Bars label="Sightings" values={[1, 4000]} />);
  expect(Number(bars(container)[0]?.getAttribute("height"))).toBe(2);
});

test("the usual rate is a dashed line across the bars, and the scale leaves room above it", () => {
  const { container } = render(
    <Bars label="Sightings" values={[1, 2, 1]} usual={8} />,
  );
  const usual = container.querySelector("line.usual");
  expect(usual).toHaveAttribute("x1", "0");
  expect(usual).toHaveAttribute("x2", "300");
  // The scale's top is one and a half times the usual rate: 12.
  const y = 80 - (8 / 12) * 74;
  expect(Number(usual?.getAttribute("y1"))).toBeCloseTo(y, 1);
  expect(usual?.getAttribute("y1")).toBe(usual?.getAttribute("y2"));
  expect(css).toMatch(/svg\.bars \.usual \{[^}]*stroke-dasharray: 3 3;/);
});

test("ticks label the axis: the first at its start, the last at its end, the rest under their hour", () => {
  const { container } = render(
    <Bars
      label="Sightings"
      values={Array.from({ length: 24 }, () => 1)}
      ticks={[
        { at: 0, words: "17:00" },
        { at: 6, words: "23:00" },
        { at: 23, words: "now" },
      ]}
    />,
  );
  const ticks = [...container.querySelectorAll("text")];
  expect(ticks.map((t) => t.textContent)).toEqual(["17:00", "23:00", "now"]);
  expect(ticks.map((t) => t.getAttribute("text-anchor"))).toEqual([
    "start",
    "middle",
    "end",
  ]);
  expect(ticks.map((t) => t.getAttribute("x"))).toEqual(["0", "81.25", "300"]);
  expect(ticks.every((t) => t.getAttribute("y") === "93")).toBe(true);
});

test("marks stand on the axis at their hour with their words, turned inward near the right edge", () => {
  const { container } = render(
    <Bars
      label="Sightings"
      values={Array.from({ length: 24 }, () => 3)}
      marks={[
        { at: 4, words: "Updated to 2.4.1" },
        { at: 20, words: "Alert sent" },
      ]}
    />,
  );
  const lines = [...container.querySelectorAll("line.mk")];
  expect(lines).toHaveLength(2);
  expect(lines.map((l) => l.getAttribute("x1"))).toEqual(["56.25", "256.25"]);
  // Each reaches down to the axis from under its own words, the second a
  // line lower than the first.
  expect(lines.map((l) => l.getAttribute("y2"))).toEqual(["80", "80"]);
  expect(lines.map((l) => l.getAttribute("y1"))).toEqual(["13", "27"]);
  expect(container.querySelectorAll("circle.mk-dot")).toHaveLength(2);
  const words = [...container.querySelectorAll("text.mk-text")];
  expect(words.map((w) => w.textContent)).toEqual([
    "Updated to 2.4.1",
    "Alert sent",
  ]);
  expect(words.map((w) => w.getAttribute("text-anchor"))).toEqual([
    "start",
    "end",
  ]);
  expect(words.map((w) => w.getAttribute("x"))).toEqual(["63.25", "249.25"]);
  // With marks the bars start lower, to leave their words room.
  const tallest = Math.max(
    ...bars(container).map((b) => Number(b.getAttribute("height"))),
  );
  expect(tallest).toBeCloseTo(50, 0);
});

test("marks close together keep their words clear of each other's lines", () => {
  const { container } = render(
    <Bars
      label="Sightings"
      values={Array.from({ length: 24 }, () => 3)}
      marks={[
        { at: 20, words: "Update, 13:58" },
        { at: 21, words: "Alert, 14:12" },
        { at: 2, words: "Run due" },
        { at: 3, words: "Run began" },
      ]}
    />,
  );
  const row = (words: string) => {
    const text = [...container.querySelectorAll("text.mk-text")].find(
      (t) => t.textContent === words,
    );
    return Number(text?.getAttribute("y"));
  };
  // Words that run rightwards step down from left to right, and words that
  // run back leftwards step down from right to left, so that no mark's words
  // cross the line of the mark beside it.
  expect(row("Run due")).toBeLessThan(row("Run began"));
  expect(row("Alert, 14:12")).toBeLessThan(row("Update, 13:58"));
  expect(
    new Set(["Run due", "Run began", "Alert, 14:12", "Update, 13:58"].map(row))
      .size,
  ).toBe(4);
  // Four lines of words need more room above the bars than two.
  const tallest = Math.max(
    ...bars(container).map((b) => Number(b.getAttribute("height"))),
  );
  expect(tallest).toBeCloseTo(80 - 58, 0);
  // And are still said in the order they were given.
  expect(container.querySelector("svg")).toHaveAttribute(
    "aria-label",
    "Sightings. Update, 13:58. Alert, 14:12. Run due. Run began",
  );
});

test("the bars are one image whose words include what is marked", () => {
  render(
    <Bars
      label="Disk nearly full on db-1, sightings by the hour over 24 hours"
      values={[1, 2]}
      marks={[
        { at: 0, words: "Updated to 2.4.1" },
        { at: 1, words: "Alert sent" },
      ]}
    />,
  );
  expect(
    screen.getByRole("img", {
      name: "Disk nearly full on db-1, sightings by the hour over 24 hours. Updated to 2.4.1. Alert sent",
    }),
  ).toHaveClass("bars");
});

test("the bars take the amber or the red when what they count needs the owner", () => {
  const plain = render(<Bars label="a" values={[1]} />);
  expect(bars(plain.container)[0]).toHaveAttribute("class", "b");
  plain.unmount();
  const hot = render(<Bars label="a" values={[1]} tone="hot" />);
  expect(bars(hot.container)[0]).toHaveAttribute("class", "b hot");
  hot.unmount();
  const red = render(<Bars label="a" values={[1]} tone="red" />);
  expect(bars(red.container)[0]).toHaveAttribute("class", "b red");
  expect(css).toMatch(/svg\.bars \.b\.hot \{ fill: var\(--amber\); \}/);
  expect(css).toMatch(/svg\.bars \.b\.red \{ fill: var\(--red\); \}/);
  expect(css).toMatch(/svg\.bars \{[^}]*forced-color-adjust: none;/);
});

test("bars are coloured only from the hour that needed the owner, where one is given", () => {
  const { container } = render(
    <Bars values={[1, 2, 3, 4]} label="Seen" tone="hot" from={2} />,
  );
  expect(
    [...container.querySelectorAll("rect")].map((bar) =>
      bar.getAttribute("class"),
    ),
  ).toEqual(["b", "b", "b hot", "b hot"]);
});

test("bars take another size, and marks' words are text", () => {
  const hostile = "<script>alert(1)</script>";
  const { container } = render(
    <Bars
      label="a"
      values={[1, 1]}
      width={340}
      height={120}
      marks={[{ at: 0, words: hostile }]}
    />,
  );
  expect(container.querySelector("svg")).toHaveAttribute(
    "viewBox",
    "0 0 340 120",
  );
  expect(container.querySelector("text.mk-text")).toHaveTextContent(hostile);
  expect(container.querySelector("script")).toBeNull();
});

test("a bullet draws the rate now as a bar and the usual one as a tick, and says both", () => {
  const { container } = render(<Bullet now={6} usual={4} />);
  const bullet = screen.getByRole("img", {
    name: "6 an hour now, usually 4",
  });
  expect(bullet).toHaveClass("bullet");
  expect(bullet).toHaveAttribute("data-tip", "6 an hour now, usually 4");
  // The scale runs to 1.6 times the larger of the two: 9.6.
  const fill = container.querySelector<HTMLElement>(".bullet i");
  const tick = container.querySelector<HTMLElement>(".bullet b");
  expect(parseFloat(fill?.style.width ?? "")).toBeCloseTo(62.5, 1);
  expect(parseFloat(tick?.style.left ?? "")).toBeCloseTo(41.67, 1);
  expect(fill).not.toHaveClass("over");
});

test("a rate more than twice the usual one is the ramp's darkest, and never amber", () => {
  const { container, unmount } = render(<Bullet now={8} usual={4} />);
  expect(container.querySelector(".bullet i")).not.toHaveClass("over");
  unmount();
  const over = render(<Bullet now={9} usual={4} />);
  expect(over.container.querySelector(".bullet i")).toHaveClass("over");
  // How far above usual is how much, not that the owner is needed.
  expect(css).toMatch(/\.bullet i\.over \{ background: var\(--d5\); \}/);
  expect(css).not.toMatch(/\.bullet[^{]*\{[^}]*var\(--amber/);
});

test("with no usual rate a bullet has no tick and says so", () => {
  const { container } = render(<Bullet now={1200} usual={0} />);
  expect(
    screen.getByRole("img", { name: "1,200 an hour now, no usual rate yet" }),
  ).toBeInTheDocument();
  expect(container.querySelector(".bullet b")).toBeNull();
  expect(container.querySelector(".bullet i")).not.toHaveClass("over");
});

test("a bullet takes the caller's words, and nothing now is an empty bar", () => {
  const { container } = render(
    <Bullet now={0} usual={3} label="Nothing this hour, usually 3" />,
  );
  expect(
    screen.getByRole("img", { name: "Nothing this hour, usually 3" }),
  ).toBeInTheDocument();
  expect(container.querySelector<HTMLElement>(".bullet i")?.style.width).toBe(
    "0%",
  );
});

function tip(): HTMLElement | null {
  return document.querySelector<HTMLElement>(".tip");
}

test("pointing at a cell shows its words, as text, and leaving takes them away", () => {
  const hostile = "<b>14:00</b>. 3 seen";
  render(
    <>
      <Tips />
      <Strip label="Trouble" cells={[{ level: 1, tip: hostile }, {}]} />
    </>,
  );
  expect(tip()).toBeNull();
  const [cell, bare] = [...document.querySelectorAll(".cellstrip > *")];
  fireEvent.mouseOver(cell as Element);
  expect(tip()).toHaveTextContent(hostile);
  expect(tip()?.querySelector("b")).toBeNull();
  // The words are the cell's own; a screen reader has them from the strip.
  expect(tip()).toHaveAttribute("aria-hidden", "true");
  fireEvent.mouseOver(bare as Element);
  expect(tip()).toBeNull();
});

test("a linked cell shows its words when the keyboard reaches it, and Escape puts them away", () => {
  render(
    <>
      <Tips />
      <Strip
        label="Trouble"
        cells={[
          { level: 1, tip: "09:00. Disk nearly full", href: "/issues/44" },
        ]}
      />
    </>,
  );
  const link = screen.getByRole("link");
  fireEvent.focusIn(link);
  expect(tip()).toHaveTextContent("09:00. Disk nearly full");
  fireEvent.keyDown(document, { key: "Escape" });
  expect(tip()).toBeNull();
  fireEvent.focusIn(link);
  expect(tip()).not.toBeNull();
  fireEvent.focusOut(link);
  expect(tip()).toBeNull();
});

test("the words are gone with whatever showed them", async () => {
  const view = render(
    <>
      <Tips />
      <Bullet now={6} usual={4} />
    </>,
  );
  fireEvent.mouseOver(screen.getByRole("img"));
  expect(tip()).toHaveTextContent("6 an hour now, usually 4");
  await act(() => {
    view.unmount();
  });
  expect(tip()).toBeNull();
});

test("the tooltip goes when the page changes under it, as after a tap on a link", async () => {
  render(
    <>
      <Tips />
      <Link href="/hosts" data-tip="Hosts">
        Hosts
      </Link>
    </>,
  );
  const link = screen.getByRole("link", { name: "Hosts" });
  fireEvent.mouseOver(link);
  expect(tip()).toHaveTextContent("Hosts");
  fireEvent.click(link);
  await vi.waitFor(() => {
    expect(tip()).toBeNull();
  });
  // And it is still shown on the page after.
  fireEvent.mouseOver(link);
  expect(tip()).toHaveTextContent("Hosts");
});

test("the tooltip never takes the pointer and stays readable when forced", () => {
  expect(css).toMatch(/\.tip \{[^}]*pointer-events: none;/);
  expect(css).toMatch(
    /\.tip \{[^}]*background: var\(--ink\);[^}]*color: var\(--on-ink\);/,
  );
  expect(css).toMatch(
    /@media \(forced-colors: active\) \{[^@]*\.tip \{ border: 1px solid CanvasText; \}/,
  );
});
