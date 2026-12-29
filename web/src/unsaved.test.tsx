import { fireEvent, render, screen, within } from "@testing-library/preact";
import { useState } from "preact/hooks";
import { expect, test, vi } from "vitest";

import { SaveBar } from "./save-bar";
import { fill, press, ruleFor } from "./test-helpers";
import { UnsavedProvider } from "./unsaved";

function Form(props: { name: string; busy?: boolean; onSave: () => void }) {
  const [value, setValue] = useState("a");
  return (
    <form
      aria-label={props.name}
      onSubmit={(event) => {
        event.preventDefault();
        props.onSave();
      }}
    >
      <input
        aria-label={`${props.name} field`}
        value={value}
        onInput={(event) => {
          setValue(event.currentTarget.value);
        }}
      />
      <SaveBar
        changed={value !== "a"}
        busy={props.busy ?? false}
        saved={false}
        onDiscard={() => {
          setValue("a");
        }}
      />
    </form>
  );
}

const nothing = () => undefined;

function bar(): HTMLElement | null {
  return screen.queryByRole("region", { name: "Unsaved changes" });
}

test("a page with two changed forms has one bar that saves them both", () => {
  const saved: string[] = [];
  render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={() => saved.push("alerts")} />
      <Form name="Digest" onSave={() => saved.push("digest")} />
    </UnsavedProvider>,
  );
  expect(bar()).toBeNull();
  fill("Alerts field", "ab");
  expect(bar()).toHaveTextContent("Changes are not saved yet");
  fill("Digest field", "ab");
  expect(bar()).toHaveTextContent("Changes in 2 forms are not saved yet");
  expect(screen.getAllByRole("button", { name: "Save" })).toHaveLength(1);
  press("Save");
  expect(saved).toEqual(["alerts", "digest"]);
});

test("only the forms that have changed are saved", () => {
  const saved: string[] = [];
  render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={() => saved.push("alerts")} />
      <Form name="Digest" onSave={() => saved.push("digest")} />
    </UnsavedProvider>,
  );
  fill("Digest field", "ab");
  press("Save");
  expect(saved).toEqual(["digest"]);
});

test("Discard puts every changed form back and the bar goes", () => {
  render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={nothing} />
      <Form name="Digest" onSave={nothing} />
    </UnsavedProvider>,
  );
  fill("Alerts field", "ab");
  fill("Digest field", "ab");
  press("Discard");
  expect(screen.getByLabelText("Alerts field")).toHaveValue("a");
  expect(screen.getByLabelText("Digest field")).toHaveValue("a");
  expect(bar()).toBeNull();
});

test("the bar is held while any form is busy", () => {
  const save = vi.fn();
  render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={save} />
      <Form name="Digest" busy onSave={save} />
    </UnsavedProvider>,
  );
  fill("Alerts field", "ab");
  for (const name of ["Discard", "Save"]) {
    expect(screen.getByRole("button", { name })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    press(name);
  }
  expect(save).not.toHaveBeenCalled();
  expect(screen.getByLabelText("Alerts field")).toHaveValue("ab");
});

test("the bar goes with the form that had the changes", () => {
  const view = render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={nothing} />
    </UnsavedProvider>,
  );
  fill("Alerts field", "ab");
  expect(bar()).not.toBeNull();
  view.rerender(
    <UnsavedProvider>
      <p>Another page</p>
    </UnsavedProvider>,
  );
  expect(bar()).toBeNull();
});

test("the focus goes back to the field when the bar goes from under it", () => {
  render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={nothing} />
    </UnsavedProvider>,
  );
  const field = screen.getByLabelText("Alerts field");
  field.focus();
  fill("Alerts field", "ab");
  // Through Discard to Save and back, as the keyboard goes.
  screen.getByRole("button", { name: "Discard" }).focus();
  screen.getByRole("button", { name: "Save" }).focus();
  screen.getByRole("button", { name: "Discard" }).focus();
  press("Discard");
  expect(field).toHaveFocus();
});

// A form with several fields and no submit button is not submitted by Enter.
test("a form keeps a submit button for Enter, off with nothing to save", () => {
  const save = vi.fn();
  render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={save} />
    </UnsavedProvider>,
  );
  const submit = screen
    .getByRole("form", { name: "Alerts" })
    .querySelector<HTMLButtonElement>('button[type="submit"]');
  expect(submit).toBeDisabled();
  expect(submit).not.toBeVisible();
  fill("Alerts field", "ab");
  expect(submit).toBeEnabled();
  fireEvent.click(submit as HTMLButtonElement);
  expect(save).toHaveBeenCalledOnce();
});

test.each([
  [false, false, ""],
  [true, false, ""],
  [false, true, "Saved."],
  [true, true, ""],
])(
  "under the page's bar a form changed %s and saved %s says %o",
  (changed, saved, said) => {
    render(
      <UnsavedProvider>
        <form aria-label="Caps">
          <SaveBar
            changed={changed}
            busy={false}
            saved={saved}
            onDiscard={nothing}
          />
        </form>
      </UnsavedProvider>,
    );
    const form = within(screen.getByRole("form", { name: "Caps" }));
    expect(form.getByRole("status").textContent).toBe(said);
    expect(form.queryByRole("button")).toBeNull();
  },
);

test("with no page listening a form keeps its own bar", () => {
  render(<Form name="Step" onSave={nothing} />);
  expect(
    screen.getByRole("button", { name: "Save changes" }),
  ).toBeInTheDocument();
  fill("Step field", "ab");
  expect(bar()).toBeNull();
});

test("the bar floats at the window's foot as a glass pill", () => {
  render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={nothing} />
    </UnsavedProvider>,
  );
  fill("Alerts field", "ab");
  expect(bar()).toHaveClass("glass", "unsaved");
  expect(bar()).not.toHaveClass("actionbar");
  expect(ruleFor(".unsaved")).toMatch(/position:\s*fixed;/);
  expect(ruleFor(".glass.unsaved")).toMatch(/border-radius:\s*999px;/);
});

test("on a phone the bar is the action bar", () => {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => ({
      matches: query === "(max-width: 820px)",
      media: query,
      addEventListener: nothing,
      removeEventListener: nothing,
    })),
  );
  render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={nothing} />
    </UnsavedProvider>,
  );
  fill("Alerts field", "ab");
  expect(bar()).toHaveClass("glass", "actionbar", "unsaved");
});
