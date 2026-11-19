import { fireEvent, render, screen } from "@testing-library/preact";
import { expect, test } from "vitest";

import { ClockIcon } from "./icons";
import style from "./style.css?raw";
import {
  Button,
  Fact,
  GoLink,
  Panel,
  SaveBar,
  Select,
  SelectField,
  State,
  TextField,
} from "./ui";
import { selectsOutOfSystem } from "./test-helpers";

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

test("a panel is a titled section", () => {
  render(
    <Panel title="Sources" aside="3 sources">
      <p>db-1</p>
    </Panel>,
  );
  const panel = screen.getByRole("region", { name: "Sources" });
  expect(panel).toHaveTextContent("3 sources");
  expect(panel).toHaveTextContent("db-1");
});

test.each(["down", "worse", "new", "quiet", "done"] as const)(
  "a %s state is a hidden mark and a word",
  (mark) => {
    const { container } = render(<State mark={mark}>Unreachable</State>);
    const state = container.querySelector("span.state");
    expect(state).toHaveTextContent("Unreachable");
    const shape = state?.querySelector("span.mark");
    expect(shape).toHaveClass("mark", mark);
    expect(shape).toHaveAttribute("aria-hidden", "true");
    expect(shape).toBeEmptyDOMElement();
  },
);

test("a state's word is text, never markup", () => {
  render(<State mark="new">{"<b>db-1</b>"}</State>);
  expect(screen.getByText("<b>db-1</b>")).toBeInTheDocument();
});

test("a fact is a tag with no mark", () => {
  const { container } = render(
    <>
      <Fact>Muted</Fact>
      <Fact sent>Alert sent 13:12</Fact>
    </>,
  );
  const [muted, sent] = container.querySelectorAll("span.fact");
  expect(muted).toHaveTextContent("Muted");
  expect(muted).not.toHaveClass("sent");
  expect(sent).toHaveClass("fact", "sent");
  expect(container.querySelector(".mark")).toBeNull();
});

test.each([
  [false, false, "Nothing has changed yet."],
  [true, false, "You have unsaved changes."],
  [false, true, "Saved."],
  [true, true, "You have unsaved changes."],
])("a save bar changed %s and saved %s says %s", (changed, saved, sentence) => {
  render(<SaveBar changed={changed} busy={false} saved={saved} />);
  expect(screen.getByRole("status")).toHaveTextContent(sentence);
  expect(screen.getByRole("button", { name: "Save changes" })).toHaveAttribute(
    "type",
    "submit",
  );
});

test("a save bar takes its own label and is held while busy", () => {
  render(<SaveBar changed busy saved={false} label="Save values" />);
  expect(screen.getByRole("button", { name: "Save values" })).toHaveAttribute(
    "aria-disabled",
    "true",
  );
});

test("a save bar's button is the one filled button of its form", () => {
  const { container } = render(
    <form>
      <Button>Replace key</Button>
      <SaveBar changed={false} busy={false} saved={false} />
    </form>,
  );
  const filled = container.querySelectorAll("form .btn.primary");
  expect(filled).toHaveLength(1);
  expect(filled[0]).toHaveTextContent("Save changes");
});

test("a panel is a surface", () => {
  render(
    <Panel title="Sources">
      <p>Body</p>
    </Panel>,
  );
  const panel = screen.getByRole("region", { name: "Sources" });
  expect(panel).toHaveClass("panel", "surface");
  expect(panel).not.toHaveClass("card");
});

test("a button with an icon shows it before its label", () => {
  render(<Button icon={<ClockIcon />}>Snooze</Button>);
  const button = screen.getByRole("button", { name: "Snooze" });
  const svg = button.querySelector("svg");
  expect(svg).not.toBeNull();
  expect(svg?.nextSibling?.textContent).toBe("Snooze");
  expect(button.firstChild).toBe(svg);
});

test("a go link is a link named by its label, its chevron hidden", () => {
  render(<GoLink href="/issues">All issues</GoLink>);
  const link = screen.getByRole("link", { name: "All issues" });
  expect(link).toHaveAttribute("href", "/issues");
  expect(link).toHaveClass("go");
  const chevron = link.querySelector("svg");
  expect(chevron).not.toBeNull();
  expect(chevron?.closest("[aria-hidden='true']")).not.toBeNull();
});

test("the go link is quiet text, with a focus ring and a 44 px target on touch", () => {
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(/\.go \{[^}]*color: var\(--ink2\)/);
  expect(css).toMatch(/\.go \{[^}]*font-size: var\(--t-13\)/);
  expect(css).toMatch(/\.go \{[^}]*font-weight: 500/);
  expect(css).toMatch(/\.go:hover \{[^}]*color: var\(--ink\)/);
  expect(css).toMatch(
    /\.go:focus-visible \{[^}]*outline: 2px solid var\(--focus\)/,
  );
  const coarse = /@media \(pointer: coarse\) \{ \.go \{[^}]*min-height: 44px/;
  expect(css).toMatch(coarse);
  // A rule more specific than .go would beat the touch size.
  const others = [...css.matchAll(/([^{}@]*\.go\b[^{}]*) \{([^}]*)\}/g)]
    .map((m) => [m[1]?.trim() ?? "", m[2] ?? ""] as const)
    .filter(([sel, body]) => sel !== ".go" && /min-height|height/.test(body));
  expect(others).toEqual([]);
  expect(css).toMatch(
    /@media \(forced-colors: active\) \{[^@]*\.go \{[^}]*color: LinkText/,
  );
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
