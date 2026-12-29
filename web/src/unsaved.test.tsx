import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { useState } from "preact/hooks";
import { expect, test, vi } from "vitest";

import { forgetKept } from "./kept";
import { SaveBar } from "./save-bar";
import { barReleased, fill, press, ruleFor } from "./test-helpers";
import {
  inTimeOrStop,
  inTurn,
  UnsavedProvider,
  useReadAfterChanges,
} from "./unsaved";

type Save = () => Promise<void>;

function Form(props: {
  name: string;
  busy?: boolean;
  onSave: (value: string) => Promise<void>;
}) {
  const [value, setValue] = useState("a");
  return (
    <form aria-label={props.name}>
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
        onSave={() => props.onSave(value)}
        onDiscard={() => {
          setValue("a");
        }}
      />
    </form>
  );
}

// A save that is on its way until the test settles it.
function slow() {
  let taken: () => void = nothing;
  let refused: () => void = nothing;
  const save = vi.fn<(value: string) => Promise<void>>(
    () =>
      new Promise<void>((resolve, reject) => {
        taken = resolve;
        refused = () => {
          reject(new Error("refused"));
        };
      }),
  );
  return {
    save,
    take: () =>
      act(() => {
        taken();
      }),
    refuse: () =>
      act(() => {
        refused();
      }),
  };
}

// As the browser submits a form when Enter is pressed in one of its fields.
function enter(name: string) {
  const button = screen
    .getByRole("form", { name })
    .querySelector<HTMLButtonElement>('button[type="submit"]');
  fireEvent.click(button as HTMLButtonElement);
}

const nothing = () => undefined;
const done: Save = () => Promise.resolve();

function bar(): HTMLElement | null {
  return screen.queryByRole("region", { name: "Unsaved changes" });
}

test("a page with two changed forms has one bar that saves them both", async () => {
  const saved: string[] = [];
  render(
    <UnsavedProvider>
      <Form
        name="Alerts"
        onSave={() => {
          saved.push("alerts");
          return done();
        }}
      />
      <Form
        name="Digest"
        onSave={() => {
          saved.push("digest");
          return done();
        }}
      />
    </UnsavedProvider>,
  );
  expect(bar()).toBeNull();
  fill("Alerts field", "ab");
  expect(bar()).toHaveTextContent("Changes are not saved yet");
  fill("Digest field", "ab");
  expect(bar()).toHaveTextContent("Changes in 2 forms are not saved yet");
  expect(screen.getAllByRole("button", { name: "Save" })).toHaveLength(1);
  press("Save");
  await waitFor(() => {
    expect(saved).toEqual(["alerts", "digest"]);
  });
});

test("only the forms that have changed are saved", () => {
  const saved: string[] = [];
  render(
    <UnsavedProvider>
      <Form
        name="Alerts"
        onSave={() => {
          saved.push("alerts");
          return done();
        }}
      />
      <Form
        name="Digest"
        onSave={() => {
          saved.push("digest");
          return done();
        }}
      />
    </UnsavedProvider>,
  );
  fill("Digest field", "ab");
  press("Save");
  expect(saved).toEqual(["digest"]);
});

