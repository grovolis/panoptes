import { render, screen } from "@testing-library/preact";
import { expect, test } from "vitest";

import { Button, Fact, Panel, State, TextField } from "./ui";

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
