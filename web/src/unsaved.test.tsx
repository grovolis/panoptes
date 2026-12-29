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
  inTurn,
  unanswered,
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
const STALE = "The hub did not answer, so this page may be out of date.";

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

test("a page that cannot be read again in time says so, lets the next save go, and can be asked again", async () => {
  vi.useFakeTimers();
  const alerts = slow();
  const save = vi.fn(done);
  const signals: AbortSignal[] = [];
  const read = vi.fn((signal: AbortSignal): Promise<unknown> => {
    signals.push(signal);
    return signals.length === 1 ? new Promise(nothing) : done();
  });
  leaveSaving(alerts);
  openReading({ read, onSave: save });
  await alerts.take();
  fill("Digest field", "cd");
  press("Save");
  await pass(29_999);
  expect(save).not.toHaveBeenCalled();
  await pass(2);
  expect(signals[0]?.aborted).toBe(true);
  expect(save.mock.calls).toEqual([["cd"]]);
  press("Discard");
  expect(place()).toHaveTextContent(STALE);
  press("Try again");
  await pass(1);
  expect(read).toHaveBeenCalledTimes(2);
  expect(place()).toBeEmptyDOMElement();
});

test("a page with nothing drawn yet says for itself that it could not be read", async () => {
  vi.useFakeTimers();
  const alerts = slow();
  leaveSaving(alerts);
  openReading({ read: () => new Promise(nothing), drawn: false });
  await alerts.take();
  await pass(30_001);
  expect(place()).toBeEmptyDOMElement();
});

const AGAIN = "Reading the settings again…";

test("a page says that it is being read again for as long as a save waits for it", async () => {
  vi.useFakeTimers();
  const alerts = slow();
  const save = vi.fn(done);
  leaveSaving(alerts);
  openReading({ read: () => new Promise(nothing), onSave: save });
  await alerts.take();
  await pass(1);
  expect(place()).toHaveTextContent(AGAIN);
  fill("Digest field", "cd");
  press("Save");
  await pass(29_000);
  expect(bar()).toHaveTextContent(AGAIN);
  expect(save).not.toHaveBeenCalled();
  await pass(1_000);
  expect(place()).not.toHaveTextContent(AGAIN);
  expect(save).toHaveBeenCalledOnce();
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

test("Discard on a page that may be old reads it again", async () => {
  const alerts = slow();
  const read = vi
    .fn<() => Promise<unknown>>(done)
    .mockRejectedValueOnce(new Error("refused"));
  leaveSaving(alerts);
  openReading({ read });
  await alerts.take();
  await screen.findByRole("button", { name: "Try again" });
  fill("Digest field", "cd");
  expect(bar()).toHaveTextContent("it may be out of date.");
  press("Discard");
  await waitFor(() => {
    expect(place()).toBeEmptyDOMElement();
  });
  expect(read).toHaveBeenCalledTimes(2);
});

const MISSED = "The hub did not answer, so an earlier change may not be saved.";

// A form whose save is given up, as `changeInTime` tells the queue.
function leaveUnanswered() {
  const alerts = slow();
  const view = oneForm("Alerts", async (value) => {
    await alerts.save(value);
    unanswered();
  });
  fill("Alerts field", "ab");
  press("Save");
  view.unmount();
  return alerts;
}

test("a change given up after its page was left is told on whichever page is open, until it is dismissed", async () => {
  const alerts = leaveUnanswered();
  // No page is open as it is given up.
  await alerts.take();
  await act(nothing);
  const first = oneForm("Digest", done);
  expect(place()).toHaveTextContent(MISSED);
  fill("Digest field", "cd");
  expect(bar()).toHaveTextContent(MISSED);
  press("Discard");
  first.unmount();
  const second = oneForm("Digest", done);
  expect(place()).toHaveTextContent(MISSED);
  press("Dismiss");
  expect(place()).toBeEmptyDOMElement();
  second.unmount();
  oneForm("Digest", done);
  expect(place()).toBeEmptyDOMElement();
});

test("a change given up is not told to the next session", async () => {
  const alerts = leaveUnanswered();
  await alerts.take();
  forgetKept();
  oneForm("Digest", done);
  expect(place()).toBeEmptyDOMElement();
});

test("after a change given up its page is read again before the next change goes", async () => {
  const order: string[] = [];
  openReading({
    read: () => {
      order.push("read");
      return done();
    },
    onSave: () => {
      order.push("first");
      unanswered();
      return done();
    },
  });
  fill("Digest field", "cd");
  press("Save");
  void inTurn(() => {
    order.push("second");
    return done();
  });
  await waitFor(() => {
    expect(order).toEqual(["first", "read", "second"]);
  });
  // The form is there to say it.
  expect(place()).not.toHaveTextContent(MISSED);
});
