import {
  act,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "../app";
import { keep } from "../kept";
import { press, signedInRoutes, stubApi } from "../test-helpers";

const ON = {
  state: "on",
  reason: null,
  sentence: null,
  preset: "anthropic",
  model: "test-model",
  priced: true,
  last_error: null,
};
const NO_PROVIDER = {
  ...ON,
  state: "off",
  reason: "no_provider",
  sentence: "No model provider is set up, so Panoptes runs without the model.",
  preset: null,
  model: null,
};

async function openDryRun(
  dryRun: boolean,
  model: object = ON,
  extra: Parameters<typeof stubApi>[0] = {},
) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/settings/spend": { body: { model } },
      "GET /api/settings/model": { body: { dry_run: dryRun } },
      "PATCH /api/settings/model": (call) => ({
        body: { dry_run: (call.body as { dry_run: boolean }).dry_run },
      }),
      ...extra,
    }),
  );
  window.history.replaceState(null, "", "/settings/dry-run");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Dry run" });
  await screen.findByLabelText("Dry run");
  return fetched;
}

test("turns dry run on", async () => {
  const fetched = await openDryRun(false);
  const box = screen.getByLabelText("Dry run");
  expect(box).not.toBeChecked();
  fireEvent.click(box);
  expect(await screen.findByText("Dry run is on.")).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    dry_run: true,
  });
  expect(box).toBeChecked();
});

test("turns dry run off", async () => {
  const fetched = await openDryRun(true);
  const box = screen.getByLabelText("Dry run");
  expect(box).toBeChecked();
  fireEvent.click(box);
  expect(await screen.findByText("Dry run is off.")).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    dry_run: false,
  });
});

test("says what it does and does not do", async () => {
  await openDryRun(false);
  expect(
    screen.getByText(
      "Each run builds the requests it would send to the model, after redaction and with the privacy level applied, and writes them to the hub's log instead of sending them. It needs no key and spends nothing. A provider and a model must be chosen first.",
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "Notifications are written to the hub's log too, test messages included, instead of being sent to their channels.",
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "It is still a real run: it reads the logs from where the last run stopped and records the issues it finds. Hard rules still alert in Panoptes's own words; the rest wait to be assessed in a run with the model, and a dry run writes the same requests again each run until it is turned off.",
    ),
  ).toBeInTheDocument();
  const command = screen.getByText("panoptes run-once --dry-run");
  expect(command.tagName).toBe("CODE");
  expect(command.parentElement).toHaveTextContent(
    "To print one run's requests instead, run panoptes run-once --dry-run inside the container.",
  );
});

test("shows the hub's refusal and leaves the box as it was", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/settings/spend": { body: { model: ON } },
      "GET /api/settings/model": { body: { dry_run: false } },
      "PATCH /api/settings/model": {
        status: 422,
        body: { detail: "Those settings are not valid." },
      },
    }),
  );
  window.history.replaceState(null, "", "/settings/dry-run");
  render(<App />);
  fireEvent.click(await screen.findByLabelText("Dry run"));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Those settings are not valid.",
  );
  expect(screen.getByLabelText("Dry run")).not.toBeChecked();
});

test("says in the hub's words when no provider or model is chosen", async () => {
  await openDryRun(true, NO_PROVIDER);
  expect(
    await screen.findByText(
      /No model provider is set up, so Panoptes runs without the model\./,
    ),
  ).toBeInTheDocument();
  expect(
    setting().getByRole("link", { name: "Model providers" }),
  ).toHaveAttribute("href", "/settings/model");
});

test("says nothing more when a provider and model are chosen", async () => {
  await openDryRun(true);
  expect(setting().queryByRole("link", { name: "Model providers" })).toBeNull();
});

// The page's own section, apart from the list of settings pages at its side.
function setting() {
  return within(screen.getByRole("region", { name: "Setting" }));
}

test("draws the setting this session last read while it reads again", async () => {
  keep("/api/settings/model", { dry_run: true });
  stubApi(
    signedInRoutes({
      "GET /api/settings/spend": { hang: true },
      "GET /api/settings/model": { hang: true },
    }),
  );
  window.history.replaceState(null, "", "/settings/dry-run");
  render(<App />);
  expect(await screen.findByLabelText("Dry run")).toBeChecked();
});

function pass(ms: number) {
  return act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

test("a dry run the hub is found to have turned on is not told as perhaps not saved", async () => {
  await openDryRun(false, ON, {
    "GET /api/settings/model": [
      { body: { dry_run: false } },
      { body: { dry_run: true } },
    ],
    "PATCH /api/settings/model": { hang: true },
  });
  vi.useFakeTimers();
  fireEvent.click(screen.getByLabelText("Dry run"));
  await pass(30_001);
  expect(screen.getByLabelText("Dry run")).toBeChecked();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("while it is not known whether dry run is on, it can be set either way", async () => {
  const fetched = await openDryRun(false, ON, {
    "GET /api/settings/model": [{ body: { dry_run: false } }, { hang: true }],
    "PATCH /api/settings/model": [{ hang: true }, { body: { dry_run: false } }],
  });
  vi.useFakeTimers();
  fireEvent.click(screen.getByLabelText("Dry run"));
  await pass(60_001);
  expect(screen.queryByLabelText("Dry run")).toBeNull();
  expect(screen.getByRole("button", { name: "Turn on" })).toBeInTheDocument();
  press("Turn off");
  await pass(1);
  expect(
    fetched.to("PATCH /api/settings/model").map((call) => call.body),
  ).toEqual([{ dry_run: true }, { dry_run: false }]);
  expect(screen.getByLabelText("Dry run")).not.toBeChecked();
});
