import { act, fireEvent, render, screen } from "@testing-library/preact";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import css from "./style.css?raw";
import { rules, withoutBlocks } from "./test-helpers";
import { raiseToast, Toaster, useToast } from "./toast";

function Trigger(props: {
  message: string;
  undo?: () => void;
  announce?: boolean;
}) {
  const toast = useToast();
  return (
    <button
      type="button"
      onClick={() => {
        if (props.announce === undefined) toast(props.message, props.undo);
        else toast(props.message, props.undo, { announce: props.announce });
      }}
    >
      Go {props.message}
    </button>
  );
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

test("shows a message and hides it after five seconds", async () => {
  render(
    <>
      <Trigger message="Muted" />
      <Toaster />
    </>,
  );
  const region = document.querySelector(".toaster");
  expect(region).toHaveAttribute("aria-live", "polite");
  expect(region).toBeEmptyDOMElement();
  // One live region and no role of its own, so that the page's status
  // regions stay the only ones.
  expect(region).not.toHaveAttribute("role");
  fireEvent.click(screen.getByText("Go Muted"));
  expect(region).toHaveTextContent("Muted");
  expect(region?.querySelector("[role]")).toBeNull();
  await act(() => {
    vi.advanceTimersByTime(4900);
  });
  expect(region).toHaveTextContent("Muted");
  await act(() => {
    vi.advanceTimersByTime(200);
  });
  expect(region).toBeEmptyDOMElement();
});

test("offers Undo only when given one, and calls it once", () => {
  const undo = vi.fn();
  render(
    <>
      <Trigger message="Plain" />
      <Trigger message="Muted" undo={undo} />
      <Toaster />
    </>,
  );
  fireEvent.click(screen.getByText("Go Plain"));
  expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  fireEvent.click(screen.getByText("Go Muted"));
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(undo).toHaveBeenCalledTimes(1);
  // Taking it back closes the message, so it cannot be taken twice.
  expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
});

test("a second message replaces the first and restarts the clock", async () => {
  render(
    <>
      <Trigger message="First" />
      <Trigger message="Second" />
      <Toaster />
    </>,
  );
  const region = document.querySelector(".toaster");
  fireEvent.click(screen.getByText("Go First"));
  await act(() => {
    vi.advanceTimersByTime(3000);
  });
  fireEvent.click(screen.getByText("Go Second"));
  expect(region).toHaveTextContent("Second");
  expect(region).not.toHaveTextContent("First");
  await act(() => {
    vi.advanceTimersByTime(3000);
  });
  expect(region).toHaveTextContent("Second");
  await act(() => {
    vi.advanceTimersByTime(2100);
  });
  expect(region).toBeEmptyDOMElement();
});

test("announces its message by default", () => {
  render(
    <>
      <Trigger message="Copied" />
      <Toaster />
    </>,
  );
  fireEvent.click(screen.getByText("Go Copied"));
  expect(screen.getByText("Copied")).not.toHaveAttribute("aria-hidden");
});

test("hides its message from a screen reader when something else says it, and keeps Undo reachable", () => {
  const undo = vi.fn();
  render(
    <>
      <Trigger message="Muted" undo={undo} announce={false} />
      <Toaster />
    </>,
  );
  fireEvent.click(screen.getByText("Go Muted"));
  expect(screen.getByText("Muted")).toHaveAttribute("aria-hidden", "true");
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(undo).toHaveBeenCalledTimes(1);
});

function FixTrigger(props: { fix: (text: string) => Promise<string> }) {
  const toast = useToast();
  return (
    <button
      type="button"
      onClick={() => {
        toast("Resolved 1.", undefined, { fix: props.fix });
      }}
    >
      Go fix
    </button>
  );
}

test("what fixed it can be said from the toast, which stays while it is typed", async () => {
  const fix = vi.fn(() => Promise.resolve("Note kept."));
  render(
    <>
      <FixTrigger fix={fix} />
      <Toaster />
    </>,
  );
  fireEvent.click(screen.getByText("Go fix"));
  fireEvent.click(screen.getByRole("button", { name: "What fixed it?" }));
  const field = screen.getByRole("textbox", { name: "What fixed it" });
  expect(field).toHaveFocus();
  await act(() => {
    vi.advanceTimersByTime(10_000);
  });
  fireEvent.input(field, { target: { value: "Replaced the disk." } });
  fireEvent.click(screen.getByRole("button", { name: "Keep note" }));
  await act(async () => {
    await Promise.resolve();
  });
  expect(fix).toHaveBeenCalledWith("Replaced the disk.");
  expect(document.querySelector(".toaster")).toHaveTextContent("Note kept.");
});

test("escape leaves it unsaid", () => {
  const fix = vi.fn(() => Promise.resolve("Note kept."));
  render(
    <>
      <FixTrigger fix={fix} />
      <Toaster />
    </>,
  );
  fireEvent.click(screen.getByText("Go fix"));
  fireEvent.click(screen.getByRole("button", { name: "What fixed it?" }));
  fireEvent.keyDown(screen.getByRole("textbox", { name: "What fixed it" }), {
    key: "Escape",
  });
  expect(document.querySelector(".toaster")).toBeEmptyDOMElement();
  expect(fix).not.toHaveBeenCalled();
});

test("a message with an action stays until the action is used", async () => {
  const run = vi.fn();
  render(<Toaster />);
  await act(() => {
    raiseToast("A new version of Panoptes is ready.", undefined, {
      action: { label: "Reload", run },
    });
  });
  await act(() => {
    vi.advanceTimersByTime(60_000);
  });
  fireEvent.click(screen.getByRole("button", { name: "Reload" }));
  expect(run).toHaveBeenCalledOnce();
  expect(screen.queryByText("A new version of Panoptes is ready.")).toBeNull();
});

// The stylesheet as a phone's window has it, or outside any block: the bodies
// of the blocks asked for, one after another.
const PHONE = [...css.matchAll(/@media \(max-width: 820px\) \{([\s\S]*?)\n\}/g)]
  .map((block) => block[1] ?? "")
  .join("\n");
const WIDE = withoutBlocks(css.replace(/\/\*[\s\S]*?\*\//g, ""), "@media");

// One length of the rules that list exactly this selector: the last is the
// one that holds.
function px(selector: string, property: string, from = PHONE): number {
  const found = rules(from)
    .filter((rule) => rule.selectors.includes(selector))
    .flatMap((rule) => {
      const value = new RegExp(`(?:^|[\\s;])${property}:\\s*([^;]+);`).exec(
        rule.body,
      )?.[1];
      const length = /(\d+)px/.exec(value ?? "")?.[1];
      return length === undefined ? [] : [Number(length)];
    });
  const last = found.at(-1);
  if (last === undefined) throw new Error(`${selector} sets no ${property}`);
  return last;
}

test("on a phone a message stands clear of the bar of pages and of a screen's own bars", () => {
  const over = px(":root:has(.tabbar) .toaster", "bottom");
  expect(over).toBeGreaterThan(
    px(".tabbar", "bottom") + px(".tabbar", "height"),
  );
  expect(over).toBeGreaterThan(
    px(".actionbar", "bottom", WIDE) + px(".actionbar", "height", WIDE),
  );
  // The bar of unsaved changes is over the bar of pages, and a message over it.
  expect(
    px(":root:has(.actionbar.unsaved) .toaster", "bottom"),
  ).toBeGreaterThan(
    px(".actionbar.unsaved", "bottom", WIDE) + px(".actionbar", "height", WIDE),
  );
});

test("in a wide window a message stands clear of the bar of unsaved changes", () => {
  // A button of 38 px between the bar's 10 px above and below.
  expect(px(":root:has(.unsaved) .toaster", "bottom", WIDE)).toBeGreaterThan(
    px(".unsaved", "bottom", WIDE) + 58,
  );
});
