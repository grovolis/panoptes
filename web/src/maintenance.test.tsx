import { act, render, screen, waitFor } from "@testing-library/preact";
import { expect, test } from "vitest";

import { type MaintenanceWindow, useMaintenance } from "./maintenance";
import { stubApi } from "./test-helpers";

const MIN = 60_000;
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

function Reader() {
  const windows = useMaintenance();
  return (
    <ul>
      {windows.map((w) => (
        <li key={w.id}>{w.words}</li>
      ))}
    </ul>
  );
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
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
  });
  expect(fetched.calls[0]?.path).toBe("/api/maintenance?hours=24");
  void act(() => {
    window.dispatchEvent(new Event("focus"));
  });
  await waitFor(() => {
    expect(fetched.to("GET /api/maintenance")).toHaveLength(2);
  });
  expect(screen.getByRole("listitem")).toHaveTextContent(
    "Docker upgraded on alpha",
  );
});
