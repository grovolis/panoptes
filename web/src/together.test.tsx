import { act, render, screen } from "@testing-library/preact";
import { useState } from "preact/hooks";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { Together, TOGETHER_MS, useLanded, useTogether } from "./together";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
});

afterEach(() => {
  vi.useRealTimers();
});

function Gate(props: { subject: string; ready: boolean }) {
  const shown = useTogether(props.subject, props.ready);
  return <p>{shown ? "shown" : "waiting"}</p>;
}

test("a gate opens once what it waits for has landed, and stays open", () => {
  const view = render(<Gate subject="a" ready={false} />);
  expect(screen.getByText("waiting")).toBeInTheDocument();
  view.rerender(<Gate subject="a" ready />);
  expect(screen.getByText("shown")).toBeInTheDocument();
  // A read of it afresh does not take the subject away again.
  view.rerender(<Gate subject="a" ready={false} />);
  expect(screen.getByText("shown")).toBeInTheDocument();
});

test("a gate opens at once when everything is already known", () => {
  render(<Gate subject="a" ready />);
  expect(screen.getByText("shown")).toBeInTheDocument();
});

test("a slow read holds the gate only so long", async () => {
  render(<Gate subject="a" ready={false} />);
  await act(() => {
    vi.advanceTimersByTime(TOGETHER_MS - 1);
  });
  expect(screen.getByText("waiting")).toBeInTheDocument();
  await act(() => {
    vi.advanceTimersByTime(1);
  });
  expect(screen.getByText("shown")).toBeInTheDocument();
});

test("another subject waits again", async () => {
  const view = render(<Gate subject="a" ready />);
  view.rerender(<Gate subject="b" ready={false} />);
  expect(screen.getByText("waiting")).toBeInTheDocument();
  // The time the first one waited does not count for the next.
  await act(() => {
    vi.advanceTimersByTime(TOGETHER_MS - 1);
  });
  expect(screen.getByText("waiting")).toBeInTheDocument();
});

let land: Record<string, () => void> = {};

function Part(props: { name: string }) {
  const [ready, setReady] = useState(false);
  land[props.name] = () => {
    setReady(true);
  };
  useLanded(ready);
  return (
    <section>
      <h3>{props.name}</h3>
      {ready && <p>{`${props.name} read`}</p>}
    </section>
  );
}

function Known() {
  useLanded(true);
  return <section>Known</section>;
}

test("the parts of a pane appear together, the waiting in their place", async () => {
  land = {};
  render(
    <Together subject="host-1" waiting={<p>Reading</p>}>
      <Part name="Reach" />
      <Part name="Changes" />
    </Together>,
  );
  // Out of the page's flow, but drawn, so that each starts its read.
  expect(screen.getByText("Reading")).toBeVisible();
  expect(screen.getByText("Reach")).not.toBeVisible();
  await act(() => {
    land.Reach?.();
  });
  expect(screen.getByText("Reach read")).not.toBeVisible();
  expect(screen.getByText("Reading")).toBeVisible();
  await act(() => {
    land.Changes?.();
  });
  expect(screen.getByText("Reach read")).toBeVisible();
  expect(screen.getByText("Changes read")).toBeVisible();
  expect(screen.queryByText("Reading")).toBeNull();
});

test("parts already known are drawn at once, with no waiting", () => {
  render(
    <Together subject="host-1" waiting={<p>Reading</p>}>
      <Known />
      <section>Plain</section>
    </Together>,
  );
  expect(screen.getByText("Known")).toBeVisible();
  expect(screen.getByText("Plain")).toBeVisible();
  expect(screen.queryByText("Reading")).toBeNull();
});

test("another subject's parts wait again for their own reads", async () => {
  land = {};
  const view = render(
    <Together subject="host-1" waiting={<p>Reading</p>}>
      <Known />
    </Together>,
  );
  expect(screen.queryByText("Reading")).toBeNull();
  view.rerender(
    <Together subject="host-2" waiting={<p>Reading</p>}>
      <Part name="Reach" />
    </Together>,
  );
  await act(() => undefined);
  expect(screen.getByText("Reading")).toBeVisible();
  await act(() => {
    land.Reach?.();
  });
  expect(screen.getByText("Reach read")).toBeVisible();
});
