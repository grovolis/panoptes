import {
  act,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import { CheckIcon } from "./icons";
import style from "./style.css?raw";
import { Tabs } from "./tabs";
import { SaveBar } from "./save-bar";
import { Select, SelectField, TextField } from "./fields";
import { Button, Chip, Emblem, Held, RoundButton, Seg, State } from "./ui";
import { ruleFor, rulesMatching, selectsOutOfSystem } from "./test-helpers";

test("a field with an error is described by its message", () => {
  render(
    <TextField
      label="Seconds between runs"
      value="5"
      onInput={() => undefined}
      hint="From 30 to 86400."
      error="Must be a whole number from 30 to 86400."
    />,
  );
  const field = screen.getByLabelText("Seconds between runs");
  expect(field).toHaveAttribute("aria-invalid", "true");
  expect(field).toHaveAccessibleDescription(
    "From 30 to 86400. Must be a whole number from 30 to 86400.",
  );
  // The message follows the field, so it is read and seen after it.
  const message = screen.getByText("Must be a whole number from 30 to 86400.");
  expect(
    field.compareDocumentPosition(message) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

test("a round button that is off stays focusable and ignores a press", () => {
  const onClick = vi.fn();
  render(
    <RoundButton label="Later" disabled onClick={onClick}>
      <svg aria-hidden="true" />
    </RoundButton>,
  );
  const later = screen.getByRole("button", { name: "Later" });
  expect(later).toHaveAttribute("aria-disabled", "true");
  expect(later).not.toHaveAttribute("disabled");
  fireEvent.click(later);
  expect(onClick).not.toHaveBeenCalled();
});

test("a disabled button stays focusable and ignores a press", () => {
  let pressed = 0;
  render(
    <form
      onSubmit={(event) => {
        event.preventDefault();
        pressed += 1;
      }}
    >
      <Button type="submit" disabled>
        Save
      </Button>
      <Button
        disabled
        onClick={() => {
          pressed += 1;
        }}
      >
        Other
      </Button>
    </form>,
  );
  const save = screen.getByRole("button", { name: "Save" });
  expect(save).toHaveAttribute("aria-disabled", "true");
  expect(save).not.toHaveAttribute("disabled");
  save.click();
  screen.getByRole("button", { name: "Other" }).click();
  expect(pressed).toBe(0);
});

test.each([
  [false, false, "Nothing has changed yet."],
  [true, false, "You have unsaved changes."],
  [false, true, "Saved."],
  [true, true, "You have unsaved changes."],
])("a save bar changed %s and saved %s says %s", (changed, saved, sentence) => {
  render(
    <SaveBar
      changed={changed}
      busy={false}
      saved={saved}
      onDiscard={() => undefined}
    />,
  );
  expect(screen.getByRole("status")).toHaveTextContent(sentence);
  expect(screen.getByRole("button", { name: "Save changes" })).toHaveAttribute(
    "type",
    "submit",
  );
});

test("a save bar takes its own label and is held while busy", () => {
  render(
    <SaveBar
      changed
      busy
      saved={false}
      label="Save values"
      onDiscard={() => undefined}
    />,
  );
  expect(screen.getByRole("button", { name: "Save values" })).toHaveAttribute(
    "aria-disabled",
    "true",
  );
});

test("a save bar's button is the one filled button of its form", () => {
  const { container } = render(
    <form>
      <Button>Replace key</Button>
      <SaveBar
        changed={false}
        busy={false}
        saved={false}
        onDiscard={() => undefined}
      />
    </form>,
  );
  const filled = container.querySelectorAll("form .btn.primary");
  expect(filled).toHaveLength(1);
  expect(filled[0]).toHaveTextContent("Save changes");
});

test("a button with an icon shows it before its label", () => {
  render(<Button icon={<CheckIcon />}>Snooze</Button>);
  const button = screen.getByRole("button", { name: "Snooze" });
  const svg = button.querySelector("svg");
  expect(svg).not.toBeNull();
  expect(svg?.nextSibling?.textContent).toBe("Snooze");
  expect(button.firstChild).toBe(svg);
});

test("a select field is a label, the select and its hint and error", () => {
  render(
    <SelectField
      label="Security"
      value="ssl"
      options={[
        ["starttls", "STARTTLS"],
        ["ssl", "SSL/TLS"],
      ]}
      onChange={() => undefined}
      hint="How the connection is secured."
      error="Choose one."
    />,
  );
  const select = screen.getByLabelText("Security");
  expect(select.tagName).toBe("SELECT");
  expect(select).toHaveClass("select");
  expect(select).toHaveValue("ssl");
  expect(select).toHaveAttribute("aria-invalid", "true");
  expect(select).toHaveAccessibleDescription(
    "How the connection is secured. Choose one.",
  );
  expect(
    Array.from(select.querySelectorAll("option")).map((o) => [
      o.value,
      o.textContent,
    ]),
  ).toEqual([
    ["starttls", "STARTTLS"],
    ["ssl", "SSL/TLS"],
  ]);
  expect(
    select.compareDocumentPosition(screen.getByText("Choose one.")) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(selectsOutOfSystem()).toEqual([]);
});

test("a select field without a hint or an error describes nothing", () => {
  render(
    <SelectField
      label="Level"
      value="a"
      options={[["a", "A"]]}
      onChange={() => undefined}
    />,
  );
  const select = screen.getByLabelText("Level");
  expect(select).not.toHaveAttribute("aria-invalid");
  expect(select).not.toHaveAttribute("aria-describedby");
});

test("a select field reports the value chosen", () => {
  const seen: string[] = [];
  render(
    <SelectField
      label="Level"
      value="a"
      options={[
        ["a", "A"],
        ["b", "B"],
      ]}
      onChange={(value) => seen.push(value)}
    />,
  );
  fireEvent.change(screen.getByLabelText("Level"), { target: { value: "b" } });
  expect(seen).toEqual(["b"]);
});

test("a select set in a sentence is a pick inside its own box", () => {
  render(
    <>
      <label for="s">Status</label>
      <Select id="s" inline value="a" onChange={() => undefined}>
        <option value="a">open</option>
      </Select>
    </>,
  );
  expect(screen.getByLabelText("Status")).toHaveClass("pick");
  expect(selectsOutOfSystem()).toEqual([]);
});

test.each([
  "needs",
  "serious",
  "ongoing",
  "quiet",
  "aside",
  "resolved",
  "ok",
] as const)("a %s state is a mark and a word", (kind) => {
  const { container } = render(<State kind={kind}>Came back</State>);
  const state = screen.getByText("Came back");
  expect(state).toHaveClass("state", `s-${kind}`);
  const mark = container.querySelector(".mark");
  expect(mark?.parentElement).toBe(state);
  // The word says it; the mark only repeats it.
  expect(mark).toHaveAttribute("aria-hidden", "true");
  expect(mark).toBeEmptyDOMElement();
  expect(state).toHaveTextContent(/^Came back$/);
});

test("each kind of state has its own mark and colour in the stylesheet", () => {
  const css = style.replace(/\s+/g, " ");
  const colour: Record<string, string> = {
    needs: "--amber-ink",
    serious: "--red",
    ongoing: "--ink-2",
    quiet: "--ink-3",
    aside: "--ink-3",
    resolved: "--green",
    ok: "--green",
  };
  for (const [kind, token] of Object.entries(colour)) {
    expect(css, kind).toMatch(
      new RegExp(`\\.s-${kind}[^{>]*\\{ color: var\\(${token}\\); \\}`),
    );
  }
  // An amber disc, a red square, a filled disc, a ring, a dash, a green disc.
  expect(css).toMatch(/\.s-needs > \.mark \{[^}]*background: var\(--amber\);/);
  expect(css).toMatch(
    /\.s-serious > \.mark \{[^}]*border-radius: 2px;[^}]*background: var\(--red\);/,
  );
  expect(css).toMatch(/\.s-ongoing > \.mark \{[^}]*background: var\(--d3\);/);
  expect(css).not.toMatch(/\.s-quiet > \.mark \{[^}]*background/);
  expect(css).toMatch(/\.s-aside > \.mark \{[^}]*height: 2px;/);
  expect(css).toMatch(
    /\.s-resolved > \.mark, \.s-ok > \.mark \{[^}]*background: var\(--green\);/,
  );
});

test("the mark of what needs the owner pulses only when motion is welcome", () => {
  const css = style.replace(/\s+/g, " ");
  const at = css.indexOf("@media (prefers-reduced-motion: no-preference)");
  expect(at).toBeGreaterThan(0);
  expect(css.slice(at)).toMatch(/\.s-needs > \.mark \{ animation: pulse/);
  expect(css.slice(0, at)).not.toMatch(/animation: pulse/);
});

test("a state's text is rendered as text", () => {
  render(<State kind="needs">{"<b>db-1</b>"}</State>);
  expect(screen.getByText("<b>db-1</b>")).toBeInTheDocument();
  expect(document.querySelector("b")).toBeNull();
});

test("a segmented choice is a named group of toggles, one pressed", () => {
  const chosen: string[] = [];
  render(
    <Seg
      label="Period"
      value="7d"
      options={[
        ["24h", "24 hours"],
        ["7d", "7 days"],
        ["30d", "30 days"],
      ]}
      onChange={(value) => chosen.push(value)}
    />,
  );
  const group = screen.getByRole("group", { name: "Period" });
  expect(group).toHaveClass("seg");
  const buttons = within(group).getAllByRole("button");
  expect(buttons.map((b) => b.textContent)).toEqual([
    "24 hours",
    "7 days",
    "30 days",
  ]);
  expect(buttons.map((b) => b.getAttribute("aria-pressed"))).toEqual([
    "false",
    "true",
    "false",
  ]);
  for (const button of buttons)
    expect(button).toHaveAttribute("type", "button");
  fireEvent.click(screen.getByRole("button", { name: "30 days" }));
  // Pressing what is already chosen changes nothing.
  fireEvent.click(screen.getByRole("button", { name: "7 days" }));
  expect(chosen).toEqual(["30d"]);
});

test("a segmented choice that reads again says so when the pressed one is pressed", () => {
  const chosen: string[] = [];
  render(
    <Seg
      label="Period"
      value="1h"
      again
      options={[
        ["1h", "1 hour"],
        ["24h", "24 hours"],
      ]}
      onChange={(value) => chosen.push(value)}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "1 hour" }));
  fireEvent.click(screen.getByRole("button", { name: "24 hours" }));
  expect(chosen).toEqual(["1h", "24h"]);
});

test("a choice that cannot be made for now is disabled, and the others still work", () => {
  const chosen: string[] = [];
  render(
    <Seg
      label="What the cells show"
      value="trouble"
      options={[
        ["trouble", "Trouble"],
        ["volume", "Volume"],
      ]}
      off={["volume"]}
      onChange={(value) => chosen.push(value)}
    />,
  );
  const volume = screen.getByRole("button", { name: "Volume" });
  expect(volume).toBeDisabled();
  expect(screen.getByRole("button", { name: "Trouble" })).toBeEnabled();
  fireEvent.click(volume);
  expect(chosen).toEqual([]);
});

test("the segmented choice is a 44 px target on a touch screen and keeps its state when forced", () => {
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(
    /@media \(pointer: coarse\) \{[^@]*\.seg button \{ min-height: 44px; \}/,
  );
  expect(css).toMatch(
    /@media \(forced-colors: active\) \{[^@]*\.seg button\[aria-pressed="true"\](,[^{]*)? \{ forced-color-adjust: none; background: Highlight; color: HighlightText; \}/,
  );
  expect(css).toMatch(
    /\.seg button\[aria-pressed="true"\] \{ background: var\(--bg-raise\);/,
  );
});

test("tabs are a named navigation of links, the current one marked, each with its count", () => {
  window.history.replaceState(null, "", "/issues");
  render(
    <Tabs
      label="What to do"
      current="/issues?tab=ongoing"
      tabs={[
        { href: "/issues", label: "Needs you", count: 2, hot: true },
        { href: "/issues?tab=ongoing", label: "Ongoing", count: 1204 },
        { href: "/issues?tab=quiet", label: "Gone quiet", count: 0, hot: true },
        { href: "/issues?tab=aside", label: "Set aside" },
      ]}
    />,
  );
  const nav = screen.getByRole("navigation", { name: "What to do" });
  expect(nav).toHaveClass("tabs");
  const links = within(nav).getAllByRole("link");
  expect(links.map((l) => l.getAttribute("href"))).toEqual([
    "/issues",
    "/issues?tab=ongoing",
    "/issues?tab=quiet",
    "/issues?tab=aside",
  ]);
  expect(
    links.map((l) => l.getAttribute("aria-current")).filter(Boolean),
  ).toEqual(["page"]);
  expect(links[1]).toHaveAttribute("aria-current", "page");
  expect(links[0]?.querySelector(".n")).toHaveClass("hot");
  expect(links[0]?.querySelector(".n")).toHaveTextContent(/^2$/);
  // Counted as the hub's figures are written, and amber only for something.
  expect(links[1]?.querySelector(".n")).toHaveTextContent("1,204");
  expect(links[1]?.querySelector(".n")).not.toHaveClass("hot");
  expect(links[2]?.querySelector(".n")).not.toHaveClass("hot");
  expect(links[3]?.querySelector(".n")).toBeNull();
});

test("a tab opens its address without a reload", () => {
  window.history.replaceState(null, "", "/tuning");
  render(
    <Tabs
      label="Tuning"
      current="/tuning"
      tabs={[
        { href: "/tuning", label: "Suggestions" },
        { href: "/tuning/rules", label: "Ignore rules" },
      ]}
    />,
  );
  fireEvent.click(screen.getByRole("link", { name: "Ignore rules" }));
  expect(window.location.pathname).toBe("/tuning/rules");
});

test("the tabs scroll within themselves and are touch-sized on a touch screen", () => {
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(/\.tabs \{[^}]*overflow-x: auto;/);
  expect(css).toMatch(/\.tabs a \{[^}]*white-space: nowrap;/);
  expect(css).toMatch(
    /@media \(pointer: coarse\) \{ \.pillnav a,[^{]*\.tabs a,[^{]*\{ min-height: 44px; \}/,
  );
  expect(css).toMatch(
    /@media \(forced-colors: active\) \{[^@]*\.tabs a\[aria-current="page"\],[^{]*\{ forced-color-adjust: none; background: Highlight; color: HighlightText; \}/,
  );
});

// A row of tabs 300 px wide inside a window, holding tabs of 120 px each, laid
// out as a browser would, scrolled as far as the test sets.
function layTabs(width = 300, each = 120) {
  const tabs = (el: Element) => el.closest(".tabs");
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(
    function (this: HTMLElement) {
      return this.classList.contains("tabs") ? width : 0;
    },
  );
  vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockImplementation(
    function (this: HTMLElement) {
      return this.classList.contains("tabs")
        ? this.querySelectorAll("a").length * each
        : 0;
    },
  );
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(
    function (this: HTMLElement) {
      const row = tabs(this) as HTMLElement | null;
      if (row === this) return new DOMRect(0, 0, width, 40);
      if (row === null) return new DOMRect();
      const index = Array.from(row.querySelectorAll("a")).indexOf(
        this as HTMLAnchorElement,
      );
      return new DOMRect(index * each - row.scrollLeft, 0, each, 40);
    },
  );
}

afterEach(() => {
  vi.restoreAllMocks();
});

const FIVE: { href: string; label: string }[] = [
  { href: "/tuning", label: "Suggestions" },
  { href: "/tuning/facts", label: "Facts" },
  { href: "/tuning/rules", label: "Ignore rules" },
  { href: "/tuning/pins", label: "Pins" },
  { href: "/tuning/quiet", label: "Quiet hours" },
];

function row(): HTMLElement {
  return screen.getByRole("navigation", { name: "Tuning" });
}

test("a row of tabs too wide for its room brings the current one into view, when the page opens and when it changes", () => {
  layTabs();
  const view = render(
    <Tabs label="Tuning" current="/tuning/quiet" tabs={FIVE} />,
  );
  // The fifth, from 480 to 600, centred as far as the row goes.
  expect(row().scrollLeft).toBe(300);
  view.rerender(<Tabs label="Tuning" current="/tuning" tabs={FIVE} />);
  expect(row().scrollLeft).toBe(0);
});

test("a tab already in view does not move the row", () => {
  layTabs();
  const view = render(<Tabs label="Tuning" current="/tuning" tabs={FIVE} />);
  row().scrollLeft = 20;
  view.rerender(<Tabs label="Tuning" current="/tuning/facts" tabs={FIVE} />);
  expect(row().scrollLeft).toBe(20);
});

test("the row says at which edge it goes on, and says nothing when it fits", async () => {
  layTabs();
  const view = render(<Tabs label="Tuning" current="/tuning" tabs={FIVE} />);
  expect(row()).toHaveAttribute("data-more", "after");
  row().scrollLeft = 100;
  await act(() => {
    fireEvent.scroll(row());
  });
  expect(row()).toHaveAttribute("data-more", "both");
  row().scrollLeft = 300;
  await act(() => {
    fireEvent.scroll(row());
  });
  expect(row()).toHaveAttribute("data-more", "before");
  view.unmount();
  vi.restoreAllMocks();
  layTabs(1000);
  render(<Tabs label="Tuning" current="/tuning" tabs={FIVE} />);
  expect(row()).not.toHaveAttribute("data-more");
});

test("the row fades at the edge where it goes on, draws no scrollbar, and the page itself never scrolls sideways for it", () => {
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(
    /\.tabs \{[^}]*overflow-x: auto;[^}]*scrollbar-width: none;/,
  );
  expect(css).toMatch(/\.tabs::-webkit-scrollbar \{ display: none; \}/);
  expect(css).toMatch(
    /\.tabs\[data-more="after"\] \{ mask-image: linear-gradient\(to right, black calc\(100% - 32px\), transparent\); \}/,
  );
  expect(css).toMatch(
    /\.tabs\[data-more="before"\] \{ mask-image: linear-gradient\(to left, black calc\(100% - 32px\), transparent\); \}/,
  );
  expect(css).toMatch(
    /\.tabs\[data-more="both"\] \{ mask-image: linear-gradient\( ?to right, transparent, black 32px, black calc\(100% - 32px\), transparent ?\); \}/,
  );
  // A row in a grid or flex column would otherwise widen the page to fit it.
  expect(css).toMatch(/\.tabs \{[^}]*min-width: 0;/);
});

test("a held block is still shapes, hidden from a screen reader, which is told only that it is being read", () => {
  render(<Held words="Reading the rows." count={3} shape="row" />);
  const status = screen.getByRole("status");
  expect(status).toHaveTextContent("Reading the rows.");
  expect(status).toHaveClass("sr");
  const held = status.parentElement as HTMLElement;
  expect(held).toHaveAttribute("aria-busy", "true");
  expect(held).toHaveClass("held", "held-row");
  const shapes = held.querySelectorAll(".held-shape");
  expect(shapes).toHaveLength(3);
  for (const shape of shapes) {
    expect(shape).toHaveAttribute("aria-hidden", "true");
    expect(shape).toBeEmptyDOMElement();
  }
});

test("a held block without words says nothing at all", () => {
  const { container } = render(<Held count={2} shape="line" />);
  const held = container.querySelector(".held");
  expect(held).toHaveAttribute("aria-hidden", "true");
  expect(held).not.toHaveAttribute("aria-busy");
  expect(screen.queryByRole("status")).toBeNull();
});

test("held shapes do not move, and a forced palette still draws them", () => {
  const rules = style.match(/\.held[\w-]*[^{]*\{[^}]*\}/g) ?? [];
  expect(rules.length).toBeGreaterThan(0);
  for (const rule of rules) {
    expect(rule).not.toMatch(/animation|transition/);
  }
  expect(style).toMatch(
    /@media \(forced-colors: active\) \{[^@]*\.held-shape \{[^}]*GrayText/,
  );
});

test("a chip is a link, a pressed button or plain words", () => {
  const pressed: string[] = [];
  const { container } = render(
    <>
      <Chip href="/issues">47 problems</Chip>
      <Chip pressed onClick={() => pressed.push("fold")}>
        Fold repeats
      </Chip>
      <Chip pressed={false} onClick={() => undefined}>
        Errors only
      </Chip>
      <Chip onClick={() => undefined}>Clear</Chip>
      <Chip tone="amber">Needs you</Chip>
    </>,
  );
  const link = screen.getByRole("link", { name: "47 problems" });
  expect(link).toHaveClass("chip");
  expect(link).toHaveAttribute("href", "/issues");
  const on = screen.getByRole("button", { name: "Fold repeats" });
  expect(on).toHaveAttribute("aria-pressed", "true");
  expect(on).toHaveClass("on");
  expect(on).toHaveAttribute("type", "button");
  fireEvent.click(on);
  expect(pressed).toEqual(["fold"]);
  const off = screen.getByRole("button", { name: "Errors only" });
  expect(off).toHaveAttribute("aria-pressed", "false");
  expect(off).not.toHaveClass("on");
  expect(screen.getByRole("button", { name: "Clear" })).not.toHaveAttribute(
    "aria-pressed",
  );
  expect(container.querySelector("span.chip.amber")).toHaveTextContent(
    "Needs you",
  );
});

test("a chip keeps its words together, apart from a mark or a figure", () => {
  const { container } = render(
    <Chip>
      <CheckIcon />
      {16} times since <b>20:05</b>
    </Chip>,
  );
  const chip = container.querySelector(".chip");
  expect([...(chip?.children ?? [])].map((c) => c.tagName)).toEqual([
    "svg",
    "SPAN",
    "B",
  ]);
  expect(chip).toHaveTextContent("16 times since 20:05");
});

test("a chip cuts a name too long for its line and never widens it", () => {
  const rule = ruleFor(".chip");
  expect(rule).toMatch(/max-width:\s*100%/);
  expect(rule).toMatch(/min-width:\s*0/);
  expect(rule).toMatch(/overflow:\s*hidden/);
  // Whatever holds the words is what is cut, and an icon or a mark is not.
  const name = "a-service-with-a-name-far-too-long-for-its-line";
  const { container } = render(
    <Chip>
      <CheckIcon />
      <i class="mark" />
      Seen on
      <b>{name}</b>
      <span class="mono">{name}</span>
      <code>{name}</code>
    </Chip>,
  );
  const cuts = rulesMatching(/^\.chip > /).filter((r) =>
    /text-overflow:\s*ellipsis/.test(r.body),
  );
  expect(cuts).toHaveLength(1);
  expect(cuts[0]?.body).toMatch(/min-width:\s*0/);
  expect(cuts[0]?.body).toMatch(/overflow:\s*hidden/);
  expect(cuts[0]?.body).toMatch(/white-space:\s*nowrap/);
  const chip = container.querySelector(".chip");
  expect(
    [...(chip?.children ?? [])].map((child) => [
      child.tagName.toLowerCase(),
      child.matches(cuts[0]?.selectors.join(", ") ?? ""),
    ]),
  ).toEqual([
    ["svg", false],
    ["i", false],
    ["span", true],
    ["b", true],
    ["span", true],
    ["code", true],
  ]);
});

test("a pressed or a coloured chip keeps its own edge under the pointer", () => {
  const { container } = render(
    <>
      <Chip href="/issues">Plain</Chip>
      <Chip href="/issues" tone="amber">
        Needs you
      </Chip>
      <Chip onClick={() => undefined} tone="green">
        Settled
      </Chip>
      <Chip pressed onClick={() => undefined}>
        Fold repeats
      </Chip>
    </>,
  );
  const hover = rulesMatching(/\.chip.*:hover$/).filter((rule) =>
    /border-color/.test(rule.body),
  );
  expect(hover).toHaveLength(1);
  const resting = (hover[0]?.selectors ?? []).join(", ").replace(/:hover/g, "");
  expect(
    [...container.querySelectorAll(".chip")].map((c) => c.matches(resting)),
  ).toEqual([true, false, false, false]);
});

test("a round button is named by its label, since it holds only an icon", () => {
  const onClick = vi.fn();
  render(
    <>
      <RoundButton label="Close" onClick={onClick}>
        <svg aria-hidden="true" />
      </RoundButton>
      <RoundButton label="Later" glass>
        <svg aria-hidden="true" />
      </RoundButton>
      <RoundButton label="Jump" dialogOpen={false}>
        <svg aria-hidden="true" />
      </RoundButton>
    </>,
  );
  const close = screen.getByRole("button", { name: "Close" });
  expect(close).toHaveClass("round");
  expect(close).not.toHaveClass("glass");
  expect(close).toHaveAttribute("type", "button");
  fireEvent.click(close);
  expect(onClick).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("button", { name: "Later" })).toHaveClass(
    "round",
    "glass",
  );
  // One that opens a dialog says so, and whether it is open.
  expect(close).not.toHaveAttribute("aria-haspopup");
  const jump = screen.getByRole("button", { name: "Jump" });
  expect(jump).toHaveAttribute("aria-haspopup", "dialog");
  expect(jump).toHaveAttribute("aria-expanded", "false");
});

test("an emblem is plain, amber for what needs the owner, red for what is serious, and small in a row", () => {
  const { container } = render(
    <>
      <Emblem>
        <CheckIcon />
      </Emblem>
      <Emblem tone="amber" small>
        <CheckIcon />
      </Emblem>
      <Emblem tone="red">
        <CheckIcon />
      </Emblem>
    </>,
  );
  expect(
    [...container.querySelectorAll(".emblem")].map((e) => e.className),
  ).toEqual(["emblem", "emblem amber small", "emblem red"]);
  const red = ruleFor(".emblem.red");
  expect(red).toMatch(/background: var\(--red-wash\);/);
  expect(red).toMatch(
    /box-shadow: 0 0 0 1px color-mix\(in srgb, var\(--red\) 30%, transparent\);/,
  );
});

test("every control is a 44 px target on a touch screen, on a phone too", () => {
  const css = style.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ");
  const coarse = css
    .split("@media (pointer: coarse) {")
    .slice(1)
    .map((rest) => rest.slice(0, rest.indexOf("} }") + 1))
    .join(" ");
  for (const selector of [".btn", ".input", ".select"]) {
    expect(coarse, selector).toMatch(
      new RegExp(`(^|[ ,}])\\${selector}[^{}]*\\{ min-height: 44px;`),
    );
  }
  expect(coarse).toMatch(/\.round \{ width: 44px; height: 44px; \}/);
  // A later rule for a narrow window would win over the touch screen's.
  expect(css).not.toMatch(/[}{] \.btn \{ min-height: 40px; \}/);
});

test("a chip says that something is serious in red, and that it opens something", () => {
  render(
    <>
      <Chip tone="red">Out of reach</Chip>
      <Chip expanded controls="more" onClick={() => undefined}>
        Watching
      </Chip>
      <Chip expanded={false} onClick={() => undefined}>
        Judging
      </Chip>
    </>,
  );
  expect(screen.getByText("Out of reach").closest(".chip")).toHaveClass("red");
  expect(ruleFor(".chip.red")).toMatch(/color: var\(--red\);/);
  const open = screen.getByRole("button", { name: "Watching" });
  expect(open).toHaveAttribute("aria-expanded", "true");
  expect(open).toHaveAttribute("aria-controls", "more");
  expect(screen.getByRole("button", { name: "Judging" })).toHaveAttribute(
    "aria-expanded",
    "false",
  );
});

test("a round button that folds something says whether it is open", () => {
  render(
    <RoundButton label="Fold db-1" expanded>
      <span />
    </RoundButton>,
  );
  const fold = screen.getByRole("button", { name: "Fold db-1" });
  expect(fold).toHaveAttribute("aria-expanded", "true");
  expect(fold).not.toHaveAttribute("aria-haspopup");
});
