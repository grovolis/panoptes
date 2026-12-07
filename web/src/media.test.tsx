import { act, render, screen } from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { matches, useMedia } from "./media";

function Probe(props: { query: string }) {
  return <p>{useMedia(props.query) ? "matched" : "not matched"}</p>;
}

// A window whose answer to one query can be changed, as by resizing it.
function stubWindow(query: string, initial: boolean) {
  let matched = initial;
  const listeners = new Set<() => void>();
  vi.stubGlobal(
    "matchMedia",
    vi.fn((asked: string) => ({
      get matches() {
        return asked === query && matched;
      },
      media: asked,
      addEventListener: (_: string, listener: () => void) => {
        listeners.add(listener);
      },
      removeEventListener: (_: string, listener: () => void) => {
        listeners.delete(listener);
      },
    })),
  );
  return {
    listeners,
    set(next: boolean) {
      matched = next;
      for (const listener of listeners) listener();
    },
  };
}

test("a window with no matchMedia matches nothing", () => {
  expect(matches("(max-width: 820px)")).toBe(false);
  render(<Probe query="(max-width: 820px)" />);
  expect(screen.getByText("not matched")).toBeInTheDocument();
});

test("the hook says whether the window matches, from the first render", () => {
  stubWindow("(max-width: 820px)", true);
  expect(matches("(max-width: 820px)")).toBe(true);
  expect(matches("(max-width: 1180px)")).toBe(false);
  render(<Probe query="(max-width: 820px)" />);
  expect(screen.getByText("matched")).toBeInTheDocument();
});

test("the hook follows the window as it changes, and stops listening when it is gone", async () => {
  const media = stubWindow("(max-width: 820px)", false);
  const view = render(<Probe query="(max-width: 820px)" />);
  expect(screen.getByText("not matched")).toBeInTheDocument();
  await act(() => {
    media.set(true);
  });
  expect(screen.getByText("matched")).toBeInTheDocument();
  await act(() => {
    view.unmount();
  });
  expect(media.listeners.size).toBe(0);
});
