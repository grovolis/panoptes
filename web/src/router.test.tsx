import { act, fireEvent, render, screen } from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { Link, match, navigate, usePath, useQuery } from "./router";

test("match reads parameters and refuses other shapes", () => {
  expect(match("/issues/:id", "/issues/42")).toEqual({ id: "42" });
  expect(match("/issues/:id", "/issues")).toBeNull();
  expect(match("/issues/:id", "/issues/42/more")).toBeNull();
  expect(match("/issues/:id", "/logs/42")).toBeNull();
  expect(match("/issues", "/issues")).toEqual({});
  expect(match("/issues", "/issues/")).toEqual({});
  expect(match("/", "/")).toEqual({});
  expect(match("/issues/:id", "/issues/a%20b")).toEqual({ id: "a b" });
  // A malformed escape names no page rather than breaking the app.
  expect(match("/issues/:id", "/issues/%E0%A4%A")).toBeNull();
});

function Where() {
  const path = usePath();
  return (
    <>
      <p data-testid="path">{path}</p>
      <Link href="/logs">Logs</Link>
    </>
  );
}

test("Link navigates without a reload and keeps modified clicks", () => {
  render(<Where />);
  expect(screen.getByTestId("path")).toHaveTextContent("/");
  const link = screen.getByRole("link", { name: "Logs" });
  expect(link).toHaveAttribute("href", "/logs");

  // A click with a modifier opens a tab or a window, so it is left to the
  // browser. jsdom cannot open one, so the click is stopped once the link has
  // let it through.
  const leftAlone: boolean[] = [];
  const record = (event: Event) => {
    leftAlone.push(!event.defaultPrevented);
    event.preventDefault();
  };
  window.addEventListener("click", record);
  for (const modifier of ["ctrlKey", "metaKey", "shiftKey", "altKey"]) {
    fireEvent.click(link, { [modifier]: true });
  }
  fireEvent.click(link, { button: 1 });
  window.removeEventListener("click", record);
  expect(leftAlone).toEqual([true, true, true, true, true]);
  expect(window.location.pathname).toBe("/");

  expect(fireEvent.click(link)).toBe(false);
  expect(window.location.pathname).toBe("/logs");
  expect(screen.getByTestId("path")).toHaveTextContent("/logs");
});

test("navigate pushes or replaces, and the back button is followed", async () => {
  render(<Where />);
  const before = window.history.length;
  await act(() => {
    navigate("/issues");
  });
  expect(window.history.length).toBe(before + 1);
  expect(screen.getByTestId("path")).toHaveTextContent("/issues");
  await act(() => {
    navigate("/learning", { replace: true });
  });
  expect(window.history.length).toBe(before + 1);
  expect(screen.getByTestId("path")).toHaveTextContent("/learning");

  window.history.replaceState(null, "", "/settings");
  await act(() => {
    fireEvent.popState(window);
  });
  expect(screen.getByTestId("path")).toHaveTextContent("/settings");
});

test("navigate scrolls to the top of a new page, not for a new query", async () => {
  const scrollTo = vi.fn();
  vi.stubGlobal("scrollTo", scrollTo);
  render(<Where />);
  await act(() => {
    navigate("/issues");
  });
  expect(scrollTo).toHaveBeenCalledExactlyOnceWith(0, 0);
  await act(() => {
    navigate("/issues?status=resolved");
  });
  await act(() => {
    navigate("/issues?status=all", { replace: true });
  });
  expect(scrollTo).toHaveBeenCalledOnce();
  await act(() => {
    navigate("/logs", { replace: true });
  });
  expect(scrollTo).toHaveBeenCalledTimes(2);
});

function Query() {
  const query = useQuery();
  return (
    <>
      <p data-testid="stream">{query.get("stream") ?? "none"}</p>
      <Link href="/logs?stream=7&from=1#top">Window</Link>
      <Link href="/logs">Plain</Link>
      <Link href="/export.txt" download>
        Download
      </Link>
      <Link href="/elsewhere" target="_blank">
        Elsewhere
      </Link>
    </>
  );
}

test("Link keeps the query and the hash, and useQuery follows them", () => {
  render(<Query />);
  expect(screen.getByTestId("stream")).toHaveTextContent("none");
  fireEvent.click(screen.getByRole("link", { name: "Window" }));
  expect(window.location.pathname).toBe("/logs");
  expect(window.location.search).toBe("?stream=7&from=1");
  expect(window.location.hash).toBe("#top");
  expect(screen.getByTestId("stream")).toHaveTextContent("7");

  // The same path without the query is another address.
  expect(fireEvent.click(screen.getByRole("link", { name: "Plain" }))).toBe(
    false,
  );
  expect(window.location.search).toBe("");
  expect(screen.getByTestId("stream")).toHaveTextContent("none");
});

test("Link leaves a download or another window to the browser", () => {
  render(<Query />);
  const leftAlone: boolean[] = [];
  const record = (event: Event) => {
    leftAlone.push(!event.defaultPrevented);
    event.preventDefault();
  };
  window.addEventListener("click", record);
  fireEvent.click(screen.getByRole("link", { name: "Download" }));
  fireEvent.click(screen.getByRole("link", { name: "Elsewhere" }));
  window.removeEventListener("click", record);
  expect(leftAlone).toEqual([true, true]);
  expect(window.location.pathname).toBe("/");
});

test("the hook's cleanup does not read the window, which Preact may run after the page is gone", async () => {
  const { unmount } = render(<Where />);
  const page = globalThis.window;
  // As jsdom's teardown leaves it, with Preact's deferred cleanups still to run.
  Reflect.deleteProperty(globalThis, "window");
  try {
    // act flushes the cleanups Preact would run after the next paint.
    await act(() => {
      unmount();
    });
  } finally {
    Object.defineProperty(globalThis, "window", {
      value: page,
      configurable: true,
      writable: true,
    });
  }
});
