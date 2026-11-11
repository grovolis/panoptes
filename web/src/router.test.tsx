import { act, fireEvent, render, screen } from "@testing-library/preact";
import { expect, test } from "vitest";

import { Link, match, navigate, usePath } from "./router";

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