test("Discard puts every changed form back and the bar goes", () => {
  render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={done} />
      <Form name="Digest" onSave={done} />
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
  const save = vi.fn(done);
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
      <Form name="Alerts" onSave={done} />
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
      <Form name="Alerts" onSave={done} />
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
  const save = vi.fn(done);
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
            onSave={done}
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

function twoForms(
  alerts: ReturnType<typeof slow>,
  digest: ReturnType<typeof slow>,
) {
  const view = render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={alerts.save} />
      <Form name="Digest" onSave={digest.save} />
    </UnsavedProvider>,
  );
  fill("Alerts field", "ab");
  fill("Digest field", "cd");
  return view;
}

test("the bar saves one form at a time, and is held until the last is settled", async () => {
  const [alerts, digest] = [slow(), slow()];
  twoForms(alerts, digest);
  press("Save");
  expect(alerts.save).toHaveBeenCalledOnce();
  await act(nothing);
  expect(digest.save).not.toHaveBeenCalled();
  const button = screen.getByRole("button", { name: "Save" });
  expect(button).toHaveAttribute("aria-disabled", "true");
  await alerts.take();
  expect(digest.save).toHaveBeenCalledOnce();
  expect(button).toHaveAttribute("aria-disabled", "true");
  await digest.take();
  await barReleased();
  expect(alerts.save).toHaveBeenCalledOnce();
  expect(digest.save).toHaveBeenCalledOnce();
});

test("a form that fails to save still lets the next one go", async () => {
  const [alerts, digest] = [slow(), slow()];
  twoForms(alerts, digest);
  press("Save");
  await alerts.refuse();
  expect(digest.save).toHaveBeenCalledOnce();
});

test("Enter in a form waits for the one being saved, and sends what it then holds, once", async () => {
  const [alerts, digest] = [slow(), slow()];
  twoForms(alerts, digest);
  enter("Alerts");
  enter("Digest");
  enter("Digest");
  await act(nothing);
  expect(alerts.save).toHaveBeenCalledOnce();
  expect(digest.save).not.toHaveBeenCalled();
  fill("Digest field", "cde");
  await alerts.take();
  await digest.take();
  expect(digest.save.mock.calls).toEqual([["cde"]]);
});

test("a form waiting its turn is saved though its page is left", async () => {
  const [alerts, digest] = [slow(), slow()];
  const view = twoForms(alerts, digest);
  press("Save");
  view.rerender(
    <UnsavedProvider>
      <p>Another page</p>
    </UnsavedProvider>,
  );
  await alerts.take();
  expect(digest.save.mock.calls).toEqual([["cd"]]);
});

// An empty region in the page's grid would leave a gap at the page's foot.
test("the bar's live region is always there and takes no room", () => {
  const { container } = render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={done} />
    </UnsavedProvider>,
  );
  const region = container.querySelector('div[aria-live="polite"]');
  expect(region).toBeEmptyDOMElement();
  expect(region).toHaveClass("unsaved-place");
  expect(ruleFor(".unsaved-place")).toMatch(/position:\s*absolute;/);
});

test("the bar floats at the window's foot as a glass pill", () => {
  render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={done} />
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
      <Form name="Alerts" onSave={done} />
    </UnsavedProvider>,
  );
  fill("Alerts field", "ab");
  expect(bar()).toHaveClass("glass", "actionbar", "unsaved");
});

function oneForm(name: string, onSave: (value: string) => Promise<void>) {
  return render(
    <UnsavedProvider>
      <Form name={name} onSave={onSave} />
    </UnsavedProvider>,
  );
}

test("a page mounted anew sends its save after those the page before it left waiting", async () => {
  const [alerts, digest] = [slow(), slow()];
  const later = vi.fn(done);
  const view = twoForms(alerts, digest);
  press("Save");
  view.unmount();
  oneForm("Digest", later);
  fill("Digest field", "ef");
  press("Save");
  await act(nothing);
  expect(later).not.toHaveBeenCalled();
  await alerts.take();
  expect(digest.save.mock.calls).toEqual([["cd"]]);
  expect(later).not.toHaveBeenCalled();
  await digest.take();
  await waitFor(() => {
    expect(later.mock.calls).toEqual([["ef"]]);
  });
});

test("what is still waiting when the session ends is never sent, and holds up nothing of the next", async () => {
  const [alerts, digest] = [slow(), slow()];
  const next = vi.fn(done);
  const view = twoForms(alerts, digest);
  press("Save");
  view.unmount();
  forgetKept();
  oneForm("Digest", next);
  fill("Digest field", "ef");
  press("Save");
  expect(next.mock.calls).toEqual([["ef"]]);
  await alerts.take();
  expect(digest.save).not.toHaveBeenCalled();
});

const SAVING = "Saving an earlier change…";
const STOPPED =
  "The hub did not answer, so a change may not be saved. Reload to see what the hub has.";

