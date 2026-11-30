import { act, render, screen, waitFor, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { clock } from "./format";
import {
  type MaintenanceWindow,
  MaintenanceLines,
  maintenanceHref,
  useMaintenance,
} from "./maintenance";
import { stubApi } from "./test-helpers";

const MIN = 60_000;
const NOW = new Date(2026, 10, 30, 12, 0).getTime();
const AT = new Date(2026, 10, 30, 11, 8).getTime();

function window_(
  overrides: Partial<MaintenanceWindow> = {},
): MaintenanceWindow {
  return {
    id: 3,
    start_ms: AT - MIN,
    end_ms: AT + 2 * MIN,
    holds_until_ms: AT + 25 * MIN,
    settled: true,
    events: [
      {
        kind: "container_restarted",
        words: "web restarted on alpha",
        source_id: 1,
        host: "alpha",
        at_ms: AT + MIN,
      },
      {
        kind: "docker_upgraded",
        words: "Docker upgraded on alpha",
        source_id: 1,
        host: "alpha",
        at_ms: AT,
      },
    ],
    more_events: 0,
    began: 41,
    stopped: 38,
    still: 3,
    words: "Docker upgraded on alpha",
    ...overrides,
  };
}

function lines(): HTMLElement[] {
  return Array.from(
    document.querySelectorAll<HTMLElement>(".maint-line:not(.maint-more)"),
  );
}

test("shows a settled window with counts and link", () => {
  render(<MaintenanceLines windows={[window_()]} now={NOW} />);
  const [line] = lines();
  expect(line).toHaveTextContent(
    "Docker upgraded on alpha at 11:08 · 41 issues began, 38 stopped. Show them",
  );
  expect(
    within(line as HTMLElement).getByRole("link", { name: "Show them" }),
  ).toHaveAttribute("href", "/issues?maintenance=3&group=none");
});

test("one issue is said in the singular", () => {
  render(
    <MaintenanceLines
      windows={[window_({ began: 1, stopped: 0 })]}
      now={NOW}
    />,
  );
  expect(lines()[0]).toHaveTextContent("· 1 issue began, 0 stopped.");
});

test("shows an open window that linked issues with its hold time", () => {
  // The hub lists only windows that linked an issue, so an open one listed
  // always has alerts to hold.
  render(
    <MaintenanceLines
      windows={[
        window_({
          settled: false,
          holds_until_ms: AT + 25 * MIN,
          began: 1,
          stopped: 0,
          still: 1,
        }),
      ]}
      now={NOW}
    />,
  );
  expect(lines()[0]).toHaveTextContent(
    "Docker upgraded on alpha at 11:08 · holding alerts until 11:33. Show them",
  );
});

test("the time is the lead event's, else the window's start", () => {
  render(
    <MaintenanceLines
      windows={[window_({ id: 4, events: [], words: "beta rebooted" })]}
      now={NOW}
    />,
  );
  expect(lines()[0]).toHaveTextContent(
    `beta rebooted at ${clock(AT - MIN, NOW)} ·`,
  );
});

test("the time is the earliest event's, whichever leads the words", () => {
  render(
    <MaintenanceLines
      windows={[
        window_({
          events: [
            {
              kind: "docker_upgraded",
              words: "Docker upgraded on alpha",
              source_id: 1,
              host: "alpha",
              at_ms: AT + 5 * MIN,
            },
            {
              kind: "container_restarted",
              words: "web restarted on alpha",
              source_id: 1,
              host: "alpha",
              at_ms: AT,
            },
          ],
        }),
      ]}
      now={NOW}
    />,
  );
  expect(lines()[0]).toHaveTextContent("Docker upgraded on alpha at 11:08 ·");
});

test("past five windows the rest are counted on one quiet line", () => {
  render(
    <MaintenanceLines
      windows={[1, 2, 3, 4, 5, 6, 7].map((id) => window_({ id }))}
      now={NOW}
    />,
  );
  expect(lines()).toHaveLength(5);
  expect(document.querySelector(".maint-more")).toHaveTextContent(
    "And 2 more maintenance windows.",
  );
});

test("one window past five is said in the singular, and five need no count", () => {
  const six = render(
    <MaintenanceLines
      windows={[1, 2, 3, 4, 5, 6].map((id) => window_({ id }))}
      now={NOW}
    />,
  );
  expect(document.querySelector(".maint-more")).toHaveTextContent(
    "And 1 more maintenance window.",
  );
  six.unmount();
  render(
    <MaintenanceLines
      windows={[1, 2, 3, 4, 5].map((id) => window_({ id }))}
      now={NOW}
    />,
  );
  expect(document.querySelector(".maint-more")).toBeNull();
});

test("renders a host name with markup as text", () => {
  render(
    <MaintenanceLines
      windows={[window_({ words: "Docker upgraded on <b>alpha</b>" })]}
      now={NOW}
    />,
  );
  expect(document.querySelector(".maint-line b")).toBeNull();
  expect(lines()[0]).toHaveTextContent("Docker upgraded on <b>alpha</b> at");
});

test("nothing is drawn without a window", () => {
  const { container } = render(<MaintenanceLines windows={[]} now={NOW} />);
  expect(container).toBeEmptyDOMElement();
});

test("each window is a line, newest first as the hub gives them", () => {
  render(
    <MaintenanceLines
      windows={[window_({ id: 5 }), window_({ id: 3 })]}
      now={NOW}
    />,
  );
  expect(
    lines().map((l) => within(l).getByRole("link").getAttribute("href")),
  ).toEqual([maintenanceHref(5), maintenanceHref(3)]);
});

function Reader() {
  const windows = useMaintenance();
  return <MaintenanceLines windows={windows} now={NOW} />;
}

test("reads the last day's windows, again on focus, and keeps them through a failure", async () => {
  const fetched = stubApi({
    "GET /api/maintenance": [
      { body: { windows: [window_()] } },
      { status: 500, body: { detail: "No." } },
    ],
  });
  render(<Reader />);
  await waitFor(() => {
    expect(lines()).toHaveLength(1);
  });
  expect(fetched.calls[0]?.path).toBe("/api/maintenance?hours=24");
  void act(() => {
    window.dispatchEvent(new Event("focus"));
  });
  await waitFor(() => {
    expect(fetched.to("GET /api/maintenance")).toHaveLength(2);
  });
  expect(screen.getByRole("link", { name: "Show them" })).toBeInTheDocument();
});
