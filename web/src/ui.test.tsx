import { render, screen } from "@testing-library/preact";
import { expect, test } from "vitest";

import { Badge, Button, Panel, TextField } from "./ui";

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

test("a badge is a word and a panel is a titled section", () => {
  render(
    <Panel title="Sources" aside="3 sources">
      <Badge tone="ser">Unreachable</Badge>
    </Panel>,
  );
  const panel = screen.getByRole("region", { name: "Sources" });
  expect(panel).toHaveTextContent("3 sources");
  expect(screen.getByText("Unreachable")).toHaveClass("badge", "ser");
});
