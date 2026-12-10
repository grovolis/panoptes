import { screen, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { deletedClassesIn } from "../test-helpers";
import { openAt } from "./test-kit";

function open(routes: Parameters<typeof openAt>[1] = {}) {
  return openAt("/tuning/learning", routes);
}

test("scores the alerts first, then explains the first look and what each night proposes, then the noise", async () => {
  open();
  const panel = await screen.findByRole("region", {
    name: "How Panoptes learns",
  });
  expect(panel).toHaveTextContent("The first look");
  expect(panel).toHaveTextContent(
    "When Panoptes first reads a host, what it finds was there before it was watching. It is assessed straight away and never alerts on its own; instead one message, the first look, tells you what was already wrong, the serious first, and what can wait.",
  );
  expect(panel).toHaveTextContent("Every night");
  expect(panel).toHaveTextContent(
    "Those that make it louder it makes itself; those that make it quieter in a way that ends by itself it makes on trial for 14 days, and takes back at once if the service gets worse. Anything that could hide a problem for good, and anything a model wrote, waits for you.",
  );
  expect(panel).not.toHaveTextContent("Nothing changes until you accept it");
  expect(
    within(panel).getByRole("link", { name: "Suggestions" }),
  ).toHaveAttribute("href", "/tuning");
  const order = [
    "How well it judged",
    "Kept from you",
    "What has been changed",
    "How Panoptes learns",
    "Noise",
  ];
  const found = screen
    .getAllByRole("region")
    .map((region) => region.getAttribute("aria-label") ?? "")
    .filter((name) => order.includes(name));
  expect(found).toEqual(order);
  expect(deletedClassesIn()).toEqual([]);
});

test("asks the hub for no learning review, which is gone", async () => {
  const fetched = open();
  await screen.findByRole("region", { name: "How Panoptes learns" });
  expect(fetched.to("GET /api/learning")).toHaveLength(0);
});