// A page's form over a read of its own, as each settings page has.
function Reading(props: {
  read: (signal: AbortSignal) => Promise<unknown>;
  drawn?: boolean;
  onSave?: (value: string) => Promise<void>;
}) {
  useReadAfterChanges(props.read, () => props.drawn ?? true);
  return <Form name="Digest" onSave={props.onSave ?? done} />;
}

function openReading(props: Parameters<typeof Reading>[0]) {
  return render(
    <UnsavedProvider>
      <Reading {...props} />
    </UnsavedProvider>,
  );
}

function place(): HTMLElement {
  return document.querySelector(".unsaved-place") as HTMLElement;
}

function leaveSaving(alerts: ReturnType<typeof slow>) {
  const view = oneForm("Alerts", alerts.save);
  fill("Alerts field", "ab");
  press("Save");
  view.unmount();
}

function pass(ms: number) {
  return act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

test("a page opened over an earlier page's save says that it waits for it", async () => {
  const alerts = slow();
  const read = vi.fn(done);
  leaveSaving(alerts);
  openReading({ read });
  expect(place()).toHaveAttribute("aria-live", "polite");
  // The place is heard as it is; a status within it would be said twice.
  expect(within(place()).queryByRole("status")).toBeNull();
  expect(place()).toHaveTextContent(SAVING);
  // What is typed meanwhile can be saved, after it.
  fill("Digest field", "cd");
  expect(bar()).toHaveTextContent(SAVING);
  press("Discard");
  expect(place()).toHaveTextContent(SAVING);
  expect(read).not.toHaveBeenCalled();
  await alerts.take();
  await waitFor(() => {
    expect(place()).toBeEmptyDOMElement();
  });
  expect(read).toHaveBeenCalledOnce();
});

test("a page's own change is not told as an earlier one", async () => {
  const own = slow();
  openReading({ read: done, onSave: own.save });
  fill("Digest field", "cd");
  press("Save");
  await act(nothing);
  expect(bar()).toHaveTextContent("Changes are not saved yet");
  await own.take();
  await barReleased();
  press("Discard");
  const mine = slow();
  void inTurn(() => mine.save(""));
  await act(nothing);
  expect(place()).toBeEmptyDOMElement();
  await mine.take();
});

const AGAIN = "Reading the settings again…";

test("a page says that it is being read again, and with no answer in 30 seconds the saves stop", async () => {
  vi.useFakeTimers();
  const alerts = slow();
  const save = vi.fn(done);
  let signal: AbortSignal | undefined;
  leaveSaving(alerts);
  openReading({
    read: (own) => {
      signal = own;
      return new Promise(nothing);
    },
    onSave: save,
  });
  await alerts.take();
  await pass(1);
  expect(place()).toHaveTextContent(AGAIN);
  fill("Digest field", "cd");
  press("Save");
  await pass(29_000);
  expect(bar()).toHaveTextContent(AGAIN);
  await pass(1_000);
  expect(signal?.aborted).toBe(true);
  expectStopped();
  await pass(60_000);
  expect(save).not.toHaveBeenCalled();
});

test("a page that is refused its read again says so, and not that the hub was silent", async () => {
  const alerts = slow();
  const read = vi
    .fn<() => Promise<unknown>>(done)
    .mockRejectedValueOnce(new Error("refused"));
  leaveSaving(alerts);
  openReading({ read });
  await alerts.take();
  await waitFor(() => {
    expect(place()).toHaveTextContent(
      "This page could not be read again, so it may be out of date.",
    );
  });
  press("Try again");
  await waitFor(() => {
    expect(place()).toBeEmptyDOMElement();
  });
  expect(read).toHaveBeenCalledTimes(2);
});

test("a page with nothing drawn yet says for itself that it could not be read", async () => {
  const alerts = slow();
  const read = vi.fn(() => Promise.reject(new Error("refused")));
  leaveSaving(alerts);
  openReading({ read, drawn: false });
  await alerts.take();
  await waitFor(() => {
    expect(place()).toBeEmptyDOMElement();
  });
  expect(read).toHaveBeenCalledOnce();
});

// A save the hub never answers.
const silent = () => inTimeOrStop(() => new Promise<void>(nothing));

function expectStopped() {
  expect(screen.getByRole("alert")).toHaveTextContent(STOPPED);
  expect(screen.getByRole("button", { name: "Reload" })).toBeInTheDocument();
  expect(bar()).toBeNull();
  expect(place()).toBeEmptyDOMElement();
}

test("a save with no answer in 30 seconds stops the saves, those waiting and those asked for since", async () => {
  vi.useFakeTimers();
  const [digest, other] = [vi.fn(done), vi.fn(done)];
  render(
    <UnsavedProvider>
      <Form name="Alerts" onSave={silent} />
      <Form name="Digest" onSave={digest} />
      <Form name="Volume" onSave={other} />
    </UnsavedProvider>,
  );
  fill("Alerts field", "ab");
  fill("Digest field", "cd");
  press("Save");
  await pass(29_999);
  expect(screen.queryByRole("alert")).toBeNull();
  await pass(1);
  expectStopped();
  fill("Volume field", "ef");
  expectStopped();
  enter("Volume");
  void inTurn(other);
  await pass(60_000);
  expect(digest).not.toHaveBeenCalled();
  expect(other).not.toHaveBeenCalled();
  // What was typed is left as it is.
  expect(screen.getByLabelText("Digest field")).toHaveValue("cd");
});

test("a save answered at 29 seconds stops nothing", async () => {
  vi.useFakeTimers();
  const digest = vi.fn(done);
  render(
    <UnsavedProvider>
      <Form
        name="Alerts"
        onSave={() =>
          inTimeOrStop(
            () =>
              new Promise<void>((resolve) => {
                setTimeout(resolve, 29_000);
              }),
          )
        }
      />
      <Form name="Digest" onSave={digest} />
    </UnsavedProvider>,
  );
  fill("Alerts field", "ab");
  fill("Digest field", "cd");
  press("Save");
  await pass(29_001);
  expect(digest).toHaveBeenCalledOnce();
  await pass(60_000);
  expect(screen.queryByRole("alert")).toBeNull();
});

test("the stop is told on the page opened before the time is up, and on any opened after", async () => {
  vi.useFakeTimers();
  const view = oneForm("Alerts", silent);
  fill("Alerts field", "ab");
  press("Save");
  view.unmount();
  const read = vi.fn(done);
  const second = openReading({ read });
  await pass(30_000);
  expectStopped();
  second.unmount();
  const save = vi.fn(done);
  oneForm("Volume", save);
  expectStopped();
  fill("Volume field", "ef");
  enter("Volume");
  await pass(60_000);
  expect(save).not.toHaveBeenCalled();
  expect(read).not.toHaveBeenCalled();
});

test("Reload loads the page again", async () => {
  vi.useFakeTimers();
  oneForm("Alerts", silent);
  fill("Alerts field", "ab");
  press("Save");
  await pass(30_000);
  const reload = vi.fn();
  vi.stubGlobal("location", { reload });
  press("Reload");
  expect(reload).toHaveBeenCalledOnce();
});

test("a save of a session that has ended stops nothing of the next", async () => {
  vi.useFakeTimers();
  const view = oneForm("Alerts", silent);
  fill("Alerts field", "ab");
  press("Save");
  view.unmount();
  forgetKept();
  const save = vi.fn(done);
  oneForm("Digest", save);
  await pass(30_000);
  expect(screen.queryByRole("alert")).toBeNull();
  fill("Digest field", "cd");
  press("Save");
  expect(save).toHaveBeenCalledOnce();
});

// A narrow phone wraps a note to more lines than the action bar's fixed height
// holds.
test("a bar of words alone grows with them", () => {
  const note = ruleFor(".unsaved.unsaved-note");
  expect(note).toMatch(/(^|[^-])height:\s*auto;/);
  expect(note).toMatch(/min-height:\s*62px;/);
});
