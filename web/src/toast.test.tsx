import { act, fireEvent, render, screen } from "@testing-library/preact";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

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

function ReasonTrigger(props: { reason: (text: string) => Promise<string> }) {
  const toast = useToast();
  return (
    <button
      type="button"
      onClick={() => {
        toast("Resolved 1.", undefined, { reason: props.reason });
      }}
    >
      Go reason
    </button>
  );
}

test("a reason can be added from the toast, which stays while it is typed", async () => {
  const reason = vi.fn(() => Promise.resolve("Reason kept."));
  render(
    <>
      <ReasonTrigger reason={reason} />
      <Toaster />
    </>,
  );
  fireEvent.click(screen.getByText("Go reason"));
  fireEvent.click(screen.getByRole("button", { name: "Add a reason" }));
  const field = screen.getByRole("textbox", { name: "Reason" });
  expect(field).toHaveFocus();
  await act(() => {
    vi.advanceTimersByTime(10_000);
  });
  fireEvent.input(field, { target: { value: "Replaced the disk." } });
  fireEvent.click(screen.getByRole("button", { name: "Keep reason" }));
  await act(async () => {
    await Promise.resolve();
  });
  expect(reason).toHaveBeenCalledWith("Replaced the disk.");
  expect(document.querySelector(".toaster")).toHaveTextContent("Reason kept.");
});

test("escape leaves the reason unsaid", () => {
  const reason = vi.fn(() => Promise.resolve("Reason kept."));
  render(
    <>
      <ReasonTrigger reason={reason} />
      <Toaster />
    </>,
  );
  fireEvent.click(screen.getByText("Go reason"));
  fireEvent.click(screen.getByRole("button", { name: "Add a reason" }));
  fireEvent.keyDown(screen.getByRole("textbox", { name: "Reason" }), {
    key: "Escape",
  });
  expect(document.querySelector(".toaster")).toBeEmptyDOMElement();
  expect(reason).not.toHaveBeenCalled();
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
