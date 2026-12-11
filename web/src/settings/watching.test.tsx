import { render, screen, waitFor } from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import { keep } from "../kept";
import {
  authState,
  fill,
  healthy,
  press,
  saveSentence,
  selectsOutOfSystem,
  stubApi,
} from "../test-helpers";

const pipeline = {
  values: { resolve_after_hours: 24, min_level: 30, escalation_min_count: 5 },
  defaults: { resolve_after_hours: 24, min_level: 30, escalation_min_count: 5 },
  bounds: {
    resolve_after_hours: [1, 720],
    min_level: [10, 50],
    escalation_min_count: [1, 1000],
  },
  after_restart: ["resolve_after_hours"],
};

async function openWatching(extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({ signed_in: true }),
    "GET /api/settings/pipeline": { body: pipeline },
    ...extra,
  });
  window.history.replaceState(null, "", "/settings/watching");
  render(<App />);
  await screen.findByLabelText(
    "Longest wait, in hours without an event, before an issue is resolved",
  );
  return fetched;
}

test("watching form shows bounds and field errors from a 422", async () => {
  const fetched = await openWatching({
    "PATCH /api/settings/pipeline": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: {
          resolve_after_hours: "Must be a whole number from 1 to 720.",
        },
      },
    },
  });
  const interval = screen.getByLabelText(
    "Longest wait, in hours without an event, before an issue is resolved",
  );
  expect(interval).toHaveAttribute("type", "number");
  expect(interval).toHaveAttribute("min", "1");
  expect(interval).toHaveAttribute("max", "720");
  expect(interval).toHaveValue(24);
  expect(document.querySelectorAll("select.select").length).toBeGreaterThan(0);
  expect(selectsOutOfSystem()).toEqual([]);
  expect(screen.getAllByText(/Default 24/).length).toBeGreaterThan(0);
  expect(
    screen.getByText(/applies after the hub restarts/i),
  ).toBeInTheDocument();

  const level = screen.getByLabelText("Lowest log level to look at");
  expect(level.tagName).toBe("SELECT");
  expect(
    Array.from(level.querySelectorAll("option")).map((o) => o.textContent),
  ).toEqual(["Debug", "Info", "Warning", "Error", "Critical"]);
  expect(level).toHaveValue("30");

  fill(
    "Longest wait, in hours without an event, before an issue is resolved",
    "5000",
  );
  press("Save settings");

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Some settings are not valid.",
  );
  const message = screen.getByText("Must be a whole number from 1 to 720.");
  expect(message).toBeInTheDocument();
  expect(interval).toHaveAttribute("aria-invalid", "true");
  expect(interval.getAttribute("aria-describedby")).toContain(message.id);
  expect(fetched.to("PATCH /api/settings/pipeline")[0]?.body).toEqual({
    resolve_after_hours: 5000,
    min_level: 30,
    escalation_min_count: 5,
  });
});

test("a saved change is confirmed and its errors are cleared", async () => {
  await openWatching({
    "PATCH /api/settings/pipeline": {
      body: {
        ...pipeline,
        values: { ...pipeline.values, min_level: 40 },
      },
    },
  });
  fireSelect("Lowest log level to look at", "40");
  press("Save settings");
  await waitFor(() => {
    expect(saveSentence("Save settings")).toBe("Saved.");
  });
  expect(screen.getByLabelText("Lowest log level to look at")).toHaveValue(
    "40",
  );
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("the save bar says whether anything has changed", async () => {
  await openWatching({
    "PATCH /api/settings/pipeline": {
      body: { ...pipeline, values: { ...pipeline.values, min_level: 40 } },
    },
  });
  expect(saveSentence("Save settings")).toBe("Nothing has changed yet.");
  fireSelect("Lowest log level to look at", "40");
  await waitFor(() => {
    expect(saveSentence("Save settings")).toBe("You have unsaved changes.");
  });
  press("Save settings");
  await waitFor(() => {
    expect(saveSentence("Save settings")).toBe("Saved.");
  });
  fill(
    "Longest wait, in hours without an event, before an issue is resolved",
    "48",
  );
  expect(saveSentence("Save settings")).toBe("You have unsaved changes.");
});

test("an empty field is sent as missing so that the server names it", async () => {
  const fetched = await openWatching({
    "PATCH /api/settings/pipeline": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: {
          escalation_min_count: "Must be a whole number from 1 to 1000.",
        },
      },
    },
  });
  fill("Fewest events before an issue can get worse", "");
  press("Save settings");
  expect(
    await screen.findByText("Must be a whole number from 1 to 1000."),
  ).toBeInTheDocument();
  expect(
    (
      fetched.to("PATCH /api/settings/pipeline")[0]?.body as Record<
        string,
        unknown
      >
    ).escalation_min_count,
  ).toBeNull();
});

