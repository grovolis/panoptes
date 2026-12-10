import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { DAY, openAt, toast } from "./test-kit";

const HOSTS = [
  { id: 1, name: "files" },
  { id: 2, name: "media" },
];

function dependency(): Record<string, unknown> {
  return {
    id: 7,
    host: { id: 2, name: "media" },
    on: { id: 1, name: "files" },
    origin: "suggestion",
    created_ms: Date.now() - DAY,
  };
}

async function panel(): Promise<HTMLElement> {
  const found = await screen.findByRole("region", { name: "Dependencies" });
  await waitFor(() => {
    expect(found).not.toHaveTextContent("Reading the dependencies.");
  });
  return found;
}

test("lists each dependency and removes one", async () => {
  const fetched = openAt("/tuning/dependencies", {
    "GET /api/dependencies": {
      body: { dependencies: [dependency()], hosts: HOSTS },
    },
    "DELETE /api/dependencies/7": { status: 204 },
  });
  const found = await panel();
  const [row] = within(found).getAllByRole("row").slice(1);
  expect(row).toHaveTextContent("mediafilesA suggestion you accepted");
  fireEvent.click(
    within(found).getByRole("button", {
      name: "Remove that media depends on files",
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Dependency removed.");
  });
  expect(fetched.to("DELETE /api/dependencies/7")).toHaveLength(1);
  expect(within(found).getByText("No dependencies yet.")).toBeVisible();
});

test("adds a dependency between two hosts", async () => {
  const fetched = openAt("/tuning/dependencies", {
    "GET /api/dependencies": [
      { body: { dependencies: [], hosts: HOSTS } },
      { body: { dependencies: [dependency()], hosts: HOSTS } },
    ],
    "POST /api/dependencies": { status: 201, body: { id: 7 } },
  });
  const found = await panel();
  fireEvent.click(
    within(found).getByRole("button", { name: "Add a dependency" }),
  );
  const form = within(found).getByRole("form", { name: "Add a dependency" });
  fireEvent.change(within(form).getByLabelText("This host"), {
    target: { value: "2" },
  });
  fireEvent.change(within(form).getByLabelText("Depends on"), {
    target: { value: "1" },
  });
  fireEvent.click(
    within(form).getByRole("button", { name: "Add the dependency" }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Dependency added.");
  });
  expect(fetched.to("POST /api/dependencies")[0]?.body).toEqual({
    source_id: 2,
    on_source_id: 1,
  });
});
