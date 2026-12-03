import { render } from "@testing-library/preact";
import { useEffect } from "preact/hooks";
import { expect, test } from "vitest";

// Preact runs a passive effect's cleanup after the next paint. Should that
// paint fall after a file's last test, the cleanup runs once jsdom has gone.
const cleaned: string[] = [];

function Watched({ name }: { name: string }) {
  useEffect(
    () => () => {
      cleaned.push(name);
    },
    [name],
  );
  return null;
}

test("a test left mounted", () => {
  render(<Watched name="left mounted" />);
});

test("a test that unmounts by hand", () => {
  const { unmount } = render(<Watched name="unmounted by hand" />);
  unmount();
});

test("both cleanups ran before the next test began", () => {
  expect(cleaned).toEqual(["left mounted", "unmounted by hand"]);
});