test("the days a gone container is remembered are set after the keeping periods", async () => {
  await openWatching({
    "GET /api/settings/pipeline": {
      body: {
        values: {
          ...pipeline.values,
          keep_digests_days: 365,
          keep_gone_days: 7,
        },
        defaults: {
          ...pipeline.defaults,
          keep_digests_days: 365,
          keep_gone_days: 7,
        },
        bounds: {
          ...pipeline.bounds,
          keep_digests_days: [30, 3650],
          keep_gone_days: [1, 365],
        },
        after_restart: [],
      },
    },
  });
  const days = screen.getByLabelText(
    "Forget a container that is gone after (days)",
  );
  expect(days).toHaveValue(7);
  expect(days).toHaveAttribute("min", "1");
  expect(days).toHaveAttribute("max", "365");
  expect(screen.getByText("Default 7. From 1 to 365.")).toBeInTheDocument();
  expect(
    screen.getByLabelText("Keep digests (days)").compareDocumentPosition(days) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

test("the settings a volume preset sets are neither shown nor sent", async () => {
  const fetched = await openWatching({
    "GET /api/settings/pipeline": {
      body: {
        values: {
          ...pipeline.values,
          triage_min_level: 30,
          interval_seconds: 300,
          triage_first_sightings: false,
        },
        defaults: {
          ...pipeline.defaults,
          triage_min_level: 30,
          interval_seconds: 300,
          triage_first_sightings: false,
        },
        bounds: {
          ...pipeline.bounds,
          triage_min_level: [10, 50],
          interval_seconds: [30, 86400],
        },
        after_restart: [],
      },
    },
    "PATCH /api/settings/pipeline": { body: pipeline },
  });
  expect(
    screen.queryByLabelText("Lowest log level sent to the model"),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByLabelText("Seconds between runs"),
  ).not.toBeInTheDocument();
  expect(
    screen.getByText(/The settings a volume preset sets are on/),
  ).toBeInTheDocument();
  press("Save settings");
  await waitFor(() => {
    expect(saveSentence("Save settings")).toBe("Saved.");
  });
  expect(fetched.to("PATCH /api/settings/pipeline")[0]?.body).toEqual({
    resolve_after_hours: 24,
    min_level: 30,
    escalation_min_count: 5,
  });
});

test("Home Assistant's settings are shown, the label as text", async () => {
  const homeAssistant = {
    values: {
      ...pipeline.values,
      first_read_entries: 500,
      ha_expected_offline_label: "expected_offline",
    },
    defaults: {
      ...pipeline.defaults,
      first_read_entries: 500,
      ha_expected_offline_label: "expected_offline",
    },
    bounds: { ...pipeline.bounds, first_read_entries: [50, 5000] },
    lengths: { ha_expected_offline_label: [1, 60] },
    after_restart: [],
  };
  const fetched = await openWatching({
    "GET /api/settings/pipeline": { body: homeAssistant },
    "PATCH /api/settings/pipeline": { body: homeAssistant },
  });
  const entries = screen.getByLabelText(
    "Home Assistant log entries to read the first time",
  );
  expect(entries).toHaveAttribute("type", "number");
  expect(entries).toHaveValue(500);
  const label = screen.getByLabelText(
    "Home Assistant label of devices expected to be offline",
  );
  expect(label).toHaveAttribute("type", "text");
  expect(label).toHaveValue("expected_offline");
  expect(
    screen.getByText("Default expected_offline. From 1 to 60 characters."),
  ).toBeInTheDocument();

  fill("Home Assistant label of devices expected to be offline", "away");
  press("Save settings");
  await waitFor(() => {
    expect(saveSentence("Save settings")).toBe("Saved.");
  });
  expect(fetched.to("PATCH /api/settings/pipeline")[0]?.body).toEqual({
    resolve_after_hours: 24,
    min_level: 30,
    escalation_min_count: 5,
    first_read_entries: 500,
    ha_expected_offline_label: "away",
  });
});

function fireSelect(label: string, value: string) {
  const select = screen.getByLabelText(label);
  (select as HTMLSelectElement).value = value;
  select.dispatchEvent(new Event("change", { bubbles: true }));
  select.dispatchEvent(new Event("input", { bubbles: true }));
}

test("draws the settings this session last read while it reads again", async () => {
  keep("/api/settings/pipeline", pipeline);
  await openWatching({ "GET /api/settings/pipeline": { hang: true } });
});
