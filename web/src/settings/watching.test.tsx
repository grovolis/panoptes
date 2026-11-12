import { render, screen } from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import { authState, fill, healthy, press, stubApi } from "../test-helpers";

const pipeline = {
  values: { interval_seconds: 300, min_level: 30, escalation_multiple: 5 },
  defaults: { interval_seconds: 300, min_level: 30, escalation_multiple: 5 },
  bounds: {
    interval_seconds: [30, 86400],
    min_level: [10, 50],
    escalation_multiple: [1, 1000],
  },
  after_restart: ["interval_seconds"],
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
  await screen.findByLabelText("Seconds between runs");
  return fetched;
}

test("watching form shows bounds and field errors from a 422", async () => {
  const fetched = await openWatching({
    "PATCH /api/settings/pipeline": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: {
          interval_seconds: "Must be a whole number from 30 to 86400.",
        },
      },
    },
  });
  const interval = screen.getByLabelText("Seconds between runs");
  expect(interval).toHaveAttribute("type", "number");
  expect(interval).toHaveAttribute("min", "30");
  expect(interval).toHaveAttribute("max", "86400");
  expect(interval).toHaveValue(300);
  expect(screen.getAllByText(/Default 300/).length).toBeGreaterThan(0);
  expect(
    screen.getByText(/applies after the hub restarts/i),
  ).toBeInTheDocument();

  const level = screen.getByLabelText("Lowest log level to look at");
  expect(level.tagName).toBe("SELECT");
  expect(
    Array.from(level.querySelectorAll("option")).map((o) => o.textContent),
  ).toEqual(["Debug", "Info", "Warning", "Error", "Critical"]);
  expect(level).toHaveValue("30");

  fill("Seconds between runs", "5");
  press("Save settings");

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Some settings are not valid.",
  );
  const message = screen.getByText("Must be a whole number from 30 to 86400.");
  expect(message).toBeInTheDocument();
  expect(interval).toHaveAttribute("aria-invalid", "true");
  expect(interval.getAttribute("aria-describedby")).toContain(message.id);
  expect(fetched.to("PATCH /api/settings/pipeline")[0]?.body).toEqual({
    interval_seconds: 5,
    min_level: 30,
    escalation_multiple: 5,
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
  expect(await screen.findByText("Settings saved.")).toBeInTheDocument();
  expect(screen.getByLabelText("Lowest log level to look at")).toHaveValue(
    "40",
  );
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("an empty field is sent as missing so that the server names it", async () => {
  const fetched = await openWatching({
    "PATCH /api/settings/pipeline": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: { escalation_multiple: "Must be a number from 1 to 1000." },
      },
    },
  });
  fill("Rate, as a multiple of normal, at which an issue gets worse", "");
  press("Save settings");
  expect(
    await screen.findByText("Must be a number from 1 to 1000."),
  ).toBeInTheDocument();
  expect(
    (
      fetched.to("PATCH /api/settings/pipeline")[0]?.body as Record<
        string,
        unknown
      >
    ).escalation_multiple,
  ).toBeNull();
});

test("the triage level is a choice of levels and a switch is left out of the form", async () => {
  const fetched = await openWatching({
    "GET /api/settings/pipeline": {
      body: {
        values: {
          ...pipeline.values,
          triage_min_level: 30,
          triage_first_sightings: false,
        },
        defaults: {
          ...pipeline.defaults,
          triage_min_level: 30,
          triage_first_sightings: false,
        },
        bounds: { ...pipeline.bounds, triage_min_level: [10, 50] },
        after_restart: ["interval_seconds"],
      },
    },
    "PATCH /api/settings/pipeline": { body: pipeline },
  });
  const level = screen.getByLabelText("Lowest log level sent to the model");
  expect(level.tagName).toBe("SELECT");
  expect(level).toHaveValue("30");
  press("Save settings");
  expect(await screen.findByText("Settings saved.")).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/pipeline")[0]?.body).toEqual({
    interval_seconds: 300,
    min_level: 30,
    escalation_multiple: 5,
    triage_min_level: 30,
  });
});

function fireSelect(label: string, value: string) {
  const select = screen.getByLabelText(label);
  (select as HTMLSelectElement).value = value;
  select.dispatchEvent(new Event("change", { bubbles: true }));
  select.dispatchEvent(new Event("input", { bubbles: true }));
}
