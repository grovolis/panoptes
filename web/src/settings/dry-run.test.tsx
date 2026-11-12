import { fireEvent, render, screen } from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import { signedInRoutes, stubApi } from "../test-helpers";

async function openDryRun(dryRun: boolean) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/settings/model": { body: { dry_run: dryRun } },
      "PATCH /api/settings/model": (call) => ({
        body: { dry_run: (call.body as { dry_run: boolean }).dry_run },
      }),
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
      "Each run builds the requests it would send to the model, after redaction and with the privacy level applied, and writes them to the hub's log instead of sending them. It needs no key and spends nothing.",
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "It is still a real run: it reads the logs from where the last run stopped and records the issues it finds. Hard rules still alert in Panoptes's own words; the rest wait as untriaged for a run with the model, and a dry run writes the same requests again each run until it is turned off.",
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
